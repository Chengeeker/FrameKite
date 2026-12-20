"""Opt-in PhyriadFG 0.6 screening. HWND scoped WGC on our own silent DXGI grid only."""
from datetime import datetime
from types import SimpleNamespace
import csv
import hashlib
import json
import math
import os
from pathlib import Path
import statistics
import subprocess
import time

from dxgi_pattern import QApplication, FlipTarget, win
from genshin_mfg import ensure_engine_available

DIR = Path(__file__).resolve().parent/".local"/"phyriad-eval-060"
EXE = DIR/"phyriad_fg.exe"
DIGEST = "52c0389fb48d0a789825aab7c682eaf7b49da301d6b8925cf04dee8a3deae6b2"


def verify():
    if EXE.resolve()!=EXE or hashlib.sha256(EXE.read_bytes()).hexdigest()!=DIGEST:
        raise RuntimeError("请先核验官方 v0.6.0-experimental 发行包。")
    if list(DIR.glob("*.dll")):
        raise RuntimeError("测试目录包含额外 DLL。")
    ensure_engine_available()


def parse(path):
    with path.open(encoding="utf-8-sig") as file:
        rows=list(csv.DictReader(line for line in file if line.strip() and not line.startswith("#")))
    if len(rows)<240:
        raise RuntimeError(f"仅有 {len(rows)} 条记录，无法判断。")
    data=rows[len(rows)//4:]
    def vals(key):
        return [float(r[key]) for r in data if r.get(key) and math.isfinite(float(r[key]))]
    def median(key):
        return round(statistics.median(vals(key)),3) if vals(key) else None
    ms=vals("MsBetweenPresents")
    if not ms or min(ms)<0 or len(ms)!=len(data):
        raise RuntimeError("帧间隔无效。")
    repeats=sum(r["FrameType"]=="Repeated" for r in data)
    t=sorted(ms,reverse=True)[:math.ceil(.01*len(ms))]
    return dict(total=len(data),submit=round(1000/statistics.mean(ms),2),
                worst1=round(1000/statistics.mean(t),2),repeats=repeats,
                source=median("source_fps"),unique=median("uniq_per_s"),
                latency_proxy=median("MsAddedLatency"),pair_age=median("pair_age_ms"))


PRESETS = {"standard":(), "paced":("--pace-present","--shallow-queue"),
           "hard":("--pace-present","--present-own-window","--pace-hard","--present-waitable")}


def run_case(window,hwnd,out,fps,preset):
    if win.owner(hwnd)!=os.getpid() or win.user.GetForegroundWindow()!=hwnd:
        raise RuntimeError("自建图案不在前台。")
    window.period=1/fps
    window.setWindowTitle(f"开源帧生成对照  ·  PhyriadFG  ·  {preset}  ·  原始 {fps} FPS  ·  Ctrl + Alt + F10 停止")
    window.set_pan(time.perf_counter()+1)
    start=window.paints
    path=out/f"{fps}.csv"
    args=[str(EXE),"--capture-api","wgc","--hwnd",str(hwnd),"--force-single-gpu",
          "--duration","8","--csv",str(path),*PRESETS[preset]]
    with (out/f"{fps}.log").open("wb") as log:
        child=subprocess.Popen(args,creationflags=subprocess.CREATE_NO_WINDOW,stdin=subprocess.DEVNULL,
                               cwd=out,stdout=log,stderr=subprocess.STDOUT)
        try:
            deadline=time.perf_counter()+17
            while child.poll() is None:
                window.pump()
                if (win.owner(hwnd)!=os.getpid() or win.user.GetForegroundWindow()!=hwnd
                        or win.stop_requested() or not window.isVisible() or time.perf_counter()>deadline):
                    raise RuntimeError("失去焦点、已请求停止或启动超时。")
                time.sleep(.004)
        finally:
            if child.poll() is None:
                child.terminate()
                child.wait(3)
        if child.returncode:
            raise RuntimeError(f"测试程序退出码 {child.returncode}")
    points=window.timestamps()[start:]
    stamps=[t[0] for t in points[len(points)//4:]]
    measured=round((len(stamps)-1)/(stamps[-1]-stamps[0]),2) if len(stamps)>1 else None
    return dict(actual=measured,**parse(path))


def main(presets):
    verify()
    out=DIR/datetime.now().strftime("run-%Y%m%d-%H%M%S")
    out.mkdir(exist_ok=False)
    print(out,flush=True)
    app=QApplication([])
    if not win.user.RegisterHotKey(None,1,0x4003,0x79):
        raise RuntimeError("请先结束其他会话。")
    window=FlipTarget(SimpleNamespace(size=(2560,1440),fps=90,bordered=False,markers=False))
    try:
        window.setWindowTitle("开源帧生成对照  ·  正在准备图案")
        window.showFullScreen()
        window.pump()
        window.raise_()
        window.activateWindow()
        hwnd=int(window.winId())
        window.windowHandle().requestActivate()
        end=time.monotonic()+5
        while win.user.GetForegroundWindow()!=hwnd and time.monotonic()<end:
            window.pump()
            time.sleep(.008)
        if (win.owner(hwnd)!=os.getpid() or win.user.GetForegroundWindow()!=hwnd
                or win.window_geometry(hwnd,os.getpid())[:2]!=(2560,1440)):
            raise RuntimeError("需要自建的前台 2K 图案。")
        window.begin(hwnd)
        data={}
        print("自建窗口",hwnd,os.getpid(),flush=True)
        for preset in presets:
            folder=out/preset
            folder.mkdir()
            data[preset]={}
            for fps in (90,120):
                data[preset][fps]=run_case(window,hwnd,folder,fps,preset)
                print(preset,fps,data[preset][fps],flush=True)
            (out/"summary.json").write_text(json.dumps(data,indent=2),"utf8")
    finally:
        window.stop_grid()
        window.close()
        app.processEvents()
        win.user.UnregisterHotKey(None,1)


if __name__=="__main__":
    import argparse
    parser=argparse.ArgumentParser()
    parser.add_argument("preset",nargs="+",choices=PRESETS)
    main(parser.parse_args().preset)
