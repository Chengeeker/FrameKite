"""Console-free live control tests. No capture, UI or native engine process."""
import contextlib
import io
import queue
import threading
import unittest
from unittest.mock import Mock, patch

from framekite.game import genshin_mfg as fg
from framekite.game.profiles import DEFAULTS


SOURCE = "@source 0000ABCD 1920 1200 wgc window"
CADENCE = "[dlssg] cadence: source=120 real=112 generated=224 seconds=2.0000 multiplier=3"
LATENCY = ("[latency] desktop -> screen: avg 21.3 ms, p95 29.7 ms over 341 frames; "
           "Present -> screen avg 4.1 ms, Low Latency on (waited for the screen 0.3 ms per frame)")
PACING = ("[dlssg] pacing: every frame 18.9 ms after its moment (Queue target 2), "
          "3 of 298 pairs came late, 11 frames in between passed over, 1 pairs dropped; "
          "drawing takes 0.85 ms (real) and 0.70 ms (in between), the Present 0.02 ms after "
          "0.45 ms waiting for the screen")
GUARD = ("[guard] in 286 of 299 pairs the picture moved further than frames in between follow "
         "(4.0% of its width a frame; 1.7% on average) - the game's own frames were shown for them")
TARGET = (0xABCD, 1234)


class LiveTests(unittest.TestCase):
    def setUp(self):
        self.events = []
        self.changes = queue.SimpleQueue()
        self.applied = fg.options(TARGET[0], 3, True)
        self.worker = Mock()
        self.worker.poll.return_value = None
        self.enterContext(contextlib.redirect_stdout(None))  # pythonw.exe

    def update(self, *changes):
        for change in changes:
            self.changes.put(change)
        fg.send_latest(self.worker, self.changes, self.applied, self.events.append)

    def test_preflight_without_console_returns_gpu(self):
        gpu = "NVIDIA GeForce RTX 5070, 621.47"
        with patch.object(fg.Path, "is_file", return_value=True), patch.object(fg, "verify_files"), \
             patch.object(fg.win, "check_profile"), \
             patch.object(fg.subprocess, "check_output", return_value=gpu + "\n") as smi:
            self.assertEqual(fg.preflight(), gpu)
        self.assertEqual(smi.call_args.kwargs["creationflags"], fg.subprocess.CREATE_NO_WINDOW)

    def test_profile_at_launch_cannot_override_capture_or_backend(self):
        settings = dict(DEFAULTS, multiplier=6, counter=0, flow=80, sharpness=9)
        args = fg.options(TARGET[0], 2, True, settings=settings)
        for key in settings.keys() - {"target_fps", "match_refresh", "nv_overlay", "fg_enabled", "fg_backend",
                                     "scale_enabled", "scale_mode", "first_pacing", "turn_only"}:
            self.assertEqual(args[key], settings[key])
        self.assertNotIn("sr_mode", args)
        self.assertNotIn("first_pacing", args)
        self.assertNotIn("turn_only", args)
        self.assertNotIn("fg_enabled", args)
        self.assertNotIn("fg_backend", args)
        self.assertNotIn("nv_overlay", args)
        self.assertNotIn("scale_enabled", args)
        self.assertNotIn("scale_mode", args)
        self.assertNotIn("target_fps", args)
        self.assertNotIn("match_refresh", args)
        self.assertEqual(args["upscaler"], 1)
        for restricted in ("hwnd", "owner", "capture_api", "generator", "upscaler", "upscale_perf",
                           "dlssg_preset", "monitor", "source", "link", "mfg",
                           "frame_limit", "fit", "sync", "ratio"):
            with self.subTest(key=restricted), self.assertRaises(ValueError):
                fg.options(TARGET[0], 3, True, settings={**settings, restricted: 1})

    def test_scalers_do_not_require_generation_or_restore_retired_quality(self):
        for mode, native, strength in ((1,1,0),(2,6,0),(3,4,30),(4,1,0)):
            for generate in (0,1):
                settings = dict(DEFAULTS, scale_enabled=1, scale_mode=mode, fg_enabled=generate,
                                adaptive=1, queue=4, counter=1, guard=1, flow=65, hud_ai=1, msm_tri=1)
                opts = fg.options(TARGET[0],6,True,settings=settings)
                self.assertEqual((opts["window_mode"],opts["capture_api"],opts["mfg"]),(1,1,generate))
                self.assertEqual((opts["upscaler"],opts["sharpness"]),(native,strength))
                self.assertEqual(opts["upscale_perf"],int(mode == 4))
                self.assertEqual((opts["adaptive"],opts["counter"],opts["guard"]),
                                 (240*generate,generate,generate))
                self.assertEqual((opts["flow"],opts["hud_ai"],opts["msm_tri"]),
                                 (65 if generate else 100,generate,generate))
                self.assertEqual(settings["sharpness"],0)
                self.assertFalse({"scale_enabled","scale_mode","sr_mode"} & opts.keys())

    def test_text_mode_replaces_filter_and_restores_strength_on_switch(self):
        for generate in (0,1):
            previous = dict(DEFAULTS,scale_enabled=1,fg_enabled=generate,sharpness=78)
            self.applied = fg.options(TARGET[0],3,True,settings=previous)
            text = dict(previous,scale_mode=4)
            self.update(text)
            self.assertEqual((self.applied["upscale_perf"],self.applied["sharpness"]),(1,0))
            self.assertEqual(text["sharpness"],78)
            for mode in (2,3,1):
                self.update(dict(previous,scale_mode=mode))
                self.assertEqual((self.applied["upscale_perf"],self.applied["sharpness"]),(0,78))
                self.assertEqual(self.applied["mfg"],generate)
            original = fg.effect_options(dict(text,scale_enabled=0))
            self.assertEqual((original["upscale_perf"],original["sharpness"]),(0,78))

    def test_hot_scaler_and_strength_changes_preserve_the_pipeline(self):
        for generate in (0,1):
            settings = dict(DEFAULTS, scale_enabled=1, fg_enabled=generate, multiplier=3)
            self.applied = fg.options(TARGET[0],3,True,settings=settings)
            self.worker.reset_mock()
            self.update(dict(settings,scale_mode=2))
            self.update(dict(settings,scale_mode=3))
            self.update(dict(settings,scale_mode=3,sharpness=48))
            self.assertEqual([c.args[0] for c in self.worker.stdin.write.call_args_list],
                             ["upscaler=6\n","sharpness=30\nupscaler=4\n","sharpness=48\n"])
            self.assertEqual(self.applied["mfg"],generate)
            self.assertEqual(self.applied["window_mode"],1)
            with self.assertRaises(fg._Rebind):
                self.update(dict(settings,fg_enabled=1-generate))
            with self.assertRaises(fg._Rebind):
                self.update(dict(settings,scale_enabled=0,fg_enabled=1))
            self.assertEqual(self.worker.stdin.write.call_count,3)

    def test_legacy_quality_has_no_effect_on_launch_or_live_edits(self):
        for mode in (-1, 0, 1, 2, 3, 4, 6):
            with self.subTest(mode=mode):
                legacy = dict(DEFAULTS, multiplier=3, sr_mode=mode)
                self.assertEqual(fg.options(TARGET[0], 3, True, settings=legacy), self.applied)
                self.update(legacy)
        self.assertEqual(self.events, [])
        self.worker.stdin.write.assert_not_called()

    def test_adaptive_protocol_modes_preserve_manual_values(self):
        for enabled, follow, target, expected in (
            (0, 0, 240, 0), (0, 1, 144, 0), (1, 1, 144, 1),
            (1, 0, 30, 30), (1, 0, 240, 240), (1, 0, 1000, 1000),
        ):
            with self.subTest(enabled=enabled, follow=follow, target=target):
                settings = dict(DEFAULTS, multiplier=4, screen_limit=1, adaptive=enabled,
                                match_refresh=follow, target_fps=target)
                before = settings.copy()
                values = fg.effect_options(settings)
                self.assertEqual(settings, before)
                self.assertEqual(values["adaptive"], expected)
                self.assertEqual(values["multiplier"], 6 if enabled else 4)
                self.assertEqual(values["screen_limit"], 0 if enabled else 1)
                self.assertNotIn("target_fps", values)
                self.assertNotIn("match_refresh", values)

    def test_live_adaptive_switches_targets_and_restores_fixed_mode(self):
        fixed = dict(DEFAULTS, multiplier=4, screen_limit=1, target_fps=144)
        self.applied = fg.options(TARGET[0], 4, True, settings=fixed)
        follow = dict(fixed, adaptive=1, match_refresh=1)
        custom = dict(fixed, adaptive=1)
        self.update(follow)
        self.update(dict(follow, target_fps=300))  # Inactive target should not change output.
        self.update(custom)
        self.update(dict(custom, target_fps=165), dict(custom, target_fps=240))
        self.update(fixed)
        packets = [c.args[0].splitlines() for c in self.worker.stdin.write.call_args_list]
        self.assertEqual(len(packets), 4)
        self.assertCountEqual(packets[0], ["multiplier=6", "screen_limit=0", "adaptive=1"])
        self.assertEqual(packets[1:3], [["adaptive=144"], ["adaptive=240"]])
        self.assertCountEqual(packets[3], ["multiplier=4", "screen_limit=1", "adaptive=0"])
        self.assertEqual([e["settings"] for e in self.events],
                         [follow, custom, dict(custom, target_fps=240), fixed])
        self.assertEqual(self.applied, fg.options(TARGET[0], 4, True, settings=fixed))

    def test_live_coalesces_and_only_sends_differences(self):
        newest = dict(DEFAULTS, multiplier=6, sharpness=24)
        self.update(dict(DEFAULTS, multiplier=2, flow=20), newest)
        self.worker.stdin.write.assert_called_once_with("multiplier=6\nsharpness=24\nupscaler=1\n")
        self.worker.stdin.flush.assert_called_once()
        self.assertEqual(self.events, [{"type": "sent", "settings": newest}])
        self.update(newest)
        self.assertEqual(self.worker.stdin.write.call_count, 1)
        self.update(dict(newest, sharpness=0))
        self.worker.stdin.write.assert_called_with("sharpness=0\nupscaler=0\n")

    def test_short_buffer_hot_switch_and_restore_beat_without_changing_multiplier(self):
        old = dict(DEFAULTS,queue=1,fixed_beat=0,guard=1,multiplier=6)
        self.applied = fg.options(TARGET[0],6,True,settings=old)
        short = dict(old,queue=3)
        self.update(short)
        self.assertEqual(short["fixed_beat"],0)
        self.assertCountEqual(self.worker.stdin.write.call_args.args[0].splitlines(),
                              ["queue=0","fixed_beat=1","smooth=1"])
        self.assertEqual(self.applied["multiplier"],6)
        self.assertEqual(self.applied["screen_limit"],0)
        self.update(old)
        self.assertCountEqual(self.worker.stdin.write.call_args.args[0].splitlines(),
                              ["queue=1","fixed_beat=0","smooth=0"])
        self.assertEqual(self.applied,fg.options(TARGET[0],6,True,settings=old))

    def test_mesh_is_independent_of_user_fps_and_hud_choices(self):
        for adaptive,expected in ((0,0),(1,312)):
            settings = dict(DEFAULTS,queue=3,hud_ai=1,guard=1,adaptive=adaptive,target_fps=312)
            self.applied = fg.options(TARGET[0],6,True,settings=settings)
            self.worker.reset_mock()
            self.update(dict(settings,msm_tri=1))
            self.worker.stdin.write.assert_called_once_with("msm_tri=1\n")
            self.assertEqual(self.applied["adaptive"],expected)
            self.assertEqual(self.applied["guard"],1)
            self.assertEqual(self.applied["hud_ai"],1)
            self.assertEqual(self.applied["smooth"],1)

    def test_guard_hot_toggle_only_changes_guard(self):
        self.applied = fg.options(TARGET[0], 6, True, settings=DEFAULTS)
        self.assertEqual(self.applied["guard"], 0)
        self.update(dict(DEFAULTS, guard=1))
        self.update(DEFAULTS)
        self.assertEqual([c.args[0] for c in self.worker.stdin.write.call_args_list],
                         ["guard=1\n", "guard=0\n"])

    def test_position_changes_without_restarting_or_changing_backend(self):
        self.applied = fg.options(TARGET[0], 6, True, settings=DEFAULTS)
        self.update(dict(DEFAULTS, counter_pos=3))
        self.worker.stdin.write.assert_called_once_with("counter_pos=3\n")

    def test_generation_size_only_from_the_verified_runtime(self):
        meter = fg.Meter(TARGET[0],self.events.append)
        line = "time [dlssg] DLSS MFG 4x enabled at 1536x864, format=87; private extra"
        q = queue.SimpleQueue()
        fg.read_events(io.StringIO(line+"\n"+line.replace("DLSS","XeSS")),q)
        clean = q.get_nowait()
        self.assertTrue(q.empty())
        self.assertNotIn("private",clean)
        meter.accept(clean)
        self.assertIsNone(meter.generation_size)
        meter.accept(fg.SIGNED_SDK)
        meter.accept(clean)
        self.assertEqual(meter.generation_size,(1536,864))
        self.assertEqual(self.events,[])
        meter.ready = meter.mapped = True
        meter.accept(clean.replace("1536x864","0x0"))
        meter.accept(clean.replace("1536x864","65535x65535"))
        meter.accept(clean.replace("1536x864","1920x1080"))
        self.assertEqual(self.events,[dict(type="generation_size",width=1920,height=1080)])

    def test_overlay_startup_message_is_separate_from_target_selection(self):
        for word, expected in (("IS", True), ("is not", False)):
            meter = fg.Meter(TARGET[0], self.events.append)
            line = f"11:12:13 [overlay] NVIDIA's overlay (nvspcap64.dll) {word} in the engine (0 import entries)"
            q = queue.SimpleQueue()
            fg.read_events(io.StringIO(line+"\n[overlay] unrelated text\n"), q)
            message = q.get_nowait()
            self.assertTrue(q.empty())
            self.events.clear()
            meter.accept(message)
            self.assertEqual(meter.overlay_loaded, expected)
            self.assertFalse(self.events)
            meter.source = meter.signed_sdk = meter.mapped = True
            meter.accept(message)
            self.assertEqual(self.events, [{"type":"overlay", "loaded":expected}])

    def test_overlay_target_only_uses_last_complete_frameview_record(self):
        from tempfile import TemporaryDirectory
        prefix = b"2026-12-15T10:04:12.305[I] NvPerfMo f0 FrameViewTasks.cpp:38   ExecuteAsync SetProcessId processId "
        with TemporaryDirectory() as tmp, patch.dict(fg.os.environ, LOCALAPPDATA=tmp):
            path = fg.Path(tmp)/"NVIDIA Corporation"/"NVIDIA Overlay"/"CxNative_NVIDIA Overlay.log"
            self.assertEqual(fg.overlay_target(123, 456), "unknown")
            path.parent.mkdir(parents=True)
            for pid, expected in ((b"0", "none"), (b"123", "source"), (b"456", "worker"),
                                  (b"999", "other"), (b"not-a-pid", "unknown")):
                path.write_bytes(prefix+b"0\n"+prefix+pid+b"\r\nother SetProcessId processId 0\n")
                self.assertEqual(fg.overlay_target(123, 456), expected)
            path.write_bytes(prefix+b"456\n"+prefix+b"123")
            self.assertEqual(fg.overlay_target(123, 456), "unknown")
            path.write_bytes(prefix+b"456\n"+b"x"*524288)
            self.assertEqual(fg.overlay_target(123, 456), "unknown")

    def test_invalid_or_unwritten_changes_are_not_published(self):
        with self.assertRaises(ValueError):
            self.update(dict(DEFAULTS, multiplier="5\nsource=1"))
        with self.assertRaises(ValueError):
            self.update(dict(DEFAULTS, source=1))
        for invalid in ({"target_fps": "60\nsource=1"}, {"target_fps": 1}, {"guard": 2},
                        {"adaptive": 240}, {"match_refresh": 2}):
            with self.subTest(invalid=invalid), self.assertRaises(ValueError):
                self.update({**DEFAULTS, "adaptive": 1, **invalid})
        self.worker.poll.return_value = 1
        self.update(dict(DEFAULTS, multiplier=5))
        self.worker.stdin.write.assert_not_called()
        self.worker.poll.return_value = None
        self.worker.stdin.flush.side_effect = BrokenPipeError
        with self.assertRaises(BrokenPipeError):
            self.update(dict(DEFAULTS, multiplier=5))
        self.assertEqual(self.events, [])
        self.assertEqual(self.applied["multiplier"], 3)

    def test_stats_require_all_checks_and_include_zero_intervals(self):
        meter = fg.Meter(TARGET[0], self.events.append)
        for line in ("@mfg 6", "@fps 60 360", CADENCE, SOURCE, fg.SIGNED_SDK, CADENCE):
            meter.accept(line)
        self.assertEqual(self.events, [{"type": "source", "width": 1920, "height": 1200}])
        meter.mapped = True
        meter.accept(CADENCE)
        self.assertEqual(self.events[-1], {"type": "stats", "input_fps": 60.0, "output_fps": 168.0,
                                          "real": 112, "generated": 224, "multiplier": 3})
        meter.accept("[dlssg] cadence: source=0 real=0 generated=0 seconds=1.000 multiplier=3")
        self.assertEqual(self.events[-1]["output_fps"], 0)
        self.assertEqual(meter.samples, 1)
        self.assertEqual(meter.seconds, 3)
        for _ in range(4):
            meter.accept(CADENCE.replace("source=120", "source=224"))
        self.assertEqual(sum(e["type"] == "warning" for e in self.events), 1)

    def test_engine_already_running_prevents_takeover(self):
        with patch.object(fg.win.kernel, "OpenMutexW", return_value=99), \
             patch.object(fg.win.kernel, "CloseHandle") as close, \
             self.assertRaisesRegex(RuntimeError, "另一个"):
            fg.ensure_engine_available()
        close.assert_called_once_with(99)

    def test_diagnostics_require_source_signature_and_mapping(self):
        for missing in ("source", "signed_sdk", "mapped"):
            with self.subTest(missing=missing):
                meter = fg.Meter(TARGET[0], self.events.append)
                meter.source = meter.signed_sdk = meter.mapped = True
                setattr(meter, missing, False)
                for line in (LATENCY, PACING, GUARD):
                    meter.accept(line)
                self.assertEqual((meter.latency, meter.pacing, meter.guard), (None, None, None))
                self.assertEqual(self.events, [])

    def test_verified_diagnostics_only_relay_known_metrics_and_keep_latest(self):
        lines = [LATENCY, PACING, GUARD, "[guard] 18 blocks of a repeating picture",
                 "[latency] Low Latency on", "[dlssg] pacing: other text", "[guard] in unknown pairs",
                 LATENCY.replace("21.3", "nan"), PACING.replace("3 of", "-3 of")]
        events = queue.SimpleQueue()
        fg.read_events(io.StringIO("".join(f"13:01:02.305  {line}\n" for line in lines)), events)
        meter = fg.Meter(TARGET[0], self.events.append)
        meter.source = meter.signed_sdk = meter.mapped = True
        for _ in range(3):
            meter.accept(events.get_nowait())
        self.assertTrue(events.empty())
        self.assertEqual(self.events, [
            dict(type="latency", avg_ms=21.3, p95_ms=29.7, frames=341, present_ms=4.1),
            dict(type="pacing", delay_ms=18.9, late=3, pairs=298, skipped=11, dropped=1),
            dict(type="guard", protected=286, pairs=299),
        ])
        for metric in ("latency", "pacing", "guard"):
            self.assertIn(dict(type=metric, **getattr(meter, metric)), self.events)
        for invalid in (LATENCY.replace("341", "0"), PACING.replace("3 of", "300 of"),
                        GUARD.replace("286", "300"), GUARD.replace("299", "0")):
            meter.accept(invalid)
        self.assertEqual(len(self.events), 3)
        meter.accept(LATENCY.replace("21.3", "19.0"))
        self.assertEqual(meter.latency["avg_ms"], 19.0)
        self.assertEqual(self.events[0]["avg_ms"], 21.3)
        self.assertEqual((meter.samples, meter.generated, meter.real), (0, 0, 0))
        meter.accept(fg.SIGNED_SDK)
        self.assertEqual((meter.latency, meter.pacing, meter.guard), (None, None, None))

    def test_hud_failure_surfaces_without_logging_other_text(self):
        events = queue.SimpleQueue()
        fg.read_events(io.StringIO("other text\n" + fg.HUD_UNAVAILABLE + "\n"), events)
        meter = fg.Meter(TARGET[0], self.events.append)
        meter.accept(events.get_nowait())
        self.assertTrue(events.empty())
        self.assertEqual(self.events[0]["type"], "warning")
        self.assertIn("界面保护", self.events[0]["message"])

    def test_cancel_during_validation_never_spawns(self):
        cancel = threading.Event()
        with patch.object(fg, "verify_files", side_effect=cancel.set), \
             patch.object(fg.win, "stop_requested", return_value=False), \
             patch.object(fg.subprocess, "Popen") as spawn:
            fg.run(TARGET, 3, True, cancel=cancel)
            spawn.assert_not_called()

    def simulate_session(self):
        # The simulated worker has no real NVIDIA application profile.
        self.enterContext(patch("framekite.game.smooth_motion.check_external"))
        self.worker.stdout = io.StringIO(SOURCE + "\n" + fg.SIGNED_SDK + "\n")
        # Run the reader synchronously for deterministic startup order.
        def reader(target, args, daemon):
            self.incoming = args[1]
            return Mock(start=lambda: target(*args))

        self.enterContext(patch.object(fg, "verify_files"))
        self.enterContext(patch.object(fg, "ensure_engine_available"))
        self.enterContext(patch.object(fg.win, "check_profile"))
        self.enterContext(patch.object(fg.win, "owner", return_value=TARGET[1]))
        self.enterContext(patch.object(fg.win, "window_geometry", return_value=None))
        self.enterContext(patch.object(fg.win.user, "GetForegroundWindow", return_value=TARGET[0]))
        self.enterContext(patch.object(fg.win, "stop_requested", return_value=False))
        self.enterContext(patch.object(fg.win, "worker_runtime", return_value=fg.RUNTIME))
        self.enterContext(patch.object(fg.subprocess, "Popen", return_value=self.worker))
        self.enterContext(patch.object(fg.threading, "Thread", reader))
        self.enterContext(patch.object(fg.time, "sleep"))

    def test_guard_requires_fresh_frequent_protection_and_real_frames_to_defer_stall(self):
        self.simulate_session()
        for enabled, guard, real_at, duration, should_stop in (
            (1, GUARD, 30, 37, False),
            (1, GUARD, 30, 66, True),  # Old protection cannot keep a stalled session alive.
            (1, GUARD, 1, 37, True),   # New guard reports without recent real frames.
            (1, GUARD, None, 37, True),
            (1, GUARD.replace("286", "1"), 30, 37, True),
            (0, GUARD, 30, 37, True),
        ):
            def tick(elapsed):
                if elapsed == real_at:
                    self.incoming.put(CADENCE.replace("224", "0"))
                if elapsed == 30:
                    self.incoming.put(guard)

            with self.subTest(enabled=enabled, guard=guard, real_at=real_at, duration=duration), \
                    patch.object(fg.time, "monotonic", side_effect=[0, 0, 1, 30, duration]):
                self.worker.stdout = io.StringIO(SOURCE + "\n" + fg.SIGNED_SDK + "\n")
                expected = (self.assertRaisesRegex(RuntimeError, "持续没有生成帧") if should_stop
                            else contextlib.nullcontext())
                with expected:
                    meter = fg.run(TARGET, 3, True, duration, tick, settings=dict(DEFAULTS, guard=enabled))
                    self.assertEqual((meter.samples, meter.generated), (0, 0))

    def test_live_session_verifies_then_updates_and_stops_own_child(self):
        self.simulate_session()
        cancel = threading.Event()
        self.changes.put(dict(DEFAULTS, multiplier=3, counter=0))

        def observe(event):
            self.events.append(event)
            if event["type"] == "sent":
                cancel.set()

        with patch.object(fg.time, "monotonic", side_effect=[0, 0, 1, 2]):
            fg.run(TARGET, 3, True, changes=self.changes, cancel=cancel, emit=observe)
        self.assertEqual([e["type"] for e in self.events], ["source", "verified", "sent"])
        self.assertEqual([c.args[0] for c in self.worker.stdin.write.call_args_list],
                         ["counter=0\n", "stop\n"])
        self.worker.wait.assert_called_once()

    def test_screen_limit_is_optional_and_toggle_does_not_reduce_multiplier(self):
        self.applied = fg.options(TARGET[0], 6, True, settings=DEFAULTS)
        self.assertEqual(self.applied["multiplier"], 6)
        self.assertEqual(self.applied["screen_limit"], 0)
        self.update(dict(DEFAULTS, screen_limit=1))
        self.update(DEFAULTS)
        self.assertEqual([c.args[0] for c in self.worker.stdin.write.call_args_list],
                         ["screen_limit=1\n", "screen_limit=0\n"])
        self.assertEqual(self.applied["multiplier"], 6)


if __name__ == "__main__":
    unittest.main()
