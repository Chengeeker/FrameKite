"""Foreground-only high-rate check through the real Session path. No game or desktop."""
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime
import json
import os
import re
import subprocess
import sys
import time

from tests.checks.check_lossless import QApplication, Sheet, active, win
from PySide6.QtGui import QColor, QPainter
from framekite.game.profiles import DEFAULTS, MAGPIE_SCALERS
from framekite.game.session import Session
from framekite.engines import magpie_runtime as mp
from framekite.diagnostics import replay


class CodedSheet(Sheet):
    """A small gray-coded serial inside the chart, read after scaling."""
    def __init__(self):
        self.stamps = []
        super().__init__()
        self.clock.stop()

    def paintEvent(self, event):
        super().paintEvent(event)
        serial = len(self.stamps)%4096
        gray = serial ^ (serial>>1)
        self.stamps.append(time.perf_counter())
        with QPainter(self) as p:
            p.scale(1/self.devicePixelRatioF(),1/self.devicePixelRatioF())
            for index,bit in enumerate([1]+[(gray>>i)&1 for i in range(12)]+[0]):
                p.fillRect(720+index*24,735,24,18,QColor("#bbbbbb" if bit else "#282828"))


def read_ids(ff,hwnd,pid):
    if win.owner(hwnd)!=pid or win.window_geometry(hwnd,pid)[:2]!=(2560,1440):
        raise RuntimeError("不符合测试的输出窗口。")
    # 1920x1080 -> 2560x1440. Only the 448x24 strip leaves FFmpeg.
    args=[str(ff),"-hide_banner","-loglevel","info","-nostdin","-filter_complex",
          f"gfxcapture=hwnd={hwnd}:capture_cursor=0:max_framerate=240:output_fmt=8bit,"
          "hwdownload,format=bgra,crop=448:24:960:980,showinfo[v]","-map","[v]",
          "-fps_mode","passthrough","-t","3.5","-an","-f","rawvideo","pipe:1"]
    result=subprocess.run(args,capture_output=True,timeout=6,creationflags=subprocess.CREATE_NO_WINDOW)
    if result.returncode or win.owner(hwnd)!=pid:
        raise RuntimeError(f"只读测试窗口失败 {result.stderr[-280:]!r}")
    pts=[float(t) for t in re.findall(rb" n:\s*\d+\s+pts:\s*-?\d+\s+pts_time:\s*([0-9.e+-]+)",result.stderr)]
    steps=[]
    frame_size=448*24*4
    if not pts or len(result.stdout)%frame_size or len(pts)<len(result.stdout)//frame_size:
        raise RuntimeError(f"采样格式异常 {len(pts)}, {len(result.stdout)}")
    for j in range(len(result.stdout)//frame_size):
        at=j*frame_size+4*(12*448+16)
        bits=[result.stdout[at+i*32*4]>110 for i in range(14)]
        if not bits[0] or bits[-1]:
            raise RuntimeError("放大后定位块无效。")
        code=sum(int(v)<<k for k,v in enumerate(bits[1:13]))
        value=0
        while code:
            value ^= code
            code >>= 1
        steps.append((pts[j],value))
    return steps


def analyze(steps,stamps):
    records=[row for row in steps if row[0]>=steps[0][0]+.3]
    ids=[value for _,value in records]
    if len(records)<45 or min(ids)<0 or max(ids)>=len(stamps) or ids!=sorted(ids):
        raise RuntimeError("有效帧编号不足、回退或越界。")
    elapsed=stamps[ids[-1]]-stamps[ids[0]]
    if elapsed<2:
        raise RuntimeError("连续样本过短。")
    max_jump=max(b-a for a,b in zip(ids,ids[1:]))
    return dict(source_hz=round((ids[-1]-ids[0])/elapsed,2),
                readback_unique_hz=round((len(set(ids))-1)/elapsed,2),
                repeats=len(ids)-len(set(ids)),missed=ids[-1]-ids[0]+1-len(set(ids)),
                max_delta=max_jump,frames=len(ids))


def run(app,window,target,mode,ff,out):
    window.status=f"Magpie  ·  {MAGPIE_SCALERS[mode]}  ·  120 FPS 逐帧检查"
    window.repaint()
    worker=Session(dict(DEFAULTS,fg_enabled=0,scale_enabled=1,mp_mode=mode),target)
    worker.thread.start()
    begin=time.monotonic()
    deadline=begin+14
    next_paint=begin
    job=None
    output=None
    stopped=False
    try:
        with ThreadPoolExecutor(max_workers=1) as pool:
            while time.monotonic()<deadline:
                # Session owns the stop hotkey. Also abort on window focus loss.
                active(app,window,target)
                now=time.monotonic()
                if now>=next_paint:
                    window.repaint()
                    next_paint=max(next_paint+1/120,now+.001)
                while not worker.events.empty():
                    event=worker.events.get_nowait()
                    if event["type"]=="done":
                        stopped=True
                        raise RuntimeError(event["error"] or "测试已中止")
                    if event["type"]=="alternative_active":
                        pid=event["worker_pid"]
                        output=mp.output_window(pid,target[0])
                        if not output:
                            raise RuntimeError("未确认本次缩放窗口。")
                        ready=now+.55
                if output and not job and now>ready:
                    job=pool.submit(read_ids,ff,output,pid)
                if job and job.done():
                    steps=job.result()
                    result=analyze(steps,window.stamps)
                    (out/f"{mode}.json").write_text(json.dumps(dict(result=result,steps=steps,
                                                     stamps=window.stamps)),"utf8")
                    return result
                time.sleep(.0008)
        raise TimeoutError("未按时取得输出。")
    finally:
        worker.cancel.set()
        end=time.monotonic()+5
        while worker.thread.is_alive() and time.monotonic()<end:
            app.processEvents()
            worker.thread.join(.01)
        if worker.thread.is_alive():
            raise RuntimeError("便携引擎未退出。")
        if not stopped:
            events=[]
            while not worker.events.empty():
                events.append(worker.events.get_nowait())
            if not events or events[-1].get("type")!="done" or events[-1].get("error"):
                raise RuntimeError(f"退出异常 {events[-1:]}")
        mp.idle()


def main():
    mp.check()
    mp.idle()
    ff=replay.verified_binary()
    app=QApplication([])
    window=CodedSheet()
    out=mp.DIR/datetime.now().strftime("readback-%Y%m%d-%H%M%S")
    out.mkdir()
    print(out,flush=True)
    # Temporal upscalers rebuild detail from estimated motion, so a still coded
    # chart cannot judge them and they may fail without a matching GPU backend.
    modes=[int(a) for a in sys.argv[1:]] or [m for m in MAGPIE_SCALERS if m<=3]
    try:
        window.show()
        window.raise_()
        window.activateWindow()
        target=int(window.winId()),os.getpid()
        end=time.monotonic()+5
        while win.user.GetForegroundWindow()!=target[0] and time.monotonic()<end:
            app.processEvents()
            time.sleep(.005)
        active(app,window,target)
        if win.window_geometry(*target)[:2]!=(1920,1080) or win.bounds(target[0],None,True)[1]!=(2560,1440):
            raise RuntimeError("图案测试需要 1440p 屏幕和 1080p 原始窗口。")
        for mode in modes:
            name=MAGPIE_SCALERS[mode]
            result=run(app,window,target,mode,ff,out)
            print(name,result,flush=True)
    finally:
        window.close()
        app.processEvents()


if __name__=="__main__":
    main()
