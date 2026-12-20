"""Output confirmation, independent of playback, GPU or browser availability."""
from dataclasses import replace
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import Mock, patch

from framekite.video import browser_target, video_regions, video_session
from framekite.video.video_profiles import AUTO_VIDEO, HudPreference, Video
from framekite.video.video_status import VideoProgress, video_rates
from tests.unit.test_video import browser


class VideoProgressTests(unittest.TestCase):
    def setUp(self):
        self.progress = VideoProgress()
        self.frame = dict(type="rates", source=29.97, fps=59.94, shown=90, generated=45,
                          state="Interpolating", model="rife-v4.6")
        self.cfg = replace(AUTO_VIDEO, scale=True, scaler="vsr")

    def test_receiving_before_first_frame_is_not_confirmation(self):
        self.assertFalse(self.progress.reading(self.cfg, 0).measured)
        for frame in (dict(self.frame, shown=0), dict(self.frame, generated=0),
                      dict(self.frame, fps=0), dict(self.frame, source=0)):
            p = VideoProgress()
            p.update(frame, 0)
            self.assertFalse(p.reading(self.cfg, 0).measured)
            self.assertFalse(video_rates(frame))

    def test_real_reading_and_external_rtx_are_independent(self):
        self.progress.update(dict(self.frame, vsrUnavailable=True), 0)
        first = self.progress.reading(self.cfg, 0)
        self.assertTrue(first.measured and first.warn)
        self.assertIn("30.0 → 59.9 FPS", first.compact)
        self.assertIn("RTX 未生效", first.detail)
        self.progress.update(dict(self.frame, generated=51, shown=102, enhancing=True), .4)
        self.assertIn("RTX 已生效", self.progress.reading(self.cfg, .4).compact)
        self.assertNotIn("RTX", self.progress.reading(AUTO_VIDEO, .4).detail)

    def test_old_totals_do_not_hide_a_stall_or_reuse_old_fps(self):
        self.progress.update(self.frame, 0)
        self.progress.update(self.frame, 2)
        frozen = self.progress.reading(AUTO_VIDEO, 2)
        self.assertNotIn("FPS", frozen.compact)
        self.assertFalse(frozen.measured)
        self.progress.update(dict(self.frame, shown=110), 2.4)
        self.assertIn("暂无补帧", self.progress.reading(AUTO_VIDEO, 2.4).compact)
        self.progress.update(dict(self.frame, shown=140, generated=55), 3)
        self.assertTrue(self.progress.reading(AUTO_VIDEO, 3).measured)
        self.assertFalse(self.progress.reading(AUTO_VIDEO, 5.2).measured)

    def test_bypass_waiting_and_counter_reset(self):
        for i, state in enumerate(("Bypass","Waiting")):
            self.progress.update(dict(self.frame, state=state), i)
            self.assertFalse(self.progress.reading(AUTO_VIDEO, i).measured)
        self.progress.update(dict(self.frame, shown=1, generated=0), 2)
        self.assertFalse(self.progress.reading(AUTO_VIDEO, 2).measured)

    def test_only_report_persistent_low_gain(self):
        self.progress.update(dict(self.frame, fps=30), 0)
        self.assertFalse(self.progress.reading(AUTO_VIDEO, 0).warn)
        self.progress.update(dict(self.frame, fps=30, shown=140, generated=46), 2)
        self.assertIn("提升有限", self.progress.reading(AUTO_VIDEO, 2).compact)
        self.progress.update(dict(self.frame, shown=170, generated=60), 2.5)
        self.assertFalse(self.progress.reading(AUTO_VIDEO, 2.5).warn)

    def test_enhancement_alone_never_claims_frame_generation(self):
        cfg = replace(self.cfg, generate=False)
        self.progress.update(dict(enhanceOnly=True, enhancing=True, shown=13, enhanceMs=1.1), 0)
        reading = self.progress.reading(cfg, .4)
        self.assertIn("原帧率", reading.compact)
        self.assertNotIn("补帧", reading.title)
        self.assertTrue(reading.measured)

    def test_cloaked_output_does_not_confirm_active(self):
        session = video_session.VideoSession(Video(generator="rife"))
        worker = Mock(pid=55)
        worker.drain.return_value = [self.frame]
        worker.process.poll.return_value = None
        with patch.object(browser_target.Browser, "focus_state", return_value="active"), \
                patch.object(session, "_stop", side_effect=[False, True]), \
                patch.object(video_session.win, "window_geometry", return_value=browser().geometry), \
                patch.object(video_regions, "find_output", return_value=423), \
                patch.object(video_regions, "cloaked", return_value=True):
            session._watch(browser(), worker)
        self.assertEqual(session.events.get_nowait()["type"], "rates")
        self.assertTrue(session.events.empty())

    def watch(self, ticks, frames, cloaked, cfg=None):
        session = video_session.VideoSession(cfg or Video(generator="rife"))
        worker = Mock(pid=55)
        worker.drain.side_effect = [[f] if f else [] for f in frames]
        worker.process.poll.return_value = None
        clock = iter([0, *ticks])
        with patch.object(browser_target, "FocusGuard") as guard, \
                patch.object(session, "_stop", side_effect=[False]*len(ticks)+[True]), \
                patch.object(session.cancel, "wait"), \
                patch.object(video_session.time, "monotonic", side_effect=clock.__next__), \
                patch.object(video_session.win, "window_geometry", return_value=browser().geometry), \
                patch.object(video_regions, "find_output", return_value=423), \
                patch.object(video_regions, "cloaked", side_effect=cloaked):
            guard.return_value.state.return_value = "active"
            session._watch(browser(), worker)
        events = []
        while not session.events.empty():
            kind = session.events.get_nowait()["type"]
            if kind != "rates":
                events.append(kind)
        return events

    def test_pause_does_not_expire_during_model_rebuild_or_idle(self):
        for state in ("Starting", "Waiting", "Bypass", "Interpolating"):
            idle = dict(self.frame, state=state, fps=0)
            frames = [self.frame, idle, idle, idle, idle, self.frame,
                      dict(self.frame, shown=100, generated=50)]
            self.assertEqual(self.watch([0, .5, 1.3, 8, 32, 32.5, 33], frames,
                                        [False, True, True, True, True, False, False]),
                             ["active", "paused", "active"])

    def test_dead_reporter_and_no_initial_frame_still_time_out(self):
        with self.assertRaisesRegex(RuntimeError, "停止回报"):
            self.watch([0, 11], [self.frame, None], [False])
        with self.assertRaisesRegex(RuntimeError, "有效的生成帧"):
            self.watch([0, 25], [dict(self.frame, generated=0)] * 2, [])

    def test_rtx_only_passthrough_is_visible_and_enhanced(self):
        cfg = Video(generate=False, scale=True, scaler="vsr")
        data = dict(type="rates", state="Bypass", enhanceOnly=True, enhancing=True, shown=8)
        self.assertEqual(self.watch([0], [data], [False], cfg), ["active"])
        self.progress.update(data, 0)
        self.assertTrue(self.progress.reading(cfg, .5).measured)

    def test_capture_and_inference_wait_are_not_interpolation(self):
        self.progress.update(dict(self.frame, arrived=82), 0)
        self.progress.update(dict(self.frame, arrived=82), 3)
        self.assertIn("浏览器", self.progress.reading(self.cfg, 3).compact)
        self.progress.update(dict(self.frame, state="Starting", arrived=82), 4)
        self.assertIn("准备模型", self.progress.reading(self.cfg, 4).compact)

    def test_hud_preference_is_optional_and_handles_conflicts(self):
        with TemporaryDirectory() as tmp:
            file = Path(tmp).resolve() / "video-hud.json"
            store = HudPreference(file)
            other = HudPreference(file)
            self.assertTrue(store.enabled)
            self.assertFalse(file.exists())
            store.save(False)
            self.assertFalse(HudPreference(file).enabled)
            with self.assertRaises(ValueError):
                other.save(False)
            file.write_text('{"version":1,"enabled":1}', encoding="utf-8")
            invalid = HudPreference(file)
            self.assertTrue(invalid.warning)
            with self.assertRaises(ValueError):
                invalid.save(True)
            self.assertFalse(file.with_name("video.json").exists())
