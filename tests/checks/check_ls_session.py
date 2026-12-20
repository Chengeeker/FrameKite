"""Opt-in LSFG 4 + real panel session, synthetic 1440p DXGI target owned by this process."""
from datetime import datetime
from types import SimpleNamespace
import json
import os
import time
from unittest.mock import patch

from framekite import LOCAL
from tests.checks.dxgi_pattern import QApplication, FlipTarget, win
from framekite.engines import alternative_session as alt
from framekite.diagnostics.live_metrics import FrameRates
from framekite.game.profiles import LOSSLESS, validate
from framekite.game.session import Session

# This particular grid.dll accepts only 90 and 120. Other rates keep the last value.
CASES = [(90,2),(120,2),(90,3),(120,3),(120,5)]


class Clocks(alt.PresentRates):
    def close(self):
        # Copy actual ETW streams only at shutdown. No per-frame file I/O.
        self.last = time.monotonic()
        super().close()
        Clocks.final = self


def stats(stream):
    if not stream or len(stream)<100:
        raise RuntimeError("没有足够的成功提交事件。")
    stamps=list(stream)
    _,low=FrameRates.measure(stamps,stamps[-1])
    return dict(frames=len(stamps),mean=round((len(stamps)-1)/(stamps[-1]-stamps[0]),2),low=low)


def sample(window,target,fps,mult,folder):
    window.period=1/fps
    window.setWindowTitle(f"LSFG 4  ·  原始 {fps} FPS  ·  固定 {mult}×  ·  Ctrl + Alt + F10 停止")
    window.set_pan(time.perf_counter()+.5)
    start=window.paints
    worker=Session(validate(dict(fg_backend=LOSSLESS,multiplier=mult)),target)
    worker.refresh=180
    finish=None
    event_count=0
    rows=[]
    Clocks.final=None
    with patch.object(alt,"PresentRates",Clocks):
        worker.thread.start()
        emergency=time.perf_counter()+9
        try:
            while time.perf_counter()<emergency:
                window.pump()
                if (not window.isVisible() or win.user.GetForegroundWindow()!=target[0]
                        or win.owner(target[0])!=os.getpid()):
                    raise RuntimeError("测试窗口失去前台，测试停止。")
                while not worker.events.empty():
                    msg=worker.events.get_nowait()
                    if msg["type"]=="alternative_active":
                        if (msg["hwnd"]!=target[0] or msg["source_pid"]!=target[1]
                                or tuple(msg[key] for key in ("width","height","scaled_width","scaled_height"))
                                !=(2560,1440,2560,1440)):
                            raise RuntimeError("输出尺寸或对象不符。")
                        finish=time.monotonic()+4.8
                    if msg["type"]=="rates":
                        rows.append(msg)
                        event_count+=int(msg.get("fps") is not None and msg.get("base") is not None)
                    if msg["type"]=="done":
                        raise RuntimeError(msg["error"] or "已停止测试。")
                if finish and time.monotonic()>=finish:
                    break
                time.sleep(.002)
            else:
                raise RuntimeError("等候测试结果超时。")
        finally:
            worker.cancel.set()
            end=time.monotonic()+7
            while worker.thread.is_alive() and time.monotonic()<end:
                QApplication.processEvents()
                worker.thread.join(.005)
    events=[]
    while not worker.events.empty():
        events.append(worker.events.get_nowait())
    if not events or events[-1]["type"]!="done" or events[-1]["error"] or worker.thread.is_alive():
        raise RuntimeError("独立进程未正常退出 "+str(events[-1:]))
    if not Clocks.final or event_count<4:
        raise RuntimeError(f"实时提交对照数据不足，{event_count} 组。")
    trace=Clocks.final
    first=trace.start+.7
    lists=[]
    for rates in (trace.base,trace.output):
        stream=rates._game_stream(trace.last)
        lists.append([t for t in stream or () if t>=first])
    base,output=lists
    left,right=max(base[0],output[0]),min(base[-1],output[-1])
    if right-left<2.8:
        raise RuntimeError("共同稳定区间不足。")
    def crop(stream):
        return [x for x in stream if left<=x<=right]
    painted=[t[0] for t in window.timestamps()[start:]]
    report=dict(request=[fps,mult],grid=stats(crop(painted)),game=stats(crop(base)),
                output=stats(crop(output)),paired=event_count,duration=round(right-left,2))
    if abs(report["grid"]["mean"]-fps)>1 or abs(report["game"]["mean"]-fps)>1:
        raise RuntimeError("实测图案速率与请求不符，禁止按请求值归档。")
    (folder/f"{fps}-{mult}.json").write_text(json.dumps(dict(report=report,rows=rows,
                                           base=base,output=output,grid=painted)),"utf8")
    return report


def main():
    alt.preflight(validate(dict(fg_backend=LOSSLESS)),refresh=180)
    app=QApplication([])
    folder=LOCAL/datetime.now().strftime("ls-qhd-%Y%m%d-%H%M%S")
    folder.mkdir()
    print(folder,flush=True)
    window=FlipTarget(SimpleNamespace(size=(2560,1440),fps=90,bordered=False,markers=False))
    try:
        window.setWindowTitle("LSFG 4  ·  请点击图案开始 2K 无声测试")
        window.showFullScreen()
        window.raise_()
        window.activateWindow()
        hwnd=int(window.winId())
        target=hwnd,os.getpid()
        window.windowHandle().requestActivate()
        end=time.monotonic()+6
        while win.user.GetForegroundWindow()!=hwnd and time.monotonic()<end:
            window.pump()
            time.sleep(.005)
        if (win.owner(hwnd)!=os.getpid() or win.user.GetForegroundWindow()!=hwnd
                or win.window_geometry(hwnd,os.getpid())[:2]!=(2560,1440)):
            raise RuntimeError("需要自建的前台 2K 图案。")
        window.begin(hwnd)
        all_results=[]
        for fps,mult in CASES:
            result=sample(window,target,fps,mult,folder)
            all_results.append(result)
            print(result,flush=True)
            (folder/"summary.json").write_text(json.dumps(all_results,indent=2),"utf8")
    finally:
        window.stop_grid()
        window.close()
        app.processEvents()


if __name__=="__main__":
    main()
