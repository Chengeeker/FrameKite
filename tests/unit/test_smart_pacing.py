"""Deterministic tests for real/first-generated gap detection and live switching."""
import io
import queue
import unittest
from unittest.mock import Mock

from framekite.game.genshin_mfg import effect_options, send_latest
from framekite.diagnostics.live_metrics import LiveTools
from framekite.game.profiles import DEFAULTS, SHORT_BUFFER, SMART_BUFFER
from framekite.game.smart_pacing import SmartPacing


def sample(start=1., *, late=(), jitter=False, lag=.014, hz=60, multiplier=6,
           guard=False, missing=False):
    rows = []
    for i in range(round(.6*hz)):
        stamp = start+i/hz
        origin = stamp-lag-(.006 if jitter and i%5==0 else 0.)
        rows.append((stamp,False,0. if missing else origin))
        if guard and i%2:
            continue
        first = (.015 if multiplier==2 else .008) if i in late else 1/hz/multiplier
        for n in range(multiplier-1):
            delta = first+(1/hz-first)*n/(multiplier-1)
            rows.append((stamp+delta,True,0.))
    return rows


class SmartTests(unittest.TestCase):
    def test_stable_and_isolated(self):
        for late in ((), (12,)):
            pace = SmartPacing(1.)
            self.assertIsNone(pace.decide(1.6,sample(late=late),False))

    def test_enables_on_repeated_late_first_across_batches(self):
        for multiple in (2,4,6):
            pace = SmartPacing(1.)
            rows = sample(multiplier=multiple,late=(1,12,20,26))
            self.assertIsNone(pace.decide(1.25,rows[:15*multiple+1],False))
            self.assertEqual(pace.decide(1.6,rows[15*multiple+1:],False),"late_first")

    def test_ignore_real_only_skips_missing_time_low_rate_and_slow_pipeline(self):
        for args in (dict(guard=True),dict(missing=True),dict(multiplier=1),
                     dict(hz=30),dict(lag=.050)):
            pace = SmartPacing(1.)
            self.assertIsNone(pace.decide(1.6,sample(late=range(35),**args),False),args)

    def test_successful_output_correction_does_not_cancel_reserve(self):
        pace = SmartPacing(1.)
        self.assertEqual(pace.decide(1.6,sample(late=range(5)),False),"late_first")
        for n in range(1,10):
            t=1.+n*.6
            self.assertIsNone(pace.decide(t+.6,sample(t,jitter=True,lag=.024),True))

    def test_quiet_source_releases_after_hold(self):
        pace = SmartPacing(1.)
        for n in range(7):
            t=1.+n*.6
            reason=pace.decide(t+.6,sample(t),True)
            if reason:
                break
        self.assertEqual(reason,"steady")
        self.assertGreaterEqual(t,4.)
        self.assertIsNone(pace.decide(t+1.2,sample(t+.6,late=range(10)),False))

    def test_turn_background_timeout_and_source_drop(self):
        for reason,kwargs in (("turn",dict(turning=True)), ("background",dict(foreground=False))):
            pace=SmartPacing(1.)
            self.assertEqual(pace.decide(1.6,sample(),True,**kwargs),reason)
            self.assertIsNone(pace.decide(1.9,sample(1.3,late=range(36)),False))
        self.assertEqual(SmartPacing(1.).decide(1.9,(),True),"no_samples")
        self.assertEqual(SmartPacing(1.).decide(1.6,sample(hz=30),True),"source")

    def test_release_unhelpful_or_expensive_reserve_and_back_off(self):
        for reason,kwargs in (("lag",dict(lag=.032)),("overload",dict(late=range(20)))):
            pace=SmartPacing(1.)
            self.assertEqual(pace.decide(1.6,sample(late=range(7)),False),"late_first")
            for n in range(1,5):
                t=1.+n*.6
                actual=pace.decide(t+.6,sample(t,**kwargs),True)
                self.assertEqual(actual,reason if n==4 else None)
            self.assertIsNone(pace.decide(4.6,sample(4.,late=range(10)),False))

    def test_raw_samples_still_available_with_metrics_off(self):
        tools=LiveTools(native_counter=True)
        tools.failures=[]
        tools.reset_rates()
        tools.trace=Mock()
        rows=sample()
        tools.trace.drain.return_value=rows
        meter=Mock()
        self.assertIs(tools.tick(meter,1.6),rows)
        meter.report.assert_not_called()
        self.assertEqual(tools.tick(meter,1.61),())

    def test_single_costly_batch_and_mixed_multipliers(self):
        pace=SmartPacing(1.)
        rows=[]
        for i in range(36):
            n=2 if i%3==0 else 6
            rows.extend(sample(1.+i/60,multiplier=n)[:n])
        self.assertIsNone(pace.decide(1.6,rows,False))
        self.assertEqual(pace.decide(2.2,sample(1.6,late=range(10)),False),"late_first")
        for i in range(5):
            t=2.2+i*.6
            self.assertIsNone(pace.decide(t+.6,sample(t,jitter=True,lag=.032 if i==3 else .024),True))
        self.assertEqual(pace.decide(5.8,sample(5.2,lag=.040),True),"lag")

    def test_incomplete_pair_cannot_hold_buffer(self):
        pace=SmartPacing(1.)
        self.assertIsNone(pace.decide(1.1,sample()[:8],True))
        self.assertEqual(pace.decide(2.,[(1.99,True,0.)],True),"no_pairs")
        pace=SmartPacing(1.)
        for t in (1.25,1.5,1.75,2.):
            reason=pace.decide(t,[(t,False,t-.01)],True)
        self.assertEqual(reason,"no_pairs")

    def test_queue_transitions_and_live_writes(self):
        worker=Mock(stdin=io.StringIO())
        worker.poll.return_value=None
        changes=queue.SimpleQueue()
        events=[]
        applied=effect_options(DEFAULTS)
        smart=dict(DEFAULTS,queue=SMART_BUFFER)
        changes.put(smart)
        send_latest(worker,changes,applied,events.append)
        self.assertEqual(events[-1]["settings"],smart)
        self.assertEqual(worker.stdin.getvalue(),"")
        meter=Mock()
        pace=SmartPacing(1.)
        pace.update(1.6,sample(late=range(10)),worker,applied,True,False,meter)
        meter.report.assert_called_once_with("stabilizer",active=True,reason="late_first")
        self.assertEqual(worker.stdin.getvalue(),"smooth=1\n")
        changes.put(dict(smart,sharpness=2))
        send_latest(worker,changes,applied,events.append,smart=True)
        self.assertEqual(applied["smooth"],1)
        self.assertNotIn("smooth=0",worker.stdin.getvalue())
        changes.put(DEFAULTS)
        send_latest(worker,changes,applied,events.append,smart=True)
        self.assertEqual(applied["smooth"],0)
        self.assertIn("smooth=0\n",worker.stdin.getvalue())
        for code in (SHORT_BUFFER,SMART_BUFFER):
            opts=effect_options(dict(DEFAULTS,queue=code,fixed_beat=0))
            self.assertEqual((opts["queue"],opts["fixed_beat"],opts["smooth"]),(0,1,int(code==SHORT_BUFFER)))


if __name__=="__main__":
    unittest.main()
