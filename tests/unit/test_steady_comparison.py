"""No UI, capture, or external processes. Protect the actual benchmark contrast."""
from copy import deepcopy
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from tests.checks.analyze_steady import combine, read_run, near_target, sync_offsets, reserve_seconds, source_clock, low_windows
from tests.checks.check_first_pacing import steady_order, MODES, metrics


def make_case(index, hz, mode):
    start = 100.0 + index*20
    rows = []
    # A stationary 100 Hz clock keeps this fixture independent of the GPU.
    for i in range(1000):
        t = start + .01*i
        rows.append((t,False,t-.012,i+1,t-.013,t-.012))
        rows.append((t+.004,True,0.,i+2,t-.002,t-.008))
        rows.append((t+.007,True,0.,i+2,t-.002,t-.005))
    policy = {"legacy":0,"steady":2}[mode]
    c = dict(start=start,end=start+10,verified=80.,source_pid=10,worker_pid=11,
             settings=dict(multiplier=3,adaptive=0,queue=4,first_pacing=policy,guard=1,turn_only=0),
             size=[2560,1440],hz=hz,mode=mode,frames=rows,paints_per_second=100.,writes=[],
             events=[dict(type="stats",at=start+1,real=1,generated=2,multiplier=3)],
             observed=[(start+i*.25,policy,1,75) for i in range(40)],dxgi=[])
    c["result"]=metrics(c)
    return c


class SteadyComparison(unittest.TestCase):
    def test_5s_windows_keep_boundary_hitch_and_never_link_arms(self):
        c=make_case(1,90,"steady")
        baseline=low_windows([c])
        c["frames"]=[r for r in c["frames"] if not c["start"]+4.97<r[0]<c["start"]+5.03]
        lows=low_windows([c,make_case(4,90,"steady")])
        self.assertAlmostEqual(lows[0],baseline[0])
        self.assertLess(lows[1],baseline[1]-80)
        self.assertAlmostEqual(lows[2],baseline[0])
    def test_policy_and_order(self):
        expected=[(90,2),(90,0),(90,0),(90,2),(120,0),(120,2),(120,2),(120,0)]
        for reverse in (True,False):
            self.assertEqual([(hz,MODES[mode][1]) for hz,mode in steady_order(reverse)],
                             [(hz,2-id_ if reverse else id_) for hz,id_ in expected])

    def test_source_present_is_checked_separately_from_capture_and_output(self):
        cases=[make_case(i,90,"steady") for i in (1,4)]
        for case in cases:
            case["renderer"]="d3d11"
            t=case["start"]
            case["source_times"]=[(t+i/90,t+i/90+.0002) for i in range(900)]
            case["events"].append(dict(type="capture_counts",at=t+2,frames=89,callback=2,loop=1))
        result=combine(cases)
        for k,v in dict(source_fps=90,source_low=90,submit_p95=.2,wgc_frames=89,
                        wgc_replaced=6,capture=100,fps=300).items():
            self.assertAlmostEqual(result[k],v,1)
        cases[0]["source_times"].reverse()
        with self.assertRaisesRegex(ValueError,"source timestamps"):
            source_clock(cases)

    def test_spike_is_kept_without_latency_and_no_cross_arm_intervals(self):
        a=make_case(1,90,"steady")
        b=make_case(2,90,"steady")
        # The late real frame has a source timestamp 1 ms in the future.
        t,_,_,seq,ready,content=b["frames"][-3]
        b["frames"][-3]=(t+.0035,False,t+.0045,seq,ready,content)
        r=combine([a,b])
        self.assertEqual((r["intervals"],r["tail_n"],r["lag_missing"]),(5998,60,1))
        self.assertAlmostEqual(r["low"],1000*60/(59*4+6.5))
        self.assertAlmostEqual(r["lag"],12.)
        self.assertEqual(r["tail_kind"]["final_real"],1)

    def test_restricted_seconds_never_replace_the_full_run(self):
        c=make_case(1,100,"legacy")
        start=c["start"]
        c["frames"]=[r for r in c["frames"] if not start+3 <= r[0] < start+4]
        original=combine([c])
        self.assertLess(original["low"],30)
        selected=near_target([c],2)
        self.assertEqual(selected["seconds"],9)
        self.assertAlmostEqual(selected["low"],250)
        self.assertEqual(combine([c]),original)
        self.assertEqual(near_target([dict(c,hz=120)],2),{"seconds":0})

    def test_sync_samples_are_not_physical_latency(self):
        c=dict(start=90,end=91,dxgi=[[90.1,5,0,0],[90.2,6,5,90.098],
                                   [90.3,7,5,90.099],[90.4,8,6,90.203]])
        self.assertEqual([round(t) for t in sync_offsets(c)],[-2,3])

    def test_reserve_warmup_and_window_edges(self):
        c=dict(start=10.,end=20.,writes=[[8.,1],[12.,0],[17.,1]])
        self.assertEqual(reserve_seconds(c),5.)
        self.assertEqual(reserve_seconds(dict(c,start=11.,end=16.)),1.)
        self.assertEqual(reserve_seconds(dict(c,writes=[[8.,1]])),10.)
        self.assertEqual(reserve_seconds(dict(c,writes=[])),0.)

    def test_crossover_verifies_observed_policy(self):
        with TemporaryDirectory() as folder:
            root=Path(folder)
            for i,(hz,mode) in enumerate(steady_order(),1):
                arm=make_case(i,hz,mode)
                path=root / f"{i:02}-{hz}-{mode}.json"
                path.write_text(json.dumps(arm),encoding="utf8")
            self.assertEqual(len(read_run(root)),8)
            wrong=deepcopy(arm)
            wrong["observed"][0]=(wrong["start"],1,0,20)
            path.write_text(json.dumps(wrong),encoding="utf8")
            with self.assertRaisesRegex(ValueError,"active policy"):
                read_run(root)
            path.write_text(json.dumps(dict(arm,worker_pid=12)),encoding="utf8")
            with self.assertRaisesRegex(ValueError,"changed worker"):
                read_run(root)
