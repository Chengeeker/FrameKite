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

    def sample(self, i, *, period=360, now=None, **fields):
        frame = dict(self.frame, elapsedMs=period*i, accepted=120+10*i,
                     shown=180+20*i, inserted=20+10*i, generated=45+10*i)
        frame.update(fields)
        now = period*i/1000 if now is None else now
        self.progress.update(frame, now)
        return self.progress.reading(AUTO_VIDEO, now)

    def test_same_window_uses_worker_time_even_for_batched_reports(self):
        for i in range(5):
            reading = self.sample(i, now=10)
            self.assertIn("30.0 → 59.9 FPS", reading.compact)
        reading = self.sample(5, now=10)
        self.assertIn("27.8 → 55.6 FPS", reading.compact)
        self.assertIn("1.8 秒", reading.detail)
        self.assertIn("其中插值帧 27.8 FPS", reading.detail)
        self.assertIn("27.8 → 55.6 FPS", video_rates(self.progress.data))
        self.assertEqual(self.progress.data["source"], 29.97)
        self.assertEqual(self.progress.data["fps"], 59.94)
        self.assertFalse(reading.warn)

    def test_visible_interpolation_count_is_not_generated_count_or_net_gain(self):
        for i in range(6):
            reading = self.sample(i, accepted=30+10*i, shown=50+15*i,
                                  generated=15+12*i, inserted=5+6*i)
        self.assertIn("27.8 → 41.7 FPS", reading.compact)
        self.assertIn("其中插值帧 16.7 FPS", reading.detail)
        self.assertNotIn("其中插值帧 33.3 FPS", reading.detail)

    def test_low_or_negative_gain_survives_noisy_short_gauges_and_recovers(self):
        for i in range(6):
            reading = self.sample(i, shown=180+10*i, fps=30 if i % 2 else 60)
        self.assertTrue(reading.warn and reading.measured)
        self.assertIn("提升有限", reading.compact)
        self.assertIn("27.8 → 27.8 FPS", reading.compact)
        reading = self.sample(6, shown=234)
        self.assertTrue(reading.warn and reading.measured)
        self.assertIn("提交低于输入", reading.compact)
        self.assertIn("27.8 → 24.4 FPS", reading.compact)
        for i in range(7, 12):
            reading = self.sample(i, shown=234+20*(i-6))
        self.assertIn("27.8 → 55.6 FPS", reading.compact)
        self.assertFalse(reading.warn)

    def test_locked_cadence_exposes_losses_hidden_by_dropped_input(self):
        for outputs, label in ((34, "低于预估"), (56, "提升有限"), (72, "采纳偏低")):
            with self.subTest(outputs=outputs):
                self.progress = VideoProgress()
                for i in range(6):
                    reading = self.sample(i, period=356, locked=True, source=30, arrived=1000+32*i,
                                          accepted=100+21*i//5, shown=200+outputs*i//5,
                                          inserted=20+(outputs-21)*i//5)
                values = f"输入约 30.0 · 采纳 11.8 · 提交 {outputs/1.78:.1f} FPS"
                self.assertTrue(reading.warn and reading.measured)
                self.assertIn(label, reading.compact)
                self.assertIn(values, reading.compact)
                self.assertIn(values, reading.detail)
                self.assertIn(values, video_rates(self.progress.data))
                self.assertNotIn("11.8 →", reading.compact)
        for i in range(6, 12):
            reading = self.sample(i, period=356, locked=True, source=30,
                                  accepted=121+11*(i-5), shown=272+22*(i-5),
                                  inserted=71+11*(i-5))
        self.assertFalse(reading.warn)
        self.assertNotIn("输入约", reading.compact)

    def test_no_estimate_from_unlocked_changing_or_browser_capture_rates(self):
        for exception in (dict(locked=False), dict(source=24), dict(source=0), dict(source=None)):
            with self.subTest(exception=exception):
                self.progress = VideoProgress()
                for i in range(6):
                    row = dict(locked=True, source=30, arrived=20+54*i,
                               accepted=10+4*i, shown=30+7*i, inserted=20+3*i)
                    if i == 3:
                        row.update(exception)
                    reading = self.sample(i, **row)
                self.assertIn("11.1 → 19.4 FPS", reading.compact)
                self.assertNotIn("输入约", reading.compact)
                self.assertNotIn("150.0", reading.compact)

    def test_small_accepted_jitter_needs_no_third_number(self):
        for i in range(6):
            reading = self.sample(i, source=30, locked=True)
        self.assertIn("27.8 → 55.6 FPS", reading.compact)
        self.assertFalse(reading.warn)

    def test_inserted_wins_over_inference_including_zero_and_stalls(self):
        reading = self.sample(0, inserted=0)
        self.assertFalse(reading.measured)
        self.assertFalse(video_rates(self.progress.data))
        self.assertFalse(self.progress.confirming(AUTO_VIDEO, 0))
        self.assertTrue(self.sample(1, inserted=1).measured)
        for i in range(2, 7):
            reading = self.sample(i, now=.4, inserted=1)
        self.assertIn("暂无补帧", reading.compact)
        self.assertFalse(self.progress.confirming(AUTO_VIDEO, .4))
        self.assertFalse(video_rates(self.progress.data))
        self.assertTrue(self.sample(7, inserted=2).measured)

    def test_worker_gap_and_inference_reset_are_not_fresh_submissions(self):
        self.sample(0, now=0, inserted=8)
        reading = self.sample(1, now=0, elapsedMs=2500, inserted=8, generated=1)
        self.assertIn("暂无补帧", reading.compact)
        self.assertFalse(self.progress.confirming(AUTO_VIDEO, 0))

    def test_window_includes_both_duration_limits(self):
        for count in (3, 4):
            self.progress = VideoProgress()
            for i in range(count+1):
                reading = self.sample(i, period=500)
            self.assertIn("20.0 → 40.0 FPS", reading.compact)
            self.assertIn(f"{count/2:.1f} 秒", reading.detail)

    def test_window_does_not_bridge_pause_restart_or_counter_reset(self):
        for fields in (dict(state="Waiting"), dict(elapsedMs=0), dict(accepted=0),
                       dict(shown=0), dict(inserted=0), dict(elapsedMs=None)):
            with self.subTest(fields=fields):
                self.progress = VideoProgress()
                for i in range(6):
                    self.sample(i)
                reading = self.sample(6, **fields)
                if "state" in fields:
                    self.assertFalse(reading.measured)
                self.assertIn("30.0 → 59.9 FPS", self.sample(7).compact)

    def test_no_presented_progress_and_missing_worker_heartbeat(self):
        for i in range(6):
            reading = self.sample(i, shown=180, now=0)
        self.assertFalse(reading.measured)
        self.assertNotIn("FPS", reading.compact)
        self.assertTrue(self.sample(6).measured)
        self.assertFalse(self.progress.reading(AUTO_VIDEO, 5).measured)
        self.assertIn("30.0 → 59.9 FPS", self.sample(7, now=5).compact)

    def test_window_works_without_inserted_on_older_workers(self):
        for i in range(5):
            data = dict(self.frame, elapsedMs=400*i, accepted=10*i, shown=20*i, generated=10*i)
            self.progress.update(data, .4*i)
        self.assertIn("25.0 → 50.0 FPS", self.progress.reading(AUTO_VIDEO, 1.6).compact)
        self.assertNotIn("_periodMs", data)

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
                patch.object(video_regions, "aligned", return_value=True), \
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
            self.watch([0, 25], [dict(self.frame, generated=0)] * 2, [True, True])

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
