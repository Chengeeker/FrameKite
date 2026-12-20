"""Window rebind regressions with simulated geometry, worker streams and time."""
import contextlib
import io
import queue
import threading
import unittest
from unittest.mock import Mock, call, patch

from framekite.game import genshin_mfg as fg


HWND, PID = TARGET = (0xABCD, 1234)
NEW_HWND = 0xFACE
WINDOW = fg.win.WindowGeometry(1904, 1160, 1920, 1200, 0xC00000)
BORDERLESS = fg.win.WindowGeometry(1600, 900, 1600, 900, 0)


def stream(hwnd, geometry):
    return f"@source {hwnd:X} {geometry.frame_w} {geometry.frame_h} wgc window\n{fg.SIGNED_SDK}\n"


class RebindTests(unittest.TestCase):
    def setUp(self):
        self.enterContext(contextlib.redirect_stdout(None))
        self.cancel = threading.Event()
        self.wait = self.enterContext(patch.object(self.cancel, "wait", return_value=False))
        self.changes = queue.SimpleQueue()
        self.children = []
        self.events = []
        self.clock = self.enterContext(patch.object(fg, "time"))
        self.clock.monotonic.side_effect = (n / 10 for n in range(500))
        self.verify = self.enterContext(patch.object(fg, "verify_files"))
        self.enterContext(patch.object(fg, "ensure_engine_available"))
        self.enterContext(patch.object(fg.win, "check_profile"))
        self.check_external = self.enterContext(patch("framekite.game.smooth_motion.check_external"))
        self.enterContext(patch.object(fg.win.user, "GetForegroundWindow", return_value=HWND))
        self.hotkey = self.enterContext(patch.object(fg.win, "stop_requested", return_value=False))
        self.owner = self.enterContext(patch.object(fg.win, "owner", return_value=PID))
        self.geometry = self.enterContext(patch.object(fg.win, "window_geometry", return_value=WINDOW))
        self.candidate = self.enterContext(patch.object(fg.win, "foreground_game", return_value=None))
        self.runtime = self.enterContext(patch.object(fg.win, "worker_runtime", return_value=fg.RUNTIME))
        self.spawn = self.enterContext(patch.object(fg.subprocess, "Popen"))
        self.enterContext(patch.object(fg.threading, "Thread",
                                       lambda target, args, daemon: Mock(start=lambda: target(*args))))

    def session(self, *streams, observe=None, duration=0, fullscreen=None, multiplier=3, tick=None, settings=None):
        def spawn(args, **kwargs):
            if self.children:
                self.children[-1].wait.assert_called_once()  # Never overlap two workers.
            child = Mock(stdout=io.StringIO(streams[len(self.children)]),pid=4567)
            child.poll.return_value = None
            self.children.append(child)
            return child

        def emit(event):
            self.events.append(event["type"])
            if observe:
                observe(event)
            if event["type"] == "verified" and len(self.children) > 1:
                self.cancel.set()

        self.spawn.side_effect = spawn
        return fg.run(TARGET, multiplier, True, duration, tick=tick, changes=self.changes, cancel=self.cancel,
                      emit=emit, fullscreen=fullscreen, settings=settings)

    def scaled_stream(self, *, generate=False):
        self.geometry.return_value = fg.win.WindowGeometry(1920,1080,1922,1119,0xC00000)
        self.enterContext(patch.object(fg.win, "bounds", return_value=((0,0),(2560,1440))))
        return "\n".join((
            f"@source {HWND:X} 1922 1119 wgc scaled",
            "@state running",
            "12:34:56.235  [upscale] 1920x1080 of the window -> 2560x1440 on the 2560x1440 screen (x1.33)",
            "[upscale] first scaled frame: 1920x1080 -> 2560x1440",
            fg.PICTURE,
            "@mfg 3\n"+fg.SIGNED_SDK if generate else "@mfg off",
        ))+"\n"

    def test_scaling_without_generator_confirms_its_own_output_and_runs_past_fg_timeout(self):
        scale = dict(scale_enabled=1,fg_enabled=0,scale_mode=2,queue=4)
        seen = []
        self.changes.put(dict(scale,scale_mode=3))
        with patch.object(fg.time,"sleep"), patch("framekite.diagnostics.live_metrics.LiveTools") as trace:
            meter = self.session(self.scaled_stream(), settings=scale, duration=38, observe=seen.append)
        self.assertEqual(self.events,["source","scaling","sent"])
        self.assertEqual((seen[1]["hwnd"],seen[1]["source_pid"],seen[1]["worker_pid"]),
                         (HWND,PID,4567))
        self.assertEqual((seen[1]["width"],seen[1]["height"],seen[1]["scaled_width"],
                          seen[1]["scaled_height"]),(1920,1080,2560,1440))
        self.assertEqual(meter.generated,0)
        self.assertFalse(meter.mapped or meter.signed_sdk)
        trace.assert_not_called()
        self.runtime.assert_not_called()
        self.check_external.assert_not_called()
        self.assertIn("mfg=0", self.spawn.call_args.args[0])
        self.assertIn("upscaler=6", self.spawn.call_args.args[0])
        self.children[0].stdin.write.assert_has_calls([call("sharpness=30\nupscaler=4\n"),call("stop\n")])

    def test_combined_mode_checks_driver_and_runtime_then_reports_placement(self):
        seen = []
        with patch.object(fg.time,"sleep"):
            self.session(self.scaled_stream(generate=True), settings=dict(scale_enabled=1),
                         duration=1, observe=seen.append)
        self.assertEqual(self.events,["source","verified"])
        self.check_external.assert_called_once_with(PID)
        self.runtime.assert_called_once_with(self.children[0])
        self.assertEqual((seen[1]["screen_width"],seen[1]["screen_height"]),(2560,1440))
        self.assertIn("mfg=1", self.spawn.call_args.args[0])

    def test_scaled_requires_more_than_source_or_rate_messages(self):
        raw = self.scaled_stream().replace("first scaled frame:", "unconfirmed:")+"@fps 60 60\n"
        with patch.object(fg.time,"sleep"), self.assertRaisesRegex(RuntimeError,"缩放输出未就绪"):
            self.session(raw, settings=dict(fg_enabled=0,scale_enabled=1), duration=38)
        self.assertEqual(self.events,["source"])
        self.children[0].stdin.write.assert_called_once_with("stop\n")

    def test_1_to_1_is_reported_without_requiring_a_resize_pass(self):
        raw = self.scaled_stream().replace("first scaled frame:", "no resize:")
        raw = raw.replace("1920x1080","2560x1440").replace("1922 1119","2560 1440")
        self.geometry.return_value = fg.win.WindowGeometry(2560,1440,2560,1440,0)
        with patch.object(fg.time,"sleep"):
            self.session(raw, settings=dict(fg_enabled=0,scale_enabled=1), duration=1)
        self.assertEqual(self.events,["source","scaling"])

    def test_scale_only_rebinds_after_client_changes_and_reports_aspect_fit(self):
        old = self.scaled_stream()
        new = old.replace("1922 1119","1600 1200").replace("1920x1080","1600x1200")
        new = new.replace("2560x1440 on","1920x1440 on").replace("-> 2560x1440","-> 1920x1440")
        areas = []
        def resize(event):
            if event["type"] == "scaling":
                areas.append((event["width"],event["height"],event["scaled_width"],event["scaled_height"]))
                if len(areas) == 1:
                    self.geometry.return_value = fg.win.WindowGeometry(1600,1200,1600,1200,0)
                else:
                    self.cancel.set()
        with patch.object(fg.time,"sleep"):
            self.session(old,new,settings=dict(fg_enabled=0,scale_enabled=1),observe=resize)
        self.assertEqual(self.events,["source","scaling","resizing","source","scaling"])
        self.assertEqual(areas,[(1920,1080,2560,1440),(1600,1200,1920,1440)])
        self.check_external.assert_not_called()
        self.runtime.assert_not_called()
        for child in self.children:
            child.stdin.write.assert_called_once_with("stop\n")

    def test_combined_mode_requires_both_runtime_and_scaled_picture(self):
        raw = self.scaled_stream(generate=True).replace(fg.PICTURE,"")
        with patch.object(fg.time,"sleep"), self.assertRaisesRegex(RuntimeError,"缩放输出未就绪"):
            self.session(raw,settings=dict(scale_enabled=1),duration=38)
        self.assertEqual(self.events,["source"])
        self.runtime.assert_called_once()

    def test_both_disabled_never_starts_a_worker(self):
        with self.assertRaisesRegex(ValueError,"均已关闭"):
            self.session(settings=dict(scale_enabled=0,fg_enabled=0))
        self.spawn.assert_not_called()

    def test_scale_only_never_accepts_other_sources_or_undisclosed_frame_generation(self):
        for old, new in (("wgc scaled","wgc screen"), ("wgc scaled","wgc window"),
                         ("wgc scaled","dxgi scaled"), ("@mfg off","@mfg 2"),
                         ("@mfg off",fg.SIGNED_SDK), ("@mfg off","@error output"),
                         ("@mfg off","[upscale] pipeline failed 0x123"),
                         ("@mfg off","[upscale] HDR is kept as HDR"),
                         ("2560x1440 on","2000x1440 on")):
            raw = self.scaled_stream().replace(old,new)
            with self.subTest(new=new), patch.object(fg.time,"sleep"), self.assertRaises(RuntimeError):
                self.children.clear()
                self.session(raw, settings=dict(fg_enabled=0,scale_enabled=1), duration=1)
            self.assertNotIn("scaling",self.events)

    def test_fullscreen_no_rebind_to_a_small_window(self):
        size = (2560,1440)
        self.geometry.return_value = fg.win.WindowGeometry(*size,*size,0)
        with patch("framekite.game.game_launch.matches_fullscreen", side_effect=[True,True,False]):
            with self.assertRaisesRegex(RuntimeError,"无边框全屏"):
                self.session("@error closed\n",fullscreen=size)
        self.spawn.assert_called_once()
        self.children[0].wait.assert_called_once()

    def test_fullscreen_rechecks_position_even_when_geometry_stays_the_same(self):
        size = (2560,1440)
        self.geometry.return_value = fg.win.WindowGeometry(*size,*size,0)
        with patch("framekite.game.game_launch.matches_fullscreen",side_effect=[True,True,False,False]):
            with self.assertRaisesRegex(RuntimeError,"无边框全屏"):
                self.session(stream(HWND,self.geometry.return_value),fullscreen=size)
        self.assertEqual(self.events,["source","resizing"])
        self.spawn.assert_called_once()
        self.children[0].wait.assert_called_once()

    def test_fullscreen_six_uses_only_wgc_and_ignores_cursor(self):
        size = (2560,1440)
        geo = self.geometry.return_value = fg.win.WindowGeometry(*size,*size,0)
        self.enterContext(patch("framekite.game.game_launch.matches_fullscreen",return_value=True))
        cursor = self.enterContext(patch.object(fg.win.user,"GetCursorInfo"))
        frames = []
        def observe(event):
            if event["type"] == "verified":
                self.assertEqual(event["settings"]["multiplier"],6)
            if event["type"] == "stats":
                frames.append(event["generated"])
                if len(frames)==3:
                    self.cancel.set()
        def tick(_):
            if "verified" in self.events:
                events.put("[dlssg] cadence: source=60 real=60 generated=300 seconds=1.0 multiplier=6")
        def reader(pipe, messages):
            nonlocal events
            events = messages
            for line in pipe:
                events.put(line)
        events = None
        with patch.object(fg,"read_events",reader):
            self.session(stream(HWND,geo),observe=observe,fullscreen=size,multiplier=6,tick=tick)
        self.assertEqual(frames, [300,300,300])
        self.assertEqual(self.events, ["source", "verified", "stats", "stats", "stats"])
        self.spawn.assert_called_once()
        cursor.assert_not_called()

    def test_fullscreen_wrong_wgc_size_stops_without_fallback(self):
        with patch("framekite.game.game_launch.matches_fullscreen",return_value=True):
            with self.assertRaisesRegex(RuntimeError,"全屏尺寸"):
                self.session(stream(HWND,WINDOW),fullscreen=(2560,1440))
        self.spawn.assert_called_once()
        self.children[0].wait.assert_called_once()

    def test_fullscreen_legacy_profile_keeps_multiplier_edit_on_same_worker(self):
        size = (2560,1440)
        self.geometry.return_value = fg.win.WindowGeometry(*size,*size,0)
        self.changes.put(dict(fg.DEFAULTS, multiplier=6, sr_mode=1))
        def observe(event):
            if event["type"] == "sent":
                self.assertNotIn("sr_mode",event["settings"])
                self.cancel.set()
        with patch("framekite.game.game_launch.matches_fullscreen",return_value=True):
            self.session(stream(HWND,self.geometry.return_value),fullscreen=size,observe=observe)
        self.spawn.assert_called_once()
        self.assertEqual(self.events,["source", "verified", "sent"])
        self.assertEqual(self.children[0].stdin.write.call_args_list,[call("multiplier=6\n"),call("stop\n")])
        self.assertIn("link=0",self.spawn.call_args.args[0])
        self.assertIn(f"hwnd={HWND}",self.spawn.call_args.args[0])
        self.children[0].wait.assert_called_once()

    def test_same_hwnd_resize_rechecks_runtime_and_preserves_sent_changes(self):
        self.changes.put(dict(fg.DEFAULTS, multiplier=4, counter=0))

        def resize(event):
            if event["type"] == "sent":
                self.geometry.return_value = BORDERLESS

        meter = self.session(stream(HWND, WINDOW), stream(HWND, BORDERLESS), observe=resize)
        self.assertEqual(self.events, ["source", "verified", "sent", "resizing", "source", "verified"])
        self.assertEqual(self.verify.call_count, 2)
        self.assertEqual(self.runtime.call_args_list, [call(child) for child in self.children])
        self.assertEqual(meter.hwnd, HWND)
        self.candidate.assert_not_called()
        self.assertEqual(self.children[0].stdin.write.call_args_list,
                         [call("multiplier=4\ncounter=0\n"), call("stop\n")])
        args = self.spawn.call_args.args[0]
        self.assertIn("multiplier=4", args)
        self.assertIn("counter=0", args)
        self.children[1].stdin.write.assert_called_once_with("stop\n")

    def test_replacement_hwnd_same_pid_applies_latest_changes_queued_during_wait(self):
        self.owner.side_effect = lambda hwnd: PID if hwnd == NEW_HWND or not self.children else 0
        self.candidate.return_value = (NEW_HWND, PID)
        self.geometry.side_effect = lambda hwnd, pid: BORDERLESS if hwnd == NEW_HWND else WINDOW

        def adjust(_):
            if self.wait.call_count == 1:
                self.changes.put(dict(fg.DEFAULTS, multiplier=2))
                self.changes.put(dict(fg.DEFAULTS, adaptive=1, target_fps=165))

        self.wait.side_effect = adjust
        meter = self.session("", stream(NEW_HWND, BORDERLESS))
        self.assertEqual(meter.hwnd, NEW_HWND)
        self.candidate.assert_called_once_with(fg.GAME)
        self.geometry.assert_called_with(NEW_HWND, PID)
        args = self.spawn.call_args.args[0]
        for arg in (f"hwnd={NEW_HWND}", "adaptive=165", "multiplier=6"):
            self.assertIn(arg, args)
        self.assertTrue(self.changes.empty())
        self.assertEqual(self.events, ["resizing", "source", "verified"])

    def test_other_pid_never_takes_over_after_original_window_disappears(self):
        self.owner.side_effect = lambda hwnd: PID + 1 if self.children else PID
        self.geometry.side_effect = lambda hwnd, pid: None if self.children else WINDOW
        self.candidate.return_value = (NEW_HWND, PID + 1)
        meter = self.session("")
        self.assertEqual(self.events, ["resizing"])
        self.assertFalse(meter.source)
        self.spawn.assert_called_once()
        self.children[0].wait.assert_called_once()

    def test_cancel_while_stabilizing_does_not_start_replacement(self):
        self.wait.side_effect = lambda _: self.cancel.set()
        self.session("@error closed\n")
        self.assertEqual(self.events, ["resizing"])
        self.spawn.assert_called_once()
        self.children[0].stdin.write.assert_called_once_with("stop\n")

    def test_overlay_switch_restarts_with_full_profile_and_private_environment(self):
        self.changes.put(dict(fg.DEFAULTS, nv_overlay=1, multiplier=4, counter_pos=2))
        parent = {"SM_NVOVERLAY": "inherited", "OTHER": "keep"}
        with patch.object(fg.os, "environ", parent.copy()):
            self.session(stream(HWND, WINDOW), stream(HWND, WINDOW))
            self.assertEqual(fg.os.environ, parent)

        self.assertEqual(self.events, ["source", "verified", "resizing", "source", "verified"])
        first, second = self.spawn.call_args_list
        self.assertEqual(first.kwargs["env"], {"OTHER": "keep","SM_SMOOTH_BUFFER":"10"})
        self.assertEqual(second.kwargs["env"], {**parent, "SM_NVOVERLAY": "1","SM_SMOOTH_BUFFER":"10"})
        self.assertIn("multiplier=4", second.args[0])
        self.assertIn("counter_pos=2", second.args[0])
        for launch in (first, second):
            self.assertFalse(any(arg.lower().startswith(("nv_overlay=", "sm_nvoverlay="))
                                 for arg in launch.args[0]))
        for child in self.children:
            child.stdin.write.assert_called_once_with("stop\n")

    def test_disabling_overlay_alone_restarts_without_inherited_flag(self):
        with patch.dict(fg.DEFAULTS, nv_overlay=1), patch.object(fg.os, "environ", {"SM_NVOVERLAY": "1"}):
            self.changes.put(dict(fg.DEFAULTS, nv_overlay=0, multiplier=3))
            self.session(stream(HWND, WINDOW), stream(HWND, WINDOW))
            self.assertEqual(fg.os.environ["SM_NVOVERLAY"], "1")
        self.assertEqual(self.events, ["source", "verified", "resizing", "source", "verified"])
        first, second = self.spawn.call_args_list
        self.assertEqual(first.kwargs["env"]["SM_NVOVERLAY"], "1")
        self.assertNotIn("SM_NVOVERLAY", second.kwargs["env"])

    def test_cancel_during_overlay_switch_does_not_start_replacement(self):
        self.changes.put(dict(fg.DEFAULTS, nv_overlay=1, multiplier=3))
        self.wait.side_effect = lambda _: self.cancel.set()
        self.session(stream(HWND, WINDOW))
        self.assertEqual(self.events, ["source", "verified", "resizing"])
        self.spawn.assert_called_once()
        self.children[0].stdin.write.assert_called_once_with("stop\n")
        self.children[0].wait.assert_called_once()

    def test_overlay_and_counter_survive_subsequent_window_rebind(self):
        self.changes.put(dict(fg.DEFAULTS, nv_overlay=1, multiplier=5, counter_pos=2))
        requests = []

        def resize(event):
            if event["type"] == "resizing":
                requests.append(event["requested"])
            if event["type"] == "source" and len(self.children) == 2:
                self.geometry.return_value = BORDERLESS

        self.session(stream(HWND, WINDOW), stream(HWND, WINDOW), stream(HWND, BORDERLESS), observe=resize)
        self.assertEqual(self.events, ["source", "verified", "resizing", "source",
                                       "resizing", "source", "verified"])
        self.assertEqual(requests, [True, False])
        for launch in self.spawn.call_args_list[1:]:
            self.assertEqual(launch.kwargs["env"]["SM_NVOVERLAY"], "1")
            self.assertIn("multiplier=5", launch.args[0])
            self.assertIn("counter_pos=2", launch.args[0])

    def test_timed_sampling_never_combines_two_windows(self):
        with self.assertRaisesRegex(RuntimeError, "限时采样"):
            self.session("@error closed\n", duration=20)
        self.wait.assert_not_called()
        self.spawn.assert_called_once()
        self.children[0].wait.assert_called_once()

    def test_frame_comparison_includes_title_bar_and_tolerates_three_pixels(self):
        self.assertTrue(fg._matches_frame((1923, 1197), WINDOW))
        self.assertFalse(fg._matches_frame((1920, 1204), WINDOW))
        self.assertFalse(fg._matches_frame((WINDOW.client_w, WINDOW.client_h), WINDOW))

    def test_repeated_capture_size_mismatch_stops_after_three_restarts(self):
        with self.assertRaisesRegex(RuntimeError, "窗口连续变化"):
            self.session(*([stream(HWND, BORDERLESS)] * 4))
        self.assertEqual(self.spawn.call_count, 4)
        self.runtime.assert_not_called()
        for child in self.children:
            child.wait.assert_called_once()

    def test_old_restarts_expire_from_fifteen_second_window(self):
        meter = fg.Meter(HWND)
        self.clock.monotonic.side_effect = [0, 1, 2, 15]
        with patch.object(fg, "_run_once", side_effect=[fg._Rebind] * 4 + [meter]):
            self.assertIs(fg.run(TARGET, 3, True), meter)

    def test_minimized_then_resized_window_requires_five_equal_readings(self):
        sequence = [WINDOW] * 3 + [None, WINDOW] + [BORDERLESS] * 5
        self.geometry.side_effect = sequence
        self.assertEqual(fg._stable_target(TARGET, self.cancel), TARGET)
        self.assertEqual(self.geometry.call_count, len(sequence))

    def test_hidden_window_times_out_but_hotkey_stops_waiting_immediately(self):
        self.geometry.return_value = None
        with self.assertRaisesRegex(RuntimeError, "尺寸稳定超时"):
            fg._stable_target(TARGET, None)
        self.assertEqual(self.geometry.call_count, 150)
        self.hotkey.return_value = True
        self.assertIsNone(fg._stable_target(TARGET, None))
        self.assertEqual(self.geometry.call_count, 150)


if __name__ == "__main__":
    unittest.main()
