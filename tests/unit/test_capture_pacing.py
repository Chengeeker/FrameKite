"""Synthetic clocks and 160x90 grids only. No windows or camera sessions."""
import ctypes
import io
import queue
from types import SimpleNamespace as NS
import unittest
from unittest.mock import patch

from framekite.game import capture_pacing as cp
from framekite.game import genshin_mfg as fg
from framekite.diagnostics.frame_trace import Present
from framekite.game.profiles import DEFAULTS, SMART_BUFFER, ORIGINAL_PACING, STEADY_PACING
from framekite.game.turn_guard import TurnGuard


def rows(start=1., rate=90, n=96, gaps=(), lag=.010, index=0, grid=False):
    data=[]
    for i in range(n):
        t=start+i/rate
        source=(round((t-lag)*180)/180 if grid else t-lag)
        if i%10 not in gaps:
            for off in (2/3,1/3):
                data.append(Present(t-off/rate,True,0.,i+index,t-.008,t-.011))
        data.append(Present(t,False,source,i+index,t-.008,t-lag))
    return data


class FakeSensor:
    motion=1
    report=(0.,0,0)
    def __init__(self,*args):
        self.closed=False
    def read(self,now):
        return self.motion
    def audit(self,enabled):
        self.full=enabled
        return self.report
    def close(self):
        self.closed=True


class CaptureTests(unittest.TestCase):
    def setUp(self):
        self.enterContext(patch.object(cp,"MotionSensor",FakeSensor))
        self.cfg=dict(DEFAULTS,queue=SMART_BUFFER,guard=1,multiplier=3)
        self.applied=fg.effect_options(self.cfg)
        self.turn=NS(active=False,prearm=0.,failed=False,sensor=NS(hwnd=123))
        self.controller=cp.CapturePacing(12,34,.5)
        self.worker=NS(stdin=io.StringIO())
        self.events=[]
        self.meter=NS(report=lambda k,**kw:self.events.append((k,kw)))

    def drive(self,now,batch=(),front=True):
        self.controller.update(now,batch,self.worker,self.meter,self.applied,self.turn,front)

    def activate(self):
        self.controller._count(1.06,(90,0))
        self.meter.capture_count=tuple([90,0])
        self.drive(2.1,rows(gaps=(1,4),grid=True))
        self.assertFalse(self.controller.relaxed)
        self.drive(2.30)
        self.assertTrue(self.controller.relaxed)
        self.assertEqual(self.applied["guard"],1)

    def test_prearm_immediately_before_turn_and_reacquire(self):
        self.activate()
        self.turn.prearm=2.60
        self.drive(2.32)
        self.assertFalse(self.controller.relaxed)
        self.assertIn("guard=1",self.worker.stdin.getvalue())
        self.turn.active=True
        self.drive(2.34)
        self.assertFalse(self.controller.hint)
        self.assertFalse(self.controller.sensor.closed)
        self.assertFalse(self.controller.relaxed or self.controller.reserve_hz)
        self.turn.active=False
        self.drive(2.7,rows(1.6,gaps=(1,4)))
        self.assertFalse(self.controller.relaxed)

    def test_cold_gap_does_not_restart_capture_or_change_guard_when_stale(self):
        self.activate()
        monitor=self.controller.sensor
        self.drive(2.81)
        self.assertFalse(self.controller.relaxed or monitor.closed)
        self.drive(3.43,rows(2.88,n=48,gaps=(2,3)))
        self.assertIs(self.controller.sensor,monitor)
        self.drive(5.2)
        self.assertTrue(monitor.closed)
        self.assertIsNone(self.controller.sensor)

    def test_incremental_mouse_protection(self):
        sensor=TurnGuard()
        for t in range(4):
            self.assertFalse(sensor.speed(t*.01,2))
        self.assertGreater(sensor.prearm,.28)
        self.assertTrue(sensor.speed(.05,70))

    def test_visual_motion_stale_and_unavailable_fail_closed(self):
        self.activate()
        self.controller.sensor.motion=2
        self.drive(2.31)
        self.assertFalse(self.controller.relaxed)
        self.controller.sensor.motion=1
        self.drive(2.4)
        self.assertFalse(self.controller.relaxed)
        self.drive(2.71,rows(2.07,n=56,index=96,gaps=(1,4)))
        self.assertTrue(self.controller.relaxed)
        self.controller.sensor.motion=0
        self.drive(2.74)
        self.assertFalse(self.controller.relaxed)
        self.controller.sensor.read=lambda now:(_ for _ in ()).throw(OSError("unavailable"))
        self.drive(2.75)
        self.assertIsNone(self.controller.sensor)
        self.assertTrue(self.controller.failed)
        self.assertIn("motion_unavailable",[e[0] for e in self.events])

    def test_restore_on_lost_focus_and_settings(self):
        self.activate()
        self.drive(2.32,front=False)
        self.assertFalse(self.controller.relaxed or self.controller.hint)
        self.assertTrue(self.worker.stdin.getvalue().endswith("guard=1\ngame_fps=0\n"))
        self.assertNotIn("gpu_class",self.worker.stdin.getvalue())

    def test_replacement_stale_and_unconfirmed_counts_do_not_lock(self):
        self.controller._count(1.06,(120,0))
        self.meter.capture_count=(120,7)
        self.drive(2.1,rows(rate=112,n=120))
        self.assertFalse(self.controller.hint)
        self.assertFalse(self.controller.arrivals)
        self.controller._count(3.1,(120,0))
        self.controller._count(4.1,tuple([120,0]))
        self.assertEqual(len(self.controller.arrivals),2)
        self.controller._count(5.9,tuple([120,0]))
        self.assertEqual(len(self.controller.arrivals),1)

    def test_no_signal_no_gap_or_serious_stall_never_relaxes(self):
        for kwargs in [dict(rate=60,gaps=(1,)),dict(gaps=()),dict(gaps=range(7)),
                      dict(lag=.030,gaps=(2,)),dict(gaps=(3,),n=20)]:
            batch=rows(**kwargs)
            self.drive(batch[-1][0]+.02,batch)
            self.assertIsNone(self.controller.sensor)
            self.assertFalse(self.controller.relaxed)
            self.controller=cp.CapturePacing(12,34,.5)
        self.turn.failed=True
        self.drive(2.10,rows(gaps=(1,)))
        self.assertIsNone(self.controller.sensor)

    def test_disabled_unless_steady_fixed_external(self):
        self.assertTrue(cp.enabled(self.cfg))
        for patch_ in [dict(queue=0),dict(first_pacing=ORIGINAL_PACING),dict(first_pacing=1),
                       dict(adaptive=1),dict(screen_limit=1),dict(multiplier=2),dict(fg_enabled=0)]:
            self.assertFalse(cp.enabled(dict(self.cfg,**patch_)))

    def test_stable_hint_does_not_set_fps_cap_and_expires(self):
        self.controller._count(1.06,(120,0))
        self.meter.capture_count=(119,0)
        self.drive(2.1,rows(rate=112,n=120,grid=True))
        self.assertEqual(self.controller.hint,120)
        self.assertNotIn("frame_limit",self.worker.stdin.getvalue())
        self.drive(2.8)
        self.assertEqual(self.controller.hint,0)

    def test_counter_uses_only_known_fields(self):
        log=io.StringIO("private text [capcount] callbacks 80, frames 92, replaced in the callback 5, in the loop 1, taken 21 private text\n")
        q=queue.SimpleQueue()
        fg.read_events(log,q)
        m=fg.Meter(1,self.events.append)
        m.source=m.signed_sdk=m.mapped=True
        line=q.get_nowait()
        self.assertNotIn("private",line)
        m.accept(line)
        self.assertEqual(self.events,[dict(type="capture_counts",callbacks=80,frames=92,
                                           callback=5,loop=1,taken=21)])

    def mismatch(self,t,idx,changed):
        if self.controller.sensor:
            self.controller.sensor.report=(t-.02,120,changed)
        if not idx:
            self.controller._count(t-1,(120,0))
        if not idx%2:
            self.meter.capture_count=tuple([120,0])
        self.drive(t,rows(t-.5,64,n=32,index=idx*32,gaps=range(9)))

    def test_two_distinct_windows_before_rate_recovery(self):
        for i in range(3):
            self.mismatch(2.12+i*.5,i,119)
            self.assertEqual(self.controller.relaxed,i==2)
            self.assertEqual(self.controller.hint,120 if i==2 else 0)
            self.drive(2.13+i*.5)
        self.assertEqual(len([k for k,_ in self.events if k=="capture_probe"]),2)
        self.mismatch(3.62,3,60)
        self.assertFalse(self.controller.relaxed or self.controller.hint)
        self.assertTrue(self.worker.stdin.getvalue().endswith("guard=1\ngame_fps=0\n"))

    def test_duplicate_stream_yields_and_never_receives_a_rate(self):
        for i in range(6):
            self.mismatch(2.12+i*.5,i,60)
            if not i:
                sensor=self.controller.sensor
        self.assertGreater(self.controller.retry,8)
        self.assertFalse(sensor.full)
        self.assertEqual(self.worker.stdin.getvalue(),"")

    def test_sparse_trace_cannot_restart_half_second_check_forever(self):
        self.mismatch(2.12,0,60)
        sensor=self.controller.sensor
        sensor.report=(2.60,119,60)
        self.drive(2.61)
        self.assertTrue(sensor.full)
        self.drive(2.68)
        self.assertFalse(sensor.full or self.controller.relaxed)
        for i in range(1,8):
            self.mismatch(2.12+i*.77,i,60)
        self.assertTrue(sensor.closed)
        self.assertIsNone(self.controller.sensor)
        self.assertEqual([k for k,_ in self.events].count("capture_probe"),1)

    def test_verification_alone_cannot_extend_high_rate_sampling(self):
        for i in range(5):
            self.mismatch(2.12+i*.5,i,120)
        self.assertTrue(self.controller.retry>4.12)
        self.assertFalse(self.controller.checking or self.controller.relaxed or self.controller.hint)

    def test_turn_cancels_content_check_immediately(self):
        self.mismatch(2.12,0,120)
        self.mismatch(2.62,1,120)
        self.turn.active=True
        self.drive(2.64)
        self.assertFalse(self.controller.checking or self.controller.sensor.full)
        self.assertFalse(self.controller.confirmed or self.controller.relaxed)

    def test_feedback_limits_short_requests_and_cancels_during_turns(self):
        from framekite.game.smart_pacing import SmartPacing
        ctrl=SmartPacing(1.,first_pacing=STEADY_PACING)
        ctrl.capture_hz=120
        ctrl.regulating=True
        def step(t,data,turn=False):
            ctrl.update(t,data,self.worker,self.applied,True,turn,self.meter)
        step(1.25,rows(rate=120,n=28,lag=.008))
        self.assertEqual(self.applied["smooth"],1)
        self.assertLessEqual(ctrl.until,1.375)
        step(1.39,())
        self.assertFalse(self.applied["smooth"])
        step(1.51,rows(1.25,120,28,lag=.018,index=28))
        self.assertFalse(self.applied["smooth"])
        step(1.78,rows(1.5,120,28,lag=.009,index=56))
        self.assertFalse(self.applied["smooth"])
        self.assertTrue(ctrl.regulating)
        step(2.03,rows(1.75,120,28,lag=.006,index=84))
        self.assertTrue(self.applied["smooth"])
        step(2.04,(),True)
        self.assertFalse(self.applied["smooth"] or ctrl.regulating or ctrl.until)

    def test_short_burst_needs_a_verified_rate_and_several_late_pairs(self):
        from framekite.game.smart_pacing import SmartPacing
        from tests.unit.test_first_pacing import sequence
        for rate,late,expected in [(0,(4,6,8),False),(90,(6,),False),(90,(4,6,8),True)]:
            ctrl=SmartPacing(1.,first_pacing=STEADY_PACING)
            ctrl.capture_hz=rate
            batch=sequence(1.,n=22,lag=.006,late=late,late_gap=.0059)
            self.assertEqual(bool(ctrl.decide(1.26,batch,False)),expected)
        # A delay penalty keeps the long cooldown even on a confirmed source.
        ctrl.baseline_lag=.006
        ctrl.blocked_until=2.
        self.assertEqual(ctrl.decide(1.85,sequence(1.25,n=54,lag=.034),True),"lag")
        self.assertGreaterEqual(ctrl.blocked_until,6.8)

    def test_readiness_covers_repeated_misses_and_ignores_a_lone_spike(self):
        from framekite.game.smart_pacing import SmartPacing
        ctrl=SmartPacing(1.,first_pacing=STEADY_PACING)
        ctrl.capture_hz=90
        ctrl.baseline_lag=.006
        def samples(high):
            return [NS(end=1.+i/90,span=1/90,ready_from_content=.016 if i<high else .010,
                       arrival=.0044 if i<high else .002,gap=.005 if i<high else .004,
                       delay=.007) for i in range(60)]
        self.assertFalse(ctrl._delivery(1.7,samples(1),1/90))
        small=ctrl.delivery_target
        self.assertTrue(ctrl._delivery(1.7,samples(6),1/90))
        self.assertGreater(ctrl.delivery_target,small)
        self.assertLessEqual(ctrl.delivery_target,.0095)
        ctrl.regulating=True
        ctrl.capture_hz=0
        ctrl.until=1.8
        self.applied["smooth"]=1
        ctrl.update(1.74,(),self.worker,self.applied,True,False,self.meter)
        self.assertFalse(ctrl.regulating or ctrl.until or self.applied["smooth"])
        self.assertFalse(ctrl.ready_history)
        self.assertEqual(self.events[-1][1]["reason"],"timing")


@unittest.skipUnless(cp.PROBE.is_file(),"optional local sensor not built")
class CameraMath(unittest.TestCase):
    def test_repeated_image_tiny_cursor_and_broad_change(self):
        f=cp._library().ContentChanged
        f.argtypes=(ctypes.c_char_p,ctypes.c_char_p)
        a=bytes([40])*(160*90)
        b=bytearray(a)
        b[7000:7050]=bytes([220])*50
        self.assertFalse(f(a,a))
        self.assertFalse(f(a,bytes(b)))
        self.assertFalse(f(a,bytes([41])*len(a)))
        self.assertTrue(f(a,bytes([45])*len(a)))

    def test_near_motion_cut_local_change_and_fast_pan(self):
        import random
        f=cp._library().QuietLuma
        f.argtypes=(ctypes.c_char_p,ctypes.c_char_p)
        rng=random.Random(90)
        luma=bytes(rng.randrange(20,200) for _ in range(160*90))
        self.assertEqual(f(luma,luma),1)
        self.assertEqual(f(luma,bytes(reversed(luma))),0)
        self.assertEqual(f(luma,luma[7:]+luma[:7]),0)
        local=bytearray(luma)
        for y in range(45,70):
            local[160*y+67:160*y+92]=bytes(25)
        self.assertEqual(f(luma,bytes(local)),1)
        def stripes(offset):
            xv=[sum((x*16+d-offset)%120<32 for d in range(1,16,2))for x in range(160)]
            yv=[sum((y*16+d-offset)%120<6 for d in range(1,16,2))for y in range(90)]
            return bytes(round((31+6.5*x)*(8-y)/8+26*y)for y in yv for x in xv)
        for off in (0,3,6,9,12):
            self.assertEqual(f(stripes(off),stripes(off+6)),1)
            self.assertEqual(f(stripes(off),stripes(off+48)),0)
