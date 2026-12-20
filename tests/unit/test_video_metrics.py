"""Only synthetic events; no Qt, Windows, browser, paths or worker processes."""
import json
import unittest
from unittest.mock import Mock

from tests.checks.video_metrics import VideoMetrics


class TestVideoMetrics(unittest.TestCase):
    def setUp(self):
        self.source = Mock(hwnd=981234, target=(981234, 984321))
        self.source.still_selected.return_value = True
        self.metrics = VideoMetrics(self.source)

    def active(self, now=0, worker=991234):
        self.metrics.observe(dict(type="active", source=self.source.target, worker=worker), now)

    def rate(self, now, **fields):
        self.metrics.observe({"type": "rates", "state": "Interpolating", **fields}, now)

    def test_worker_elapsed_clock_is_preferred_over_bunched_ui_events(self):
        self.rate(0, state="Starting", fps=0, shown=0)
        self.active()
        for i in range(7):
            self.rate(1, elapsedMs=5000+i*400, source=30, fps=60, shown=90+i*24,
                      generated=60+i*15, inserted=43+i*12, accepted=47+i*12, arrived=90+i*20,
                      skipped=40+i*8, missed=4+i, late=i*2, locked=True, enhancing=False,
                      vsrUnavailable=True, inference=4+i, delay=55)
        stats = self.metrics.summary()
        self.assertEqual(stats["before_output"], {"Starting": 1})
        self.assertEqual(stats["samples"], 7)
        self.assertEqual(stats["flags_pct"]["nativeClock"], 100)
        self.assertEqual(stats["flags_pct"]["vsrUnavailable"], 100)
        self.assertEqual(stats["flags_pct"]["enhancing"], 0)
        self.assertEqual(stats["gauges"]["inference"]["p50"], 7)
        self.assertEqual(stats["gauges"]["inference"]["p95"], 9.7)
        self.assertEqual(stats["counters"]["shown"]["total"], 144)
        self.assertEqual(stats["counters"]["missed"]["total"], 6)
        self.assertEqual(stats["counters"]["late"]["total"], 12)
        for key, rate in {"shown": 60, "generated": 37.5, "inserted": 30, "skipped": 20}.items():
            self.assertEqual(stats["counters"][key]["per_s"], rate)
            self.assertEqual(stats["counters"][key]["rate"]["p05"], rate)
        self.assertEqual(stats["shown_minus_accepted"]["p50"], 30)

    def test_old_worker_stalls_and_small_gains_are_not_hidden(self):
        self.active()
        for i, fps in enumerate((0, 25, 32, 61)):
            if i == 1:
                self.metrics.observe(dict(type="paused"), .9)
            if i == 2:
                self.active(1.9)
            self.rate(i, source=30, fps=fps, shown=(100, 100, 132, 193)[i],
                      accepted=100+30*i, state="Waiting" if i == 1 else "Interpolating")
        stats = self.metrics.summary()
        self.assertEqual(stats["flags_pct"]["nativeClock"], 0)
        self.assertEqual(stats["flags_pct"]["paused"], 25)
        self.assertEqual(stats["states"]["Waiting"], 1)
        self.assertNotIn("inserted", stats["counters"])
        self.assertEqual(stats["fps_minus_source"]["negative_pct"], 50)
        self.assertEqual(stats["fps_minus_source"]["at_most_2_pct"], 75)
        self.assertEqual(stats["shown_minus_accepted"]["negative_pct"], 33.3)
        self.assertEqual(stats["shown_minus_accepted"]["at_most_2_pct"], 66.7)
        self.assertEqual(stats["gauges"]["fps"]["min"], 0)
        self.assertGreater(stats["gauges"]["fps"]["sd"], 0)
        self.assertEqual(self.metrics.summary(warmup=2)["counters"]["shown"]["total"], 61)

    def test_never_bridge_resize_reset_or_missing_reports(self):
        self.active()
        self.rate(0, shown=100)
        self.rate(1, shown=150)
        self.metrics.observe(dict(type="resizing", hwnd=self.source.hwnd), 1.2)
        self.rate(1.6, shown=160)
        self.active(2, worker=333)
        self.rate(2, shown=9999)
        self.rate(3, shown=10009)
        self.rate(4, shown=0)
        self.rate(5, shown=20)
        self.rate(10, shown=1000)
        self.rate(11, shown=1040)
        stats = self.metrics.summary()
        self.assertEqual(stats["segments"], 4)
        self.assertEqual(stats["counters"]["shown"]["seconds"], 4)
        self.assertEqual(stats["counters"]["shown"]["total"], 120)
        self.assertEqual(stats["counters"]["shown"]["per_s"], 30)

    def test_foreground_loss_or_other_process_ends_collection(self):
        self.active()
        self.rate(0, fps=39)
        self.source.still_selected.return_value = False
        self.rate(.4, fps=100)
        self.source.still_selected.return_value = True
        self.rate(.8, fps=100)
        self.assertEqual(self.metrics.summary()["samples"], 1)
        for event in [dict(type="connecting", hwnd=4),
                      dict(type="active", source=(self.source.hwnd, 4), worker=8),
                      dict(type="done")]:
            self.metrics = VideoMetrics(self.source)
            self.metrics.observe(event)
            self.active()
            self.rate(1, source=30, shown=100)
            self.assertEqual(self.metrics.summary()["samples"], 0)

    def test_foreign_worker_and_near_second_rounding(self):
        self.active()
        for i in range(6):
            self.rate(1000000, worker=991234, elapsedMs=i*200, shown=i*32, accepted=i*30)
        self.rate(1000001, worker=234, elapsedMs=1200, shown=999)
        stats = self.metrics.summary()
        self.assertEqual(stats["samples"], 6)
        self.assertEqual(stats["shown_minus_accepted"]["p50"], 10)
        self.assertEqual(stats["events"]["unselected"], 1)

    def test_allow_only_explicit_numeric_fields_and_known_states(self):
        self.metrics = VideoMetrics(self.source, gauges=("renderMs",), counters=("dropCount",))
        self.active()
        for i in range(2):
            self.rate(i, dropCount=i, renderMs=3, hwnd=self.source.hwnd, state="PRIVATE",
                      model="PRIVATE", url="PRIVATE", pid=984321, source="PRIVATE",
                      fps=float("nan"), delay=float("inf"), shown=True, accepted=-1)
        stats = self.metrics.summary()
        encoded = json.dumps(stats, allow_nan=False)
        for secret in ("PRIVATE", "981234", "984321", "991234"):
            self.assertNotIn(secret, encoded)
        self.assertEqual(stats["states"], {"Other": 2})
        self.assertEqual(set(stats["gauges"]), {"renderMs"})
        self.assertEqual(set(stats["counters"]), {"dropCount"})
