"""Fullscreen transitions on a pinned browser. No live windows or graphics devices."""
from contextlib import contextmanager
from dataclasses import dataclass, replace
from pathlib import Path
import unittest
from unittest.mock import Mock, patch

from framekite import windows_api as win
from framekite.video import browser_target, video_regions, video_session
from framekite.video.video_profiles import Video
from tests.unit.test_video import browser


WINDOW = win.WindowGeometry(*browser(False).geometry)
FULL = win.WindowGeometry(*browser().geometry)
OUTPUT = 423


class SelectionTests(unittest.TestCase):
    def select(self, original, current):
        with (patch.object(browser_target, "locations", return_value={original.path: original.key}),
              patch.object(browser_target, "foreground", return_value=current),
              patch.object(browser_target.time, "sleep"),
              patch.object(browser_target.time, "monotonic", side_effect=iter(range(10)))):
            return browser_target.wait_selected(lambda: False, requested=original)

    def test_fullscreen_during_shortcut_preflight(self):
        window = browser(False)
        for target in (browser(), replace(window, display=(3840, 2160))):
            with self.subTest(target=target):
                self.assertEqual(self.select(window, target), target)

    def test_resize_does_not_allow_retargeting(self):
        original = browser(False)
        for change in (dict(caption=101), dict(caption=None), dict(hwnd=77), dict(pid=88),
                       dict(key="edge"), dict(path=Path("X:/Other/chrome.exe"))):
            with self.subTest(change=change), self.assertRaises(RuntimeError):
                self.select(original, replace(browser(), **change))


@dataclass(frozen=True)
class Sample:
    window: win.WindowGeometry
    count: int
    capture: win.WindowGeometry | None = None
    output: win.WindowGeometry | None = None
    focus: str = "active"
    hidden: bool = False


class LiveResizeTests(unittest.TestCase):
    def watch(self, samples, *, config=None, exit_tick=None):
        # Geometry, engine statistics and the actual overlay can all settle
        # on different ticks. Drive them independently against a synthetic clock.
        source = replace(browser(False), geometry=WINDOW)
        session = video_session.VideoSession(config or Video(generator="rife"))
        worker = Mock(pid=55)
        worker.process.poll.side_effect = lambda: 0 if tick == exit_tick else None
        events = []
        tick = 0

        def advance(*_):
            nonlocal tick
            tick += 1

        def monitor(hwnd, pid):
            self.assertEqual((hwnd, pid), source.target)
            return samples[tick].window

        def bounds(hwnd):
            row = samples[tick]
            self.assertIn(hwnd, (source.hwnd, OUTPUT))
            size = row.window if hwnd == source.hwnd else (row.output or row.window)
            return 0, 0, size.frame_w, size.frame_h

        def drain():
            row = samples[tick]
            size = row.capture or row.window
            return [dict(type="rates", state="Interpolating", width=size.frame_w, height=size.frame_h,
                         source=30, fps=60, generated=row.count, shown=row.count * 2)]

        worker.drain.side_effect = drain
        with (patch.object(session, "_stop", side_effect=lambda: tick >= len(samples)),
              patch.object(session.cancel, "wait", side_effect=advance),
              patch.object(session, "_emit", side_effect=lambda kind, **kw: events.append((kind, tick))),
              patch.object(video_session.time, "monotonic", side_effect=lambda: .35 * tick),
              patch.object(browser_target.Browser, "focus_state", side_effect=lambda *_: samples[tick].focus),
              patch.object(win, "window_geometry", side_effect=monitor),
              patch.object(win, "bounds", return_value=((0, 0), source.display)),
              patch.object(video_regions, "find_output", return_value=OUTPUT),
              patch.object(video_regions, "cloaked", side_effect=lambda _: samples[tick].hidden),
              patch.object(video_regions, "bounds", side_effect=bounds)):
            reason = session._watch(source, worker)
        return [(event, i) for event, i in events if event in ("resizing", "active")], reason

    def test_window_fullscreen_window_keeps_working(self):
        samples = [Sample(size, i) for i, size in enumerate([WINDOW]*2 + [FULL]*4 + [WINDOW]*4, 1)]
        events, _ = self.watch(samples)
        self.assertEqual([kind for kind, _ in events], ["active", "resizing", "active", "resizing", "active"])
        self.assertTrue(3 <= events[2][1] < 6)
        self.assertGreaterEqual(events[4][1], 7)

    def test_resize_before_first_report_discards_small_window(self):
        samples = [Sample(FULL, 1, capture=WINDOW), Sample(FULL, 2), Sample(FULL, 3)]
        events, _ = self.watch(samples)
        self.assertEqual(events, [("resizing", 0), ("active", 2)])

    def test_paused_during_resize_is_not_a_dead_worker(self):
        # More than the 10 s watchdog, with regular reports and no new frames.
        samples = [Sample(WINDOW, 1)] + [Sample(FULL, 1, hidden=True)]*36 + [Sample(FULL, 2)]*3
        events, _ = self.watch(samples)
        self.assertEqual(events, [("active", 0), ("resizing", 1), ("active", 37)])

    def test_old_output_that_never_resizes_requests_reopen(self):
        samples = [Sample(WINDOW, 1)] + [Sample(FULL, i, output=WINDOW) for i in range(2, 20)]
        events, result = self.watch(samples)
        self.assertEqual(events[:2], [("active", 0), ("resizing", 1)])
        self.assertIs(result, video_session._STALLED)

    def test_style_only_fullscreen_change_requires_new_output(self):
        same = WINDOW._replace(style=0)
        events, _ = self.watch([Sample(WINDOW, 10), Sample(same, 10), Sample(same, 12)])
        self.assertEqual(events, [("active", 0), ("resizing", 1), ("active", 2)])

    def test_old_fullscreen_layer_is_detected_before_counters_advance(self):
        for previous in (FULL, WINDOW):
            samples = [Sample(WINDOW, 1), Sample(FULL, 2), Sample(FULL, 3)]
            samples += [Sample(WINDOW, 3, output=previous)] * 6
            events, result = self.watch(samples)
            self.assertIs(result, video_session._STALLED)
            self.assertNotIn(("active", 4), events)

    def test_heartbeat_or_moving_layer_over_old_position_is_not_enough(self):
        for stale in (True, False):
            samples = [Sample(WINDOW, 1)]
            samples.extend(Sample(WINDOW, 1 if stale else i, output=WINDOW if stale else FULL)
                           for i in range(2, 9))
            events, result = self.watch(samples)
            self.assertIs(result, video_session._STALLED)
            self.assertEqual(events[0], ("active", 0))

    def test_new_submissions_are_not_mistaken_for_stalled_capture(self):
        guard = video_session.OutputGuard()
        for i in range(15):
            now = i * .36
            guard.report({"shown": i+1}, now)
            self.assertFalse(guard.stuck(True, True, now))
        self.assertFalse(guard.stuck(False, False, 30))
        self.assertFalse(guard.stuck(True, True, 31))

    def test_lossless_only_withdraws_the_live_video_child(self):
        src = browser()
        for pid, output, owned, exited, hide in (
            (src.pid, OUTPUT, True, None, False), (55, src.hwnd, True, None, False),
            (55, OUTPUT, False, None, False), (55, OUTPUT, True, 0, False),
            (55, OUTPUT, True, None, True),
        ):
            worker = Mock(pid=pid)
            worker.process.poll.return_value = exited
            with (patch.object(video_regions, "find_output", return_value=output),
                  patch.object(video_regions, "is_output", return_value=owned),
                  patch.object(win.user, "ShowWindowAsync") as asked):
                video_regions.withdraw_lossless(src, worker)
                if hide:
                    asked.assert_called_once_with(OUTPUT, 0)
                else:
                    asked.assert_not_called()

    def test_live_top_accepts_only_verified_region_and_private_window(self):
        box = (0, 317, 2560, 1440)
        for owned, region in ((True, box), (False, box), (True, None), (True, (0,0,2560,1440))):
            with (patch.object(video_regions, "is_output", return_value=owned),
                  patch.object(video_regions, "read_region", return_value=region) as query):
                if owned and region == box:
                    self.assertEqual(video_regions.live_top(OUTPUT, 55, (2560,1440)), box)
                else:
                    with self.assertRaises(RuntimeError):
                        video_regions.live_top(OUTPUT, 55, (2560,1440))
                    if not owned:
                        query.assert_not_called()

    def test_rtx_only_exits_on_resize_before_new_report(self):
        cfg = Video(generate=False, scale=True, scaler="vsr")
        events, result = self.watch([Sample(FULL, 0, capture=WINDOW)], config=cfg, exit_tick=0)
        self.assertEqual(events, [("resizing", 0)])
        self.assertIs(result, video_session._REOPEN)

    def test_resize_waits_for_visible_interpolations_even_when_render_count_rises(self):
        resize = video_session.Resize(browser(), 1)
        frame = dict(width=FULL.frame_w, height=FULL.frame_h, shown=80, generated=42, inserted=36)
        self.assertFalse(resize.fresh(frame, 1.1))
        self.assertFalse(resize.fresh(dict(frame, shown=83, generated=44), 1.5))
        self.assertTrue(resize.fresh(dict(frame, shown=85, generated=45, inserted=37), 1.9))

    def test_old_capture_or_output_cannot_confirm_new_size(self):
        for lag in ({"capture": WINDOW}, {"output": WINDOW}):
            with self.subTest(lag=lag):
                samples = [Sample(WINDOW, 1)] + [Sample(FULL, i, hidden=True, **lag) for i in range(2, 6)]
                samples += [Sample(FULL, i) for i in range(6, 10)]
                events, _ = self.watch(samples)
                self.assertEqual([kind for kind, _ in events], ["active", "resizing", "active"])
                self.assertGreaterEqual(events[-1][1], 5)

    def test_matching_size_still_needs_new_frames(self):
        samples = [Sample(WINDOW, 40)] + [Sample(FULL, 40, hidden=True)]*4 + [Sample(FULL, i) for i in range(41, 45)]
        events, _ = self.watch(samples)
        self.assertEqual([kind for kind, _ in events], ["active", "resizing", "active"])
        self.assertGreaterEqual(events[-1][1], 5)

    def test_intermediate_sizes_do_not_reactivate(self):
        mid = win.WindowGeometry(1600, 900, 1604, 908, 123)
        samples = [Sample(size, i) for i, size in enumerate([WINDOW, mid, FULL, mid] + [FULL]*4, 1)]
        events, _ = self.watch(samples)
        self.assertEqual([kind for kind, _ in events], ["active", "resizing", "active"])
        self.assertGreaterEqual(events[-1][1], 5)

    def test_focus_or_caption_change_during_resize_ends_watch(self):
        for focus, message in (("changed", "标题"), ("other", "离开")):
            with self.subTest(focus=focus):
                events, reason = self.watch([Sample(WINDOW, 1), Sample(FULL, 2)]
                                            + [Sample(FULL, 3, focus=focus)]*3)
                self.assertEqual([kind for kind, _ in events], ["active", "resizing"])
                self.assertIn(message, reason)


class WaitingTests(unittest.TestCase):
    def test_wait_for_compatible_size_rechecks_window_before_start(self):
        for cfg, source, target, mode in (
            (Video(), browser(False), browser(), "fullscreen"),
            (Video(scale=True), browser(), browser(False), "window"),
            (Video(generate=False, scale=True, scaler="vsr"),
             replace(browser(False), geometry=(400, 240, 404, 248, 123)), browser(), "larger"),
        ):
            with (self.subTest(mode=mode),
                  patch.object(win, "stop_requested", return_value=False),
                  patch.object(browser_target.Browser, "still_selected", return_value=True),
                  patch.object(win, "bounds", return_value=((0, 0), source.display)),
                  patch.object(win, "window_geometry", side_effect=[
                      source.geometry, target.geometry, target.geometry]),
                  patch.object(video_session.time, "monotonic", side_effect=iter(range(10))),
                  patch.object(browser_target, "foreground", return_value=target) as verify,
                  patch.object(video_session, "open_worker") as launch):
                session = video_session.VideoSession(cfg)
                with patch.object(session.cancel, "wait"), patch.object(session, "_watch", return_value="done"):
                    self.assertEqual(session._run_window(source), "done")
                self.assertEqual(session.events.get_nowait()["mode"], mode)
                verify.assert_called_once_with(only=source.key)
                launch.assert_called_once_with(cfg, target)

    def test_cancel_or_new_tab_while_waiting_does_not_launch(self):
        for cancel in (False, True):
            session = video_session.VideoSession(Video())
            source = browser(False)
            with (self.subTest(cancel=cancel),
                  patch.object(win, "stop_requested", return_value=False),
                  patch.object(browser_target.Browser, "still_selected", return_value=True),
                  patch.object(win, "bounds", return_value=((0, 0), source.display)),
                  patch.object(win, "window_geometry", return_value=FULL),
                  patch.object(session.cancel, "wait", side_effect=lambda _: cancel and session.cancel.set()),
                  patch.object(video_session.time, "monotonic", side_effect=iter(range(10))),
                  patch.object(browser_target, "foreground", return_value=replace(browser(), caption=999)),
                  patch.object(video_session, "open_worker") as launch):
                session._run_window(source)
                launch.assert_not_called()
                self.assertEqual(session.cancel.is_set(), cancel)

    def test_lossless_withdrawal_precedes_close_on_fullscreen_exit(self):
        session = video_session.VideoSession(Video())
        order = []

        @contextmanager
        def worker(*_):
            try:
                yield Mock()
            finally:
                order.append("close")

        with (patch.object(win, "stop_requested", return_value=False),
              patch.object(video_session, "open_worker", worker),
              patch.object(session, "_watch", return_value=video_session._REOPEN),
              patch.object(session, "_wait_size", return_value=None),
              patch.object(video_regions, "withdraw_lossless", side_effect=lambda *_: order.append("hide"))):
            session._run_window(browser())
        self.assertEqual(order, ["hide", "close"])

    def test_repeatedly_stuck_workers_cannot_start_a_reconnect_loop(self):
        session = video_session.VideoSession(Video(generator="rife"))
        with (patch.object(win, "stop_requested", return_value=False),
              patch.object(browser_target.Browser, "still_selected", return_value=True),
              patch.object(video_session, "open_worker") as launch,
              patch.object(session, "_wait_size", return_value=browser(False)),
              patch.object(session, "_watch", return_value=video_session._STALLED)):
            with self.assertRaisesRegex(RuntimeError, "浏览器原画"):
                session._run_window(browser())
            self.assertEqual(launch.call_count, 2)
            self.assertEqual(launch.return_value.__exit__.call_count, 2)

    def test_reopen_closes_previous_worker_before_recapturing(self):
        cfg = Video(generate=False, scale=True, scaler="vsr")
        session = video_session.VideoSession(cfg)
        history = []

        @contextmanager
        def worker(config, source):
            self.assertEqual(config, cfg)
            history.append(("open", source))
            try:
                yield Mock()
            finally:
                history.append(("close", source))

        old, new = browser(False), browser()
        with (patch.object(win, "stop_requested", return_value=False),
              patch.object(browser_target.Browser, "still_selected", return_value=True),
              patch.object(video_session, "open_worker", worker),
              patch.object(session, "_wait_size", return_value=new),
              patch.object(session, "_watch", side_effect=[video_session._REOPEN, "done"])):
            self.assertEqual(session._run_window(old), "done")
        self.assertEqual(history, [("open", old), ("close", old), ("open", new), ("close", new)])
