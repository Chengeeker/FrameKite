"""Foreground opt-in for our own 1080p text, shapes and movement. Never start a game."""
import argparse
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from datetime import datetime
import json
import os
import statistics
import subprocess
import time

from framekite import LOCAL
from tests.checks.check_scaling_quality import QApplication, Sheet, QImage, crop, difference, pattern
from tests.checks.check_scaling import check_pixels
from framekite.diagnostics.game_present import GamePresent
from framekite.diagnostics.live_metrics import FrameRates
from framekite.engines import lossless_session as ls
from framekite.engines.lossless_core import Options
from framekite.diagnostics import replay
from framekite import windows_api as win


def visible(pid):
    matches = []
    @win.c.WINFUNCTYPE(win.w.BOOL,win.w.HWND,win.w.LPARAM)
    def collect(hwnd, unused):
        if win.owner(hwnd)==pid and (geometry:=win.window_geometry(hwnd,pid)):
            name = win.c.create_unicode_buffer(200)
            win.user.GetClassNameW(hwnd,name,len(name))
            matches.append((hwnd,name.value,geometry[:2],
                            hex(win.user.GetWindowLongW(hwnd,-20) & 0xffffffff)))
        return True
    if not win.user.EnumWindows(collect,0):
        raise win.c.WinError()
    return matches


def pixels(hwnd,pid):
    """Read *only* the verified output HWND, in BGRA without JPEG or rescaling."""
    if win.owner(hwnd)!=pid:
        raise RuntimeError("测试输出窗口已经消失。")
    ff = replay.verified_binary()
    result = subprocess.run([str(ff),"-hide_banner","-loglevel","error","-nostdin",
        "-filter_complex",f"gfxcapture=hwnd={int(hwnd)}:capture_cursor=0:max_framerate=60:"
        "output_fmt=8bit,hwdownload,format=bgra[v]","-map","[v]","-frames:v","1",
        "-an","-f","rawvideo","pipe:1"],capture_output=True,timeout=5,
        creationflags=subprocess.CREATE_NO_WINDOW)
    if result.returncode or len(result.stdout)!=2560*1440*4 or win.owner(hwnd)!=pid:
        raise RuntimeError(f"无损采样失败 {len(result.stdout)} bytes {result.stderr[-400:]!r}")
    return QImage(result.stdout,2560,1440,2560*4,QImage.Format_RGB32).copy()


def active(app,window,target):
    app.processEvents()
    if (not window.isVisible() or win.user.GetForegroundWindow()!=target[0]
            or win.owner(target[0])!=os.getpid() or win.stop_requested()):
        raise RuntimeError("测试中止，前台已切换或请求了停止。")


@contextmanager
def child_for_window(app,target,options,pool):
    child = ls.start(target,options)
    try:
        yield child
    finally:
        # The real panel uses a session thread. A foreground harness blocking
        # the target HWND here can deadlock native window restoration messages.
        task = pool.submit(child.close)
        while not task.done():
            app.processEvents()
            time.sleep(.002)
        task.result()


def run_case(app,window,target,options,seconds,take_pixels):
    active(app,window,target)
    trace = None
    picture = task = None
    done = None
    seen = None
    rates = FrameRates()
    report = {}
    history = []
    with ThreadPoolExecutor(max_workers=2) as pool, child_for_window(app,target,options,pool) as child:
        started = time.monotonic()
        try:
            trace = GamePresent(child.pid)
            trace.start()
            while time.monotonic()-started<14:
                active(app,window,target)
                now = time.monotonic()
                for event in child.drain():
                    print(event,flush=True)
                    if event["type"]=="active" and not done:
                        report["size"] = [event[k] for k in ("width","height","scaled_width","scaled_height")]
                        done = now+seconds
                if child.process.poll() is not None:
                    raise RuntimeError(f"子进程提前结束 {child.process.returncode}")
                if now-started > .4 and not seen:
                    found = visible(child.pid)
                    if found:
                        print("worker windows",found,flush=True)
                        seen = found
                if done:
                    rates.add_game(trace.drain(),done-seconds+.55,now)
                    if now>done-seconds+.65 and not task and take_pixels:
                        out = [w for w in visible(child.pid) if w[2]==(2560,1440)]
                        if len(out)==1:
                            task = pool.submit(pixels,out[0][0],child.pid)
                    if not history or now-history[-1][0]>.12:
                        stream = rates._game_stream(now)
                        if stream and (v:=FrameRates.current(stream)):
                            history.append((now,v))
                    if now>=done and (not task or task.done()):
                        stream = rates._game_stream(now)
                        if stream and len(stream)>2:
                            _,low = FrameRates.measure(stream,now)
                            report.update(events=len(stream),low=low,
                                average=round((len(stream)-1)/(stream[-1]-stream[0]),2))
                            print("DXGI",report,flush=True)
                        if task:
                            picture = task.result()
                        break
                time.sleep(.003)
            else:
                raise RuntimeError("小黄鸭测试等待超时。")
        finally:
            if trace:
                trace.close()
        if take_pixels and picture is None:
            raise RuntimeError("未找到本次进程的全屏输出。")
    print("release",child.process.returncode,child.phase,"forced",child.forced,flush=True)
    if child.process.returncode:
        list(child.drain())
        raise RuntimeError(f"小黄鸭退出异常 {child.process.returncode}")
    if picture:
        check_pixels(picture,(1920,1080),(2560,1440))
        report.update(difference(crop(picture),pattern(4/3)))
    if history:
        rate = statistics.median(v for _,v in history)
        report.update(output_fps=round(rate,2),samples=len(history))
    return picture,report


def cases(suite):
    if suite=="smoke":
        return [("LS1 + LSFG 4",Options(scaler=1,sharpness=1),3.0,True)]
    if suite=="scales":
        return [(name,Options(scaler=n,fg=0,sharpness=sharp,subtype=subtype),1.8,True)
                for n,name,sharp,subtype in [(1,"LS1",1,0),(3,"NIS",1,0),(4,"SGSR",1,0),
                    (5,"Bicubic CAS",1,0),(6,"Anime4K M",1,1),(2,"FSR optimized",1,1)]]
    return [(name,opt,4.,False) for name,opt in [
        ("LSFG 4 off", Options(scaler=1,fg=0,sharpness=1)),
        ("LSFG 4 2x", Options()),
        ("LSFG 4 3x", Options(multiplier=3)),
        ("LSFG 4 4x", Options(multiplier=4,scaler=1,sharpness=1)),
        ("LSFG 4 6x", Options(multiplier=6)),
        ("LSFG 4 adaptive 150", Options(adaptive=1,target=150))]]


def start_pattern(app):
    window = Sheet()
    window.setWindowTitle("原神图形设置 · 无声缩放与帧生成对照")
    window.show()
    window.raise_()
    window.activateWindow()
    hwnd = int(window.winId())
    window.windowHandle().requestActivate()
    app.processEvents()
    if win.user.GetForegroundWindow()!=hwnd:
        window.status = "请点击测试图案开始   ·   Ctrl + Alt + F10 取消"
        window.repaint()
        QApplication.alert(window,8000)
    until = time.monotonic()+12
    while time.monotonic()<until and win.user.GetForegroundWindow()!=hwnd:
        if not window.isVisible() or win.stop_requested():
            raise RuntimeError("测试已取消。")
        app.processEvents()
        time.sleep(.01)
    if win.user.GetForegroundWindow()!=hwnd:
        raise RuntimeError("未取得图案的前台焦点，未启动捕获。")
    target = hwnd,os.getpid()
    active(app,window,target)
    if win.window_geometry(*target)[:2]!=(1920,1080) or win.bounds(hwnd,None,True)[1]!=(2560,1440):
        raise RuntimeError("需要本机 1080p 客户区和 1440p 屏幕。")
    return window,target


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--suite", choices=("smoke","scales","rates","all"),default="smoke")
    suite = parser.parse_args().suite
    ls.core.verify()
    ls.core.ensure_no_client()
    ls.engine.ensure_engine_available()
    if not win.user.RegisterHotKey(None,1,0x4003,0x79):
        raise RuntimeError("请先停止其他会话。")
    app = QApplication([])
    folder = LOCAL/datetime.now().strftime("ls-%Y%m%d-%H%M%S")
    folder.mkdir(exist_ok=False)
    print(folder,flush=True)
    results = {}
    window = None
    try:
        window,target = start_pattern(app)
        plan = cases(suite) if suite!="all" else cases("smoke")+cases("rates")+cases("scales")
        for num,(name,opt,seconds,snapshot) in enumerate(plan,1):
            print(name,flush=True)
            window.status = f"{num}/{len(plan)}    {name}"
            window.repaint()
            picture,report = run_case(app,window,target,opt,seconds,snapshot)
            if picture:
                crop(picture).save(str(folder/f"sample-{opt.scaler}.png"))
            print(report,flush=True)
            results[name] = report
            (folder/"scores.json").write_text(json.dumps(results,ensure_ascii=False,indent=2),"utf8")
    finally:
        if window:
            window.close()
        app.processEvents()
        win.user.UnregisterHotKey(None,1)
    print("完成，测试窗口和工作进程已退出。",flush=True)


if __name__=="__main__":
    main()
