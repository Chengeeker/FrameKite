"""Closed-loop control and diagnostic provenance. All times are synthetic."""
import io
import json
import queue
import unittest
from types import SimpleNamespace

from framekite.diagnostics.frame_trace import Present, _parse
from framekite.game.genshin_mfg import send_latest, effect_options
from framekite.diagnostics.live_metrics import marked_pacing
from framekite.diagnostics.pair_timing import PairTracker, summarize, cadence
from framekite.game.profiles import DEFAULTS, SMART_BUFFER, ORIGINAL_PACING, RESPONSIVE_PACING, STEADY_PACING
from framekite.diagnostics.session_record import SessionRecord
from framekite.game.smart_pacing import SmartPacing, TURN_SETTLE


def sequence(start, hz=90, n=54, lag=.012, late=(4,12,27,32), arrival=True, ratio=3,
             missing=False, first_index=0, late_gap=.0068):
    rows = []
    for i in range(first_index, first_index+n):
        t = start+i/hz
        step = 1/hz/ratio
        prev = t-1/hz
        gap = late_gap if i in late else step
        ready = prev+(.002 if arrival and i in late else -.0015)
        for j in range(1,ratio):
            ts = prev+gap+(1/hz-gap)*(j-1)/(ratio-1)
            rows.append(Present(ts,True,0.,i,ready,prev+step*j-lag))
        rows.append(Present(t,False,t-lag,i,ready,t-lag))
    return [tuple(r) for r in rows] if missing else rows


class TimingTests(unittest.TestCase):
    def test_parser_keeps_hud_when_pair_data_invalid(self):
        line = b'23.123,1,23.111,138,23.120,0,0,0,0,0,1,1'
        sample = _parse(line)
        self.assertEqual((sample.sequence,sample.ready,sample.content),(138,23.12,23.111))
        for bad in (line.replace(b'23.120',b'inf'), line.replace(b'138',b'-1'),
                    line.replace(b'23.111',b'nan'),line.replace(b'138',b'junk')):
            self.assertEqual(_parse(bad),(23.123,True,0))
            self.assertFalse(hasattr(_parse(bad),"sequence"))

    def test_stage_boundaries_real_only_and_sequence_hole(self):
        tracker = PairTracker()
        rows = sequence(2.)
        rows[12].sequence += 3
        pairs = [p for row in rows if (p:=tracker.push(row))]
        self.assertEqual(len(pairs),53)
        self.assertTrue(pairs[3].broken)
        self.assertIsNone(pairs[3].arrival)
        self.assertAlmostEqual(pairs[11].arrival,.002)
        self.assertAlmostEqual(pairs[11].gap,.0068)
        self.assertAlmostEqual(pairs[11].delay,.012)
        self.assertAlmostEqual(pairs[11].gap-pairs[11].arrival,.0048)
        self.assertAlmostEqual(pairs[0].arrival,-.0015)
        pairs.append(tracker.push((2.6,False,2.588)))
        result=summarize(pairs)
        self.assertEqual((result["pairs"],result["timed"],result["discontinuous"],
                          result["late"],result["no_generated"],result["enqueue_shift"]),
                         (54,52,1,3,1,3))

    def test_report_only_keeps_relative_summaries(self):
        record = SessionRecord(DEFAULTS,180,False)
        rows = sequence(12345.)
        record.accept(dict(type="rates",frames=rows[:13],pair_timing={"junk":1}))
        record.accept(dict(type="rates",frames=rows[13:]))
        report,_=record.take("session")
        stats = report["events"][-1]["pair_timing"]
        self.assertEqual(stats["late"],4)
        self.assertEqual(stats["timed"],50)
        text=json.dumps(report)
        for raw in ("12345.", "junk", "sequence", "content", "ready_at"):
            self.assertNotIn(raw,text)
        record.accept(dict(type="rates_reset"))
        record.accept(dict(type="rates",frames=sequence(12345.6)))
        self.assertEqual(record.events[-1]["pair_timing"]["timed"],53)

    def test_cadence_at_120_on_a_180_hz_screen(self):
        for bias in (1,2):
            period = cadence([1/180,2/180]*22+[bias/180,.087])
            self.assertLess(abs(1/period-120),1)

    def test_marker_tail_with_cross_batch_and_invalid_optional_metadata(self):
        record = SessionRecord(DEFAULTS,180,False)
        record.started -= 2.
        rows = sequence(2.)
        record.mark(False)
        record.accept(dict(type="rates",frames=rows[:13]))
        record.accept(dict(type="rates",frames=rows[13:]))
        report,_=record.take("mark")
        self.assertTrue(all(len(f)==3 for f in report["frames"]))
        self.assertIn((12,11111,2000),report["first_stages"])
        info=marked_pacing(report)
        self.assertEqual(info["timed"],2)
        self.assertEqual((info["arrival_ms"],info["after_ms"]),(2.,4.8))
        bad=dict(report,first_stages=[[12,11111,7400],[36,None,2000],"bad"])
        self.assertNotIn("timed",marked_pacing(bad))
        self.assertNotIn("first_stages",record.take("session")[0])


class ControlTests(unittest.TestCase):
    def setUp(self):
        self.pace=SmartPacing(1.,first_pacing=RESPONSIVE_PACING)
        self.worker=SimpleNamespace(stdin=io.StringIO(),poll=lambda:None)
        self.applied=effect_options(dict(DEFAULTS,queue=SMART_BUFFER))
        self.events=[]
        self.meter=SimpleNamespace(report=lambda kind,**args:self.events.append((kind,args)))
        self.rows=sequence(1.)

    def update(self, at, rows=(), turning=False, foreground=True):
        self.pace.update(at,rows,self.worker,self.applied,foreground,turning,self.meter)

    def test_default_responds_to_repeated_over_budget_and_keeps_the_reserve(self):
        self.assertEqual(DEFAULTS["first_pacing"],STEADY_PACING)
        self.pace=SmartPacing(1.,first_pacing=DEFAULTS["first_pacing"])
        moderate=sequence(1.,late_gap=.0059,late=(14,31))
        self.assertIsNone(SmartPacing(1.).decide(1.6,moderate,False))
        self.update(1.6,moderate)
        self.assertEqual(self.events[-1][1]["reason"],"first_budget")
        self.update(1.8)
        self.assertEqual(self.worker.stdin.getvalue(),"smooth=1\n")
        self.assertFalse(self.pace.until)
        self.update(2.2,sequence(1.6,lag=.034))
        self.assertFalse(self.applied["smooth"])
        self.assertEqual(self.events[-1][1]["reason"],"lag")

    def test_default_does_not_budget_for_lost_pairs_or_one_spike(self):
        for rows in (sequence(1.,missing=True),sequence(1.,late=(5,)),sequence(1.,late=()),
                     [r for r in sequence(1.) if not (r[1] and 33<=r.sequence<43)]):
            self.pace=SmartPacing(1.,first_pacing=STEADY_PACING)
            self.update(1.6,rows)
            self.assertFalse(self.applied["smooth"])
            self.assertFalse(self.events)

    def test_default_turn_settles_without_writes_even_when_input_is_slow(self):
        for hz,ratio in ((60,6),(90,3),(120,3)):
            self.setUp()
            self.pace=SmartPacing(1.,first_pacing=STEADY_PACING)
            def batch(t):
                return sequence(t,hz=hz,n=round(.6*hz),ratio=ratio)
            self.update(1.6,batch(1.))
            self.assertTrue(self.applied["smooth"])
            self.update(1.61,turning=True)
            self.update(2.)
            self.update(2.6,batch(2.))
            self.update(3.2,batch(2.6))
            self.assertFalse(self.applied["smooth"])
            self.update(3.8,batch(3.2))
            self.assertTrue(self.applied["smooth"])
            self.assertEqual(self.worker.stdin.getvalue(),"smooth=1\nsmooth=0\nsmooth=1\n")

    def test_does_not_request_on_isolated_hitch_or_missing_provenance(self):
        for kwargs in (dict(late=(12,)),dict(missing=True),dict(arrival=False),dict(lag=.026),
                       dict(late=range(1,42)),dict(late=())):
            self.setUp()
            self.update(1.6,sequence(1.,**kwargs))
            self.assertFalse(self.applied["smooth"],kwargs)
            self.assertFalse(self.events,kwargs)

    def test_release_without_pipe_delivery_and_do_not_count_each_request(self):
        self.update(1.6,self.rows)
        deadline=self.pace.until
        self.assertTrue(1.6 < deadline <= 1.69)
        self.assertAlmostEqual(self.pace.wait(1.6,.1),deadline-1.6)
        self.update(deadline)
        self.assertEqual(self.pace.wait(deadline,.1),.1)
        self.assertEqual(self.worker.stdin.getvalue(),"smooth=1\nsmooth=0\n")
        self.update(1.9,sequence(1.6,n=27))
        self.assertEqual(self.applied["smooth"],1)
        self.assertEqual(len(self.events),1)
        self.update(2.8)
        self.assertFalse(self.applied["smooth"])
        self.assertEqual(self.events[-1][1]["reason"],"no_samples")

    def test_recorded_lag_gates_refresh_then_releases(self):
        self.update(1.6,self.rows)
        self.update(1.70)
        self.update(1.91,sequence(1.6,n=27,lag=.019))
        self.assertFalse(self.applied["smooth"])
        self.update(2.2,sequence(1.9,n=27,lag=.019))
        self.assertEqual(self.events[-1][1]["reason"],"lag")
        self.update(2.8,sequence(2.2))
        self.assertFalse(self.applied["smooth"])

    def test_budget_reads_back_delay_and_does_not_pulse_through_stable_input(self):
        self.update(1.6,self.rows)
        self.update(1.7)
        for i in range(10):
            start = 1.6+i*.3
            self.update(start+.3,sequence(start,n=27,lag=.016,late=()))
            self.assertFalse(self.applied["smooth"])
        self.assertEqual(self.events[-1][1]["reason"],"steady")
        self.assertEqual(self.worker.stdin.getvalue().count("smooth=1"),1)

    def test_120_fps_integrated_timing_and_lag_limit(self):
        self.update(1.6,sequence(1.,hz=120,n=72,late=(8,13,19,20,31,42)))
        self.assertTrue(self.pace.trimming)
        self.assertLessEqual(self.pace.until-1.6,.09)
        self.update(1.7)
        self.update(1.9,sequence(1.6,hz=120,n=36,lag=.034))
        self.assertFalse(self.applied["smooth"])
        self.assertEqual(self.events[-1][1]["reason"],"lag")

    def test_dip_cannot_switch_to_unbounded_buffer(self):
        self.update(1.6,self.rows)
        self.update(1.7)
        for j,hz in enumerate((74,65,75,68,90)):
            start=1.6+j*.6
            self.update(start+.6,sequence(start,hz=hz,n=round(hz*.6)))
            self.assertTrue(self.pace.until or not self.applied["smooth"])
            self.update(start+.7)
            self.assertFalse(self.applied["smooth"])

    def test_retired_mouse_only_keeps_legacy_image_choice_without_multiplier_cap(self):
        from framekite.game.profiles import validate
        latest=dict(DEFAULTS,queue=SMART_BUFFER,guard=1,turn_only=1)
        migrated=validate(latest)
        self.assertEqual((migrated["guard"],migrated["turn_only"]),(0,0))
        self.assertEqual(effect_options(migrated),effect_options(latest))
        self.assertEqual(effect_options(latest)["multiplier"],6)
        self.assertEqual(effect_options(dict(migrated,guard=1))["guard"],1)
        for mode in (dict(adaptive=1),dict(multiplier=2),dict(turn_only=0)):
            self.assertEqual(effect_options(dict(latest,**mode))["guard"],1)

    def test_motion_delays_buffer_reentry_and_requires_new_evidence(self):
        self.update(1.6,self.rows)
        self.update(1.62,turning=True)
        self.assertFalse(self.applied["smooth"])
        self.assertEqual(self.events[-1][1]["reason"],"turn")
        self.update(2.)
        self.update(2.75,sequence(2.1))
        self.update(3.2,turning=True)
        self.update(3.3)
        self.assertAlmostEqual(self.pace.resume,3.3+TURN_SETTLE)
        self.update(4.75,sequence(4.1))
        self.assertFalse(self.applied["smooth"])
        self.update(4.93,sequence(4.7,n=18))
        self.assertTrue(self.applied["smooth"])
        self.assertNotIn("ratio",self.worker.stdin.getvalue())
        self.update(4.94,foreground=False)
        self.assertFalse(self.applied["smooth"])
        self.assertFalse(self.pace.until)

    def test_pre_turn_pipe_backlog_cannot_rearm(self):
        self.update(1.6,turning=True)
        self.update(2.)
        self.update(3.6,self.rows+sequence(3.,late=()))
        self.assertFalse(self.events)

    def test_legacy_and_low_rate_keep_the_previous_response(self):
        self.pace=SmartPacing(1.,first_pacing=ORIGINAL_PACING)
        self.update(1.6,self.rows)
        self.assertTrue(self.applied["smooth"])
        self.assertFalse(self.pace.until)
        self.setUp()
        self.update(1.6,sequence(1.,hz=60,ratio=6,n=36))
        self.assertTrue(self.applied["smooth"])
        self.assertFalse(self.pace.until)

    def test_hot_switch_even_when_both_controls_are_currently_zero(self):
        for old,new in ((1,0),(0,1),(0,2),(2,0),(1,2),(2,1)):
            for active in (1,0):
                changes=queue.SimpleQueue()
                self.applied["smooth"]=active
                changes.put(dict(DEFAULTS,queue=SMART_BUFFER,first_pacing=new))
                events=[]
                self.worker.stdin=io.StringIO()
                send_latest(self.worker,changes,self.applied,events.append,smart=True,
                            current=dict(DEFAULTS,queue=SMART_BUFFER,first_pacing=old))
                self.assertEqual(events[0]["settings"]["first_pacing"],new)
                self.assertEqual(self.worker.stdin.getvalue(),"smooth=0\n" if active else "")
                self.assertFalse(self.applied["smooth"])


if __name__=="__main__":
    unittest.main()
