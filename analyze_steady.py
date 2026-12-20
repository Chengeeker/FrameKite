"""Offline audit of check_first_pacing --compare-steady runs. Never opens a window."""
import argparse
from collections import Counter, defaultdict
import json
from math import ceil, isfinite
from pathlib import Path
from statistics import fmean, median

BASE = Path(__file__).resolve().parent / ".local" / "steady-vs-original"
POLICIES = {"legacy": 0, "steady": 2}  # Intentionally independent of display labels.


def require(ok, msg):
    if not ok:
        raise ValueError(msg)


def read_run(folder):
    """Check the actual controller per measured batch, not just the filename."""
    paths = sorted(folder.glob("*.json"))
    require(len(paths) == 8, f"expected eight arms in {folder}")
    cases = [json.loads(p.read_text("utf-8")) for p in paths]
    modes = ("steady","legacy") if cases[0]["mode"] == "steady" else ("legacy","steady")
    a,b = modes
    order = [(90,a),(90,b),(90,b),(90,a),(120,b),(120,a),(120,a),(120,b)]
    common = None
    last = 0.
    for i,(case,(hz,mode)) in enumerate(zip(cases, order),1):
        name = paths[i-1].stem
        require(name == f"{i:02}-{hz}-{mode}" and (case["hz"],case["mode"]) == (hz,mode),
                f"{name}: unexpected crossover order")
        start, end = case["start"],case["end"]
        require(case["verified"] <= start and start > last and end-start >= 9,
                f"{name}: duration or overlapping arms")
        last = end
        cfg = case["settings"].copy()
        require(cfg.pop("first_pacing") == POLICIES[mode] and cfg["queue"] == 4 and
                cfg["multiplier"] == 3 and not cfg["adaptive"] and cfg["guard"] == 1 and
                cfg["turn_only"] in (0,1) and case["size"] == [2560,1440],
                f"{name}: unexpected settings")
        renderer=case.get("renderer","qt")
        require(renderer in ("qt","d3d11") and ("source_times" in case)==(renderer=="d3d11"),
                f"{name}: incomplete source clock")
        identity = (case["source_pid"],case["worker_pid"],case["verified"],cfg,end-start,renderer)
        common = common or identity
        require(identity == common and identity[0] != identity[1],f"{name}: changed worker or settings")
        probes = [p for p in case["observed"] if start <= p[0] < end]
        require({p[1] for p in probes} == {POLICIES[mode]} and
                max(y-x for x,y in zip([start]+[p[0] for p in probes],
                                        [p[0] for p in probes]+[end])) < 1.,
                f"{name}: missing or incorrect active policy")
        events = [e for e in case["events"] if start <= e["at"] < end]
        require(not any(e["type"] in ("rates_reset","turn") for e in events),
                f"{name}: transition during sampling")
        require(any(e["type"] == "stats" and e["multiplier"] == 3 and
                    e["real"] and e["generated"] for e in events),f"{name}: no 3x evidence")
    return cases


def percentile95(values):
    return sorted(values)[ceil(.95*len(values))-1]


def tail(items):
    # Keep capture order for ties, like the live interval report.
    return sorted(items,key=lambda v:v[0] if isinstance(v,tuple) else v,
                  reverse=True)[:ceil(len(items)/100)]


def classify(a,b):
    if not a[1]:
        return "first" if b[1] else "no_generation"
    return "later" if b[1] else "final_real"


def sync_offsets(case):
    # SyncQPCTime is a sync sample, not an input or scan-out timestamp.
    # Keep negative offsets in the diagnostic; filtering them biases latency.
    shown = {}
    for _,_,sid,when in case["dxgi"]:
        if sid > 0 and when > 0:
            shown.setdefault(sid,when)
    return [1000*(shown[pid]-t) for t,pid,_,_ in case["dxgi"]
            if pid in shown and case["start"] <= t < case["end"]]


def reserve_seconds(c):
    # The washout starts off. A request during warm-up can span the entire
    # measured arm. Integrate the command state, not the rate of frame batches.
    a,b=c["start"],c["end"]
    commands=c["writes"]
    return sum(max(0., min(y,b)-max(x,a))
               for (x,on),(y,_) in zip(commands, commands[1:]+[(b,0)]) if on)


def source_clock(cases):
    """Independent test source and WGC counters. Never use either as output FPS."""
    submit, costs, counts=[],[],[]
    for c in cases:
        a,b=c["start"],c["end"]
        # Ignore a partial first second of the WGC counters, not any Present.
        counts.extend(e for e in c["events"] if e["type"]=="capture_counts" and a+1<=e["at"]<b)
        if "source_times" not in c:
            continue
        pairs=[(t,u) for t,u in c["source_times"] if a<=t<b]
        require(len(pairs)>=2 and all(isfinite(t) and isfinite(u) and t<=u for t,u in pairs)
                and all(p[1]<q[0] for p,q in zip(pairs,pairs[1:])), "invalid source timestamps")
        costs.extend(1000*(u-t) for t,u in pairs)
        submit.extend(1000*(q[0]-p[0]) for p,q in zip(pairs,pairs[1:]))
    return dict(renderer=cases[0].get("renderer","qt"),
                source_fps=1000/fmean(submit) if submit else None,
                source_low=1000/fmean(tail(submit)) if submit else None,
                submit_p95=percentile95(costs) if costs else None,
                wgc_frames=fmean(e["frames"] for e in counts) if counts else None,
                wgc_replaced=sum(e["loop"]+e["callback"] for e in counts) if counts else None)


def combine(cases):
    """Pool raw intervals within arms only. No gap is fabricated at a boundary."""
    gaps, source, lags, sync = [], [], [], []
    reals = missing_seq = missing_count = probes = writes = 0
    control = Counter()
    for c in cases:
        start, end = c["start"], c["end"]
        rows = [r for r in c["frames"] if start <= r[0] < end]
        real = [r for r in rows if not r[1]]
        require(len(real) >= 80 and rows[0][0]-start < .1 and end-rows[-1][0] < .1,
                "insufficient coverage of measurement window")
        require(all(isfinite(r[0]) for r in rows) and
                all(y[0] > x[0] for x,y in zip(rows,rows[1:])), "invalid Present timestamps")
        require(all(isfinite(r[2]) and r[2] > 0 for r in real), "missing source timestamp")
        gaps.extend((1000*(y[0]-x[0]),classify(x,y)) for x,y in zip(rows,rows[1:]))
        source.extend(1000*(y[2]-x[2]) for x,y in zip(real,real[1:]))
        reals += len(real)
        lags.extend(1000*(r[0]-r[2]) for r in real if r[2] <= r[0])
        sync.extend(sync_offsets(c))
        for x,y in zip(real,real[1:]):
            if x[3] is None or y[3] is None or y[3] != x[3]+1:
                missing_seq += 1
        probes += sum(start <= r[0] < end for r in c["observed"])
        writes += sum(start <= t < end for t,_ in c["writes"])
        missing_count += sum(r[3] is None for r in rows)
        control.update(e["reason"] for e in c["events"] if e["type"]=="stabilizer")
    require(probes and lags and fmean(source)>0, "no timing probes")
    worst = tail(gaps)
    duty = sum(map(reserve_seconds,cases))/sum(c["end"]-c["start"] for c in cases)
    return dict(hz=cases[0]["hz"], policy=cases[0]["mode"], **source_clock(cases),
                pattern=fmean(c["paints_per_second"] for c in cases),
                capture=1000/fmean(source), capture_low=1000/fmean(tail(source)),
                fps=1000/fmean(g[0] for g in gaps), low=1000/fmean(g[0] for g in worst),
                lag=median(lags), p95=percentile95(lags), lag_missing=reals-len(lags),
                tail_ms=fmean(g[0] for g in worst), tail_n=len(worst), intervals=len(gaps),
                tail_kind=dict(Counter(g[1] for g in worst)),
                over_budget=sum(g[0] > 1000/180 for g in gaps)/len(gaps)*100,
                nonincreasing_source=sum(dt <= 0 for dt in source), real_n=reals,
                sequence_discontinuities=missing_seq, missing_sequences=missing_count,
                no_generation=sum(g[1]=="no_generation" for g in gaps),
                probes=probes, smooth_pct=100*duty, writes=writes, reasons=dict(control),
                source_ge15ms=sum(dt>=15 for dt in source), source_intervals=len(source),
                sync_n=len(sync), sync_before_postpresent=sum(t<0 for t in sync))


def low_windows(cases,seconds=5):
    """Disjoint windows inside each arm. A gap belongs to its ending Present.

    Keep gaps spanning a block boundary. Omit partial blocks from this
    diagnostic only, never from the reported full-arm and pooled values.
    """
    windows=[]
    for c in cases:
        start,end=c["start"],c["end"]
        bins=[[] for _ in range(int((end-start)//seconds))]
        times=[r[0] for r in c["frames"] if start<=r[0]<end]
        for x,y in zip(times,times[1:]):
            k=int((y-start)//seconds)
            if k<len(bins):
                bins[k].append(y-x)
        for gaps in bins:
            windows.append(1/fmean(tail(gaps)) if gaps else 0.)
    return windows


def near_target(cases,tolerance):
    """Sensitivity only. Use the WGC cadence of real frames in each one-second
    block. Merge adjacent selected blocks within an arm before recomputing Low.
    """
    runs=[]
    for c in cases:
        rows=[r for r in c["frames"] if not r[1]]
        a=c["start"]
        inside=None
        for i in range(round(c["end"]-a)):
            segment=[r[2] for r in rows if a+i <= r[0] < a+i+1]
            hz=(len(segment)-1)/(segment[-1]-segment[0]) if len(segment)>1 and segment[-1]>segment[0] else 0.
            if abs(hz-c["hz"]) <= tolerance:
                if inside is None:
                    inside=dict(c,start=a+i)
                    runs.append(inside)
                inside["end"]=a+i+1
            else:
                inside=None
    if not runs:
        return {"seconds":0}
    s=combine(runs)
    return dict(seconds=sum(c["end"]-c["start"] for c in runs),
                **{key:s[key] for key in ("capture","capture_low","fps","low","lag","p95","tail_n")})


def analyze(folder, sensitivity=False):
    cases = read_run(folder)
    groups = defaultdict(list)
    segments = []
    for case in cases:
        groups[(case["hz"],case["mode"])].append(case)
        result = combine([case])
        for key,baseline in (("fps","fps"),("low","low"),("capture","capture_fps"),("lag","lag_ms")):
            require(abs(result[key]-case["result"][baseline]) <= .000501,
                    f"recomputed {key} differs from live report")
        segments.append(result)
    pooled = []
    for hz in (90,120):
        for mode in ("legacy","steady"):
            arms = groups[(hz,mode)]
            result = combine(arms)
            result["low_5s"]=low_windows(arms)
            if sensitivity:
                result["near"] = {d:near_target(arms,d) for d in (1,2,4)}
            pooled.append(result)
    return dict(run=folder.name,turn_only=cases[0]["settings"]["turn_only"],
                duration=cases[0]["end"]-cases[0]["start"],segments=segments,pooled=pooled)


def main():
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument("runs",nargs="+",help="numeric subdirectory in .local/steady-vs-original")
    p.add_argument("--json",action="store_true")
    p.add_argument("--sensitivity",action="store_true",help="also show subsets within 1/2/4 captured FPS")
    args=p.parse_args()
    if any(not name.isdecimal() for name in args.runs):
        p.error("pass numeric run IDs only")
    runs = [analyze(BASE / name,args.sensitivity) for name in args.runs]
    if args.json:
        print(json.dumps(runs, indent=2))
        return
    for run in runs:
        print(f"{run['run']} turn_only={run['turn_only']} {run['duration']:g}s/arm")
        print("arm  target  policy    paint   capture     FPS    Low  lag50  lag95   tail   noFG  first   smooth")
        for i,r in enumerate(run["segments"]+run["pooled"],1):
            arm = str(i) if i<=8 else "all"
            print(f"{arm:>3}   {r['hz']:4}    {r['policy']}  {r['pattern']:6.2f}  "
                  f"{r['capture']:7.2f}  {r['fps']:6.2f} {r['low']:6.2f}  {r['lag']:5.2f}  "
                  f"{r['p95']:5.2f}  {r['tail_n']:5}  {r['tail_kind'].get('no_generation',0):5}  "
                  f"{r['tail_kind'].get('first',0):5}  {r['smooth_pct']:6.1f}%")
        if run["pooled"][0]["renderer"]=="d3d11":
            print("target / policy / source FPS / source Low / submit P95 ms / WGC frames per report / replacements")
            for r in run["pooled"]:
                print(r["hz"],r["policy"],*(round(r[k],3) if r[k] is not None else "-" for k in
                    ("source_fps","source_low","submit_p95","wgc_frames","wgc_replaced")))
        print("target / policy / all complete 5 s Low values / >=180")
        for r in run["pooled"]:
            w=r["low_5s"]
            print(r["hz"],r["policy"],*(round(v,2) for v in w),f"{sum(v>=180 for v in w)}/{len(w)}")
        if args.sensitivity:
            print("Secondary only: target / policy / tolerance / seconds / capture / Low / lag50 / lag95")
            for r in run["pooled"]:
                for d,s in r["near"].items():
                    cells = (f"{s[k]:.2f}" if k in s else "-" for k in ("capture","low","lag","p95"))
                    print(r["hz"],r["policy"],d,int(s["seconds"]),*cells)


if __name__=="__main__":
    main()
