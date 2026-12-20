"""Opt-in foreground A/B for the local 2K pattern. No game, audio, input or screen recording."""
import argparse
import json
import math
import os
import queue
from statistics import fmean, median
import time
from types import SimpleNamespace
from unittest.mock import patch

from framekite import LOCAL
from tests.checks.check_fullscreen import Target, QApplication, win
from tests.checks.check_resize import Session, LiveTools
from framekite.game import genshin_mfg as fg
from framekite.diagnostics import frame_trace
from framekite.game.profiles import (DEFAULTS, EXTERNAL, SMART_BUFFER, SHORT_BUFFER, ORIGINAL_PACING,
                      STEADY_PACING)
from framekite.game import turn_guard
from framekite.game.smart_pacing import SmartPacing

ROOT = LOCAL / "first-pacing"
CLOCK = time.monotonic
MODES = {"low":(0,0), "legacy":(SMART_BUFFER,ORIGINAL_PACING), "new":(SMART_BUFFER,1),
         "steady":(SMART_BUFFER,STEADY_PACING), "motion":(SMART_BUFFER,STEADY_PACING),
         "short":(SHORT_BUFFER,0), "turn":(SMART_BUFFER,1)}
TITLES = {"low":"低延迟", "legacy":"原版智能稳帧", "new":"响应优先",
          "steady":"稳帧优先", "short":"短缓冲", "turn":"运动后的缓冲恢复",
          "motion":"大幅运动保护检查"}
ORDER = [(90,"new"), (90,"legacy"), (90,"legacy"), (90,"new"),
         (120,"legacy"), (120,"new"), (120,"new"), (120,"legacy")]
STEADY_ROOT = ROOT.parent / "steady-vs-original"


def steady_order(reverse=False):
    a,b = ("legacy","steady") if reverse else ("steady","legacy")
    return [(90,a),(90,b),(90,b),(90,a),(120,b),(120,a),(120,a),(120,b)]


def metrics(data):
    """Same 1% Low as the HUD, one interval pool per continuous run."""
    start, stop = data["start"], data["end"]
    rows = [r for r in data["frames"] if start <= r[0] < stop]
    real = [r for r in rows if not r[1]]
    spans = sorted(((b[0]-a[0], a, b) for a,b in zip(rows,rows[1:])),
                   key=lambda x:-x[0])
    if len(spans)<100 or spans[-1][0]<=0 or len(real)<80 or real[0][2]<=0:
        raise RuntimeError("insufficient or non-monotonic Present samples")
    tail = spans[:math.ceil(len(spans)/100)]
    first = [(a,b) for _,a,b in tail if not a[1] and b[1]]
    timed = [(a,b) for a,b in first if a[3] is not None and b[3]==a[3]+1 and b[4]]
    lag = [r[0]-r[2] for r in real if 0<r[2]<=r[0]]
    delay = [r[0]-r[5] for r in real if r[5]]
    source = [(b[2]-a[2]) for a,b in zip(real,real[1:])]
    # Desktop -> screen is a separate DXGI observation, aggregated by the
    # presenter in ~2 s blocks. Keep only blocks inside the sampling window.
    latency = [v for v in data["events"] if v["type"]=="latency"
               and start+2.05<=v["at"]<=stop and v["frames"]>0]
    n = sum(e["frames"] for e in latency)
    m = dict(seconds=rows[-1][0]-rows[0][0], capture_fps=1/fmean(source),
             capture_low=1/fmean(sorted(source,reverse=True)[:math.ceil(len(source)*.01)]),
             fps=(len(rows)-1)/(rows[-1][0]-rows[0][0]),
             low=1/fmean(x[0] for x in tail), multiplier=len(rows)/len(real),
             tail=len(tail), first=len(first), timed=len(timed), lag_ms=1000*median(lag),
             content_ms=1000*median(delay) if delay else None, display_n=n,
             display_ms=sum(e["avg_ms"]*e["frames"] for e in latency)/n if n else None,
             writes=sum(1 for t,v in data["writes"] if start<=t<stop and v))
    if timed:
        m.update(enqueue_ms=1000*fmean(b[4]-a[0] for a,b in timed),
                 after_ms=1000*fmean(b[0]-b[4] for a,b in timed))
    return {k:round(v,3) if isinstance(v,float) else v for k,v in m.items()}


class Alternating:
    """One source and one verified worker. Reset to low latency between arms."""
    def __init__(self,order=ORDER,length=9,initial=1.8):
        self.order=tuple(order)
        self.length=length
        self.initial=initial
        self.windows=[]
        self.phase="waiting"
        self.wanted=None

    def step(self,w,job,now,event):
        kind=event.get("type")
        if kind=="verified":
            self.phase="settle"
            self.next=now+self.initial
        if kind=="sent":
            if event["settings"]!=self.wanted:
                raise RuntimeError("热切换配置不一致")
            if self.phase=="washout":
                self.phase="settle"
                self.next=now+1.8
            elif self.phase=="applying":
                self.phase="warm"
                self.next=now+2.65
        if self.phase in ("waiting","applying","washout"):
            return False
        if self.phase=="drain":
            return now>=self.next
        if now<self.next:
            return False
        if self.phase=="settle":
            hz,mode=self.order[len(self.windows)]
            self.wanted=dict(job.settings,queue=SMART_BUFFER,first_pacing=MODES[mode][1])
            job.changes.put(self.wanted)
            self.phase="applying"
            w.setWindowTitle(f"{len(self.windows)+1} / {len(self.order)}    ·    {hz} FPS    ·    3×    ·    "
                             f"{TITLES[mode]}    ·    Ctrl + Alt + F10 停止")
        elif self.phase=="warm":
            self.start, self.paints = now,w.paints
            self.phase="measuring"
            self.next=now+self.length
        elif self.phase=="measuring":
            hz,mode=self.order[len(self.windows)]
            self.windows.append(dict(start=self.start,end=self.next,settings=self.wanted,
                      hz=hz,mode=mode,paints_per_second=(w.paints-self.paints)/(now-self.start)))
            print("完成采样",len(self.windows),hz,mode,flush=True)
            if len(self.windows)==len(self.order):
                self.phase="drain"
                self.next=now+.55
            else:
                self.phase="washout"
                self.wanted=dict(job.settings,queue=0)
                job.changes.put(self.wanted)
                w.period=1/self.order[len(self.windows)][0]
                w.next_frame=now+w.period
        return False


def measure(w,hwnd,hz,mode,multiple,length,deadline,folder,index,total,turn_only,alternate=False,
            *,comparison=None):
    pid=os.getpid()
    w.period=1/hz
    w.next_frame=CLOCK()
    w.setWindowTitle(f"{index} / {total}    ·    {hz} FPS    ·    {multiple}×    ·    {TITLES[mode]}"
                     "    ·    无声测试    ·    Ctrl + Alt + F10 停止")
    w.pump()
    observe=SmartPacing.update
    queue_id,policy=MODES[mode]
    settings=dict(DEFAULTS,multiplier=multiple,queue=queue_id,first_pacing=policy,
                  fg_backend=EXTERNAL,guard=1,turn_only=int(turn_only),counter=0,hud_ai=1,still=0,
                  screen_limit=0,flow=100,adaptive=0,fixed_beat=1)
    if comparison:
        settings.update(target_fps=180)  # Unused in fixed mode, same as the saved profile.
    d=dict(hz=hz,mode=mode,settings=settings,writes=[],frames=[],events=[],observed=[],dxgi=[])
    if getattr(w,"repeat_grid",False):
        d["paints_per_change"]=2
    # A short pre-roll pan makes the real guard see motion before the first
    # measured turn. The two one-second turns use mouse + image, then image
    # only. Never force guard state, inject input or pan during scored arms.
    def pan(stamp):
        t=stamp-d.get("start",math.inf)
        extra=max(0.,min(t+2.4,.42))+sum(max(0.,min(t-a,1.)) for a in (3.,9.))
        return int(stamp*240+extra*2000)%120
    w.pan=pan if mode=="motion" else None
    if mode=="motion":
        d["pans"]=[[-2.4,-1.98,"warmup"],[3.,4.,"mouse"],[9.,10.,"image"]]
    if hasattr(w,"set_pan"):
        w.set_pan(0.)
        d["renderer"]="d3d11"
    parse=frame_trace._parse

    def tap(line):
        row=parse(line)
        if row is not None:
            fields=line.split(b",")
            try:
                d["dxgi"].append((row[0],int(fields[7]),int(fields[8]),float(fields[9])))
            except (ValueError,IndexError):
                pass  # Optional DXGI telemetry must not drop any Present samples.
        return row

    class Signal:
        hwnd=None
        def open(self):
            self.hwnd=True
        def read(self):
            elapsed=CLOCK()-d.get("start",math.inf)
            if mode=="motion":
                return 48 if 3.<=elapsed<4. else 0
            return 55 if mode=="turn" and (.8<=elapsed<2.3 or 3.55<=elapsed<4.6) else 0
        def close(self):
            self.hwnd=None

    def sample(self,now,rows,worker,applied,*args):
        before=applied["smooth"]
        observe(self,now,rows,worker,applied,*args)
        if comparison and rows:
            d["observed"].append((now,self.first_pacing,applied["smooth"],len(rows)))
        if before!=applied["smooth"]:
            d["writes"].append((CLOCK(),applied["smooth"]))

    job=Session(settings,(hwnd,pid))
    job.tools=LiveTools()
    series=Alternating(comparison or ORDER,length,6.8 if comparison else 1.8) if alternate or comparison else None
    launched=CLOCK()
    interrupted=None
    with (patch.object(turn_guard,"MouseSpeed",Signal),patch.object(SmartPacing,"update",sample),
          patch.object(frame_trace,"_parse",tap if comparison else parse)):
        job.thread.start()
        try:
            while True:
                w.pump()
                now=CLOCK()
                if (not w.isVisible() or w.isMinimized() or win.owner(hwnd)!=pid
                        or win.user.GetForegroundWindow()!=hwnd):
                    raise RuntimeError("测试窗口失焦，已停止")
                if now>=deadline or (not d.get("start") and now-launched>15):
                    raise TimeoutError("测试超时")
                try:
                    event=job.events.get_nowait()
                except queue.Empty:
                    time.sleep(.00055)
                    event={}
                kind=event.get("type")
                if kind in ("done","resizing"):
                    raise RuntimeError(event.get("error") or "测试已停止")
                if kind=="verified":
                    if ((event["hwnd"],event["source_pid"])!=(hwnd,pid)
                            or event["worker_pid"]<=0 or d.get("verified")):
                        raise RuntimeError("捕获目标不符")
                    d.update(verified=now,start=now+3.8,end=now+3.8+length,
                             source_pid=pid,worker_pid=event["worker_pid"])
                    if mode=="motion" and hasattr(w,"set_pan"):
                        w.set_pan(d["start"])
                    paints=w.paints
                if kind=="source":
                    d["size"]=[event["width"],event["height"]]
                    if d["size"]!=[2560,1440]:
                        raise RuntimeError(d["size"])
                if kind=="rates":
                    d["frames"].extend((*r,getattr(r,"sequence",None),getattr(r,"ready",None),
                                        getattr(r,"content",None)) for r in event.get("frames",()))
                if kind in ("stats","latency","pacing","stabilizer","turn","rates_reset","guard",
                            "capture_counts","capture_control","motion_unavailable","capture_probe"):
                    d["events"].append(dict(event,at=now))
                    if kind=="capture_probe":
                        print("CONTENT",round(now-d.get("start",now),3),event,flush=True)
                    if mode=="motion" and kind in ("turn","capture_control","motion_unavailable"):
                        print("CHECK",round(now-d.get("start",now),3),event,flush=True)
                if series:
                    if series.step(w,job,now,event):
                        break
                elif d.get("end") and now>=d["end"]+.55:
                    d["paints_per_second"]=(w.paints-paints)/(now-d["verified"])
                    break
        except (RuntimeError,TimeoutError) as exc:
            if not comparison or not series.windows:
                raise
            # Keep completed arms for diagnostics only. Never mix separate
            # workers or a partial crossover into the reported eight arms.
            interrupted=exc
        finally:
            job.cancel.set()
            shutdown=CLOCK()+7
            while job.thread.is_alive() and CLOCK()<shutdown:
                job.thread.join(.006)
                if getattr(w,"result",None) is None:
                    w.pump()
                else:
                    QApplication.processEvents()
            if job.thread.is_alive():
                raise RuntimeError("测试会话未退出")
    if hasattr(w,"timestamps"):
        d["source_times"]=[r for r in w.timestamps() if r[0]>=launched]
    if comparison:
        w.hide()
        QApplication.processEvents()
    fg.ensure_engine_available()
    if interrupted is not None:
        folder=folder/"incomplete"
        folder.mkdir()
    negative=d.get("paints_per_change")==2 and not series
    if (not d.get("size") or not any(e["type"]=="stats" and e["real"] and (e["generated"] or negative)
        and e["multiplier"]==multiple for e in d["events"])):
        raise RuntimeError("缺少窗口或生成帧证据")
    if series:
        for i,window in enumerate(series.windows,1):
            a,b=window["start"]-2.65,window["end"]
            case=dict(window,verified=d["verified"],size=d["size"],alternate=True,
                      frames=[r for r in d["frames"] if a<=r[0]<b],
                      writes=[e for e in d["writes"] if a<=e[0]<b],
                      events=[e for e in d["events"] if a<=e["at"]<b])
            if "source_times" in d:
                case.update(renderer=d["renderer"],source_times=[r for r in d["source_times"] if a<=r[0]<b])
            if any(e["type"]=="rates_reset" and window["start"]<=e["at"] for e in case["events"]):
                raise RuntimeError("测量期间重建了统计窗口")
            if comparison:
                case.update(source_pid=pid,worker_pid=d["worker_pid"],
                            observed=[e for e in d["observed"] if a<=e[0]<b],
                            dxgi=[r for r in d["dxgi"] if a<=r[0]<b+.20])
                observed={e[1] for e in case["observed"] if e[0]>=window["start"]}
                if observed!={MODES[window["mode"]][1]}:
                    raise RuntimeError(f"测量窗口实际首帧档位异常 {observed}")
            save_case(case,folder,i)
        if interrupted is not None:
            raise interrupted
    else:
        save_case(d,folder,index)


def save_case(d,folder,index):
    hz,mode=d["hz"],d["mode"]
    try:
        d["result"]=metrics(d)
    except (RuntimeError,ValueError,ZeroDivisionError) as exc:
        d["result"] = {"invalid":str(exc)}
    with (folder/f"{index:02}-{hz}-{mode}.json").open("x",encoding="utf8") as f:
        json.dump(d,f,separators=(",",":"))
    print("RESULT",hz,mode,d["result"],flush=True)
    if mode=="turn":
        print("TURN",[(round(e["at"]-d["start"],2),e["type"],e["active"]) for e in d["events"]
                      if e["type"] in ("turn","stabilizer")],flush=True)


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--foreground", action="store_true",required=True)
    plan=parser.add_mutually_exclusive_group(required=True)
    plan.add_argument("--alternate",action="store_true",help="旧试验，仅对比响应优先和原版")
    plan.add_argument("--compare-steady",action="store_true",help="稳帧优先和原版，90/120 各交替四段")
    parser.add_argument("--reverse",action="store_true",help="将稳帧优先与原版对调顺序")
    parser.add_argument("--motion-check",action="store_true",help="对照前单独验证鼠标与纯画面转镜")
    parser.add_argument("--dxgi-source",action="store_true",help="由 D3D11 呈现同款图案，另存真实源提交时间")
    parser.add_argument("--repeat-check",action="store_true",help="在对照前独立检查同一画面重复绘制两次")
    plan.add_argument("--cases",nargs="+",choices=[
        f"{hz}-{mode}" for hz in (90,120) for mode in MODES])
    parser.add_argument("--seconds",type=int,choices=range(9,21),default=11)
    parser.add_argument("--multiplier",type=int,choices=(2,3,4,6),default=3)
    parser.add_argument("--turn-only",action="store_true",
                        help="复测旧版仅鼠标配置。当前版本等效于关闭画面保护，不会降倍。")
    args=parser.parse_args()
    if args.repeat_check and (not args.compare_steady or args.turn_only):
        parser.error("--repeat-check 仅用于保留画面保护的图案对照。")
    if args.motion_check and (not args.compare_steady or args.turn_only):
        parser.error("--motion-check 仅用于开启画面保护的 --compare-steady。")
    if (args.reverse and not args.compare_steady) or (args.compare_steady and args.multiplier!=3):
        parser.error("--reverse 只用于 --compare-steady，交替对照固定 3×。")
    if len(args.cases or [])>6 or os.environ.get("SM_DIAG") or os.environ.get("LF_FG_DUMP"):
        parser.error("最多六组，须关闭调试计时和转储。")
    fg.ensure_engine_available()
    print("PREFLIGHT",fg.preflight(),flush=True)
    app=QApplication([])
    kind=Target
    if args.dxgi_source:
        from tests.checks.dxgi_pattern import FlipTarget
        kind=FlipTarget
    w=kind(SimpleNamespace(size=(2560,1440),fps=90,bordered=False,markers=False))
    # A display-idle timeout can throttle WGC while the Qt pattern is
    # still painting. Keep the display active only on this test thread.
    state = win.kernel.SetThreadExecutionState
    state.argtypes = (win.w.DWORD,)
    state.restype = win.w.DWORD
    previous = state(0x80000002)  # ES_CONTINUOUS | ES_DISPLAY_REQUIRED
    if not previous:
        raise win.c.WinError()
    try:
        w.setWindowTitle("DLSS-G   ·   等待前台   ·   点击图案开始无声测试")
        w.showFullScreen()
        w.pump()
        w.raise_()
        w.activateWindow()
        hwnd=int(w.winId())
        w.windowHandle().requestActivate()
        if win.user.GetForegroundWindow()!=hwnd:
            # Ask Windows once. If another app still owns focus, wait for
            # a click on this pattern before starting a capture session.
            win.user.SetForegroundWindow.argtypes = (win.w.HWND,)
            win.user.SetForegroundWindow(hwnd)
        waiting=CLOCK()+(60 if args.compare_steady or any("motion" in x for x in args.cases or []) else 12)
        if win.user.GetForegroundWindow()!=hwnd:
            print("等待图案获得前台，尚未开始采样。",flush=True)
            QApplication.alert(w,10000)
        while w.isVisible() and CLOCK()<waiting and win.user.GetForegroundWindow()!=hwnd:
            w.pump()
            time.sleep(.003)
        if win.user.GetForegroundWindow()!=hwnd or win.owner(hwnd)!=os.getpid():
            raise RuntimeError("未获得前台焦点，已停止")
        size=win.window_geometry(hwnd,os.getpid())
        if not size or size[:2]!=(2560,1440):
            raise RuntimeError(f"图案分辨率不符，已停止 {size}")
        if args.dxgi_source:
            w.begin(hwnd)
        folder=(STEADY_ROOT if args.compare_steady else
                STEADY_ROOT/"motion" if any("motion" in x for x in args.cases or []) else ROOT)/str(time.time_ns())
        folder.mkdir(parents=True)
        print("BENCH",folder,flush=True)
        if args.compare_steady:
            if args.repeat_check:
                path=STEADY_ROOT/"repeated"/folder.name
                path.mkdir(parents=True)
                w.repeat_grid=True
                try:
                    measure(w,hwnd,120,"steady",3,9,CLOCK()+30,path,1,1,False)
                finally:
                    w.repeat_grid=False
            if args.motion_check:
                path=STEADY_ROOT/"motion"/folder.name
                path.mkdir(parents=True)
                measure(w,hwnd,120,"motion",3,14,CLOCK()+30,path,1,1,False)
            order=steady_order(args.reverse)
            print("STEADY vs ORIGINAL",order,"turn_only",args.turn_only,flush=True)
            measure(w,hwnd,90,"low",3,args.seconds,CLOCK()+len(order)*(args.seconds+4.6)+16,
                    folder,1,len(order),args.turn_only,comparison=order)
        if args.alternate:
            measure(w,hwnd,90,"low",3,9,CLOCK()+118,folder,1,len(ORDER),True,alternate=True)
        deadline=CLOCK()+len(args.cases or [])*(args.seconds+9)+5
        for i,case in enumerate(args.cases or [],1):
            hz,mode=case.split("-")
            measure(w,hwnd,int(hz),mode,args.multiplier,args.seconds,deadline,folder,i,
                    len(args.cases),args.turn_only)
    finally:
        state(previous | 0x80000000)
        if args.dxgi_source:
            w.stop_grid()
        w.close()
        app.processEvents()
    fg.ensure_engine_available()
    print("已关闭无声图案和测试引擎。",flush=True)


if __name__=="__main__":
    main()
