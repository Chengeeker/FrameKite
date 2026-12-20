"""Validate all window scalers on our own animated Qt window, with and without FG.

No desktop capture or game launch. The engine's temporary back-buffer proof
is checked in memory and removed before the next case.
"""
import argparse
import os
import queue
import subprocess
import time
from unittest.mock import patch

from tests.checks.check_fullscreen import MARKERS, check_opacity
from tests.checks.check_resize import QApplication, QColor, QPainter, Pattern, Session, win
from framekite.game.game_launch import matches_fullscreen
from framekite.game import genshin_mfg as engine
from framekite.game.profiles import DEFAULTS, EXTERNAL
from framekite.diagnostics.proof_capture import ProofCapture
from PySide6.QtGui import QImage
from framekite.diagnostics.replay import output_window


SCALERS = {1: ("Lanczos-2", 1), 2: ("FSR 1.0", 6), 3: ("Anime4K", 4), 4: ("Catmull-Rom", 1)}


class MarkedPattern(Pattern):
    def paintEvent(self, event):
        super().paintEvent(event)
        w, h = self.width(), self.height()
        radius = max(5, round(.013 * min(w, h)))
        with QPainter(self) as painter:
            for x, y, color in MARKERS:
                painter.fillRect(round(w*x)-radius, round(h*y)-radius,
                                 2*radius, 2*radius, QColor(*color))


def check_pixels(jpeg, client, screen):
    # Aspect-preserving fill may leave black bars on non-16:9 screens.
    image = jpeg if isinstance(jpeg,QImage) else QImage.fromData(jpeg)
    if image.isNull() or abs(image.height()*screen[0]/screen[1]-image.width()) > 3:
        raise RuntimeError("测试帧与屏幕宽高比不匹配")
    factor = min(image.width()/client[0], image.height()/client[1])
    for x, y, expected in MARKERS:
        px = round(image.width()/2 + (x-.5)*client[0]*factor)
        py = round(image.height()/2 + (y-.5)*client[1]*factor)
        rgb = image.pixelColor(px, py).getRgb()[:3]
        if any(abs(actual-want) > 65 for actual, want in zip(rgb, expected)):
            raise RuntimeError(f"缩放标记 ({x}, {y}) 异常，期望 {expected}，实际 {rgb}")


def run_case(app, window, mode, fg, *, inspect=False, nv_overlay=0, cycle=()):
    name, upscaler = SCALERS[mode]
    hwnd, pid = int(window.winId()), os.getpid()
    original = win.window_geometry(hwnd, pid)
    monitor = win.bounds(hwnd, None, True)
    screen = monitor[1]
    if not original or min(screen[0]/original.client_w, screen[1]/original.client_h) <= 1:
        raise RuntimeError(f"需使用小于屏幕的自建窗口，当前为 {original}，屏幕为 {screen}")
    multiplier = 4 if cycle else 2
    settings = dict(DEFAULTS, scale_enabled=1, scale_mode=mode, fg_enabled=fg,
                    fg_backend=EXTERNAL, multiplier=multiplier, adaptive=0, counter=0, nv_overlay=nv_overlay)
    job = Session(settings, (hwnd, pid))
    if not job.demo or job.driver:
        raise RuntimeError("仅允许自建窗口的外置流程")
    proof = ProofCapture()
    result = dict(desktop=[], rates=[], quick=[], trace=[], variants=[])
    switches = list(cycle)
    hud = None
    if inspect and fg:
        from framekite.diagnostics.live_metrics import LiveTools
        job.tools = LiveTools()
        if cycle:
            from framekite.ui.qt_fps import FrameHud
            hud = FrameHud()
    children = []
    popen = subprocess.Popen

    def observe(args, **kwargs):
        if args[0] == str(engine.WORKER):
            required = {f"hwnd={hwnd}", "capture_api=1", "source=0", "window_mode=1",
                        f"upscaler={upscaler}", f"upscale_perf={int(mode==4)}", f"mfg={fg}"}
            if children or not required.issubset(args) or win.owner(hwnd) != pid:
                raise RuntimeError(f"窗口或引擎启动参数异常，缺少 {required.difference(args)}")
            proof.configure(kwargs["env"])
            # Request the first real output before the window can lose focus.
            proof.request("real")
            child = popen(args, **kwargs)
            children.append(child)
            return child
        return popen(args, **kwargs)

    label = f"DLSS-G {multiplier}×" if fg else "单独缩放"
    print(f"{name}  {label}  {original[:2]} → {screen}", flush=True)
    with patch.object(engine.subprocess, "Popen", observe):
        job.thread.start()
        try:
            ready = pixels = covered = False
            stats = None
            end = time.monotonic()+(25 if cycle else 16)
            seen = None
            switching = countdown = None
            while time.monotonic() < end:
                app.processEvents()
                if inspect and (win.user.GetForegroundWindow()!=hwnd or not window.isVisible()):
                    raise RuntimeError("测试窗口已离开前台，停止测试")
                current = win.window_geometry(hwnd, pid)
                if current != original:
                    raise RuntimeError(f"测试窗口尺寸变化 {original} → {current}")
                # The proof pipe and output window must belong to the same
                # self-hosted test even if focus changes during verification.
                try:
                    event = job.events.get(timeout=.008)
                except queue.Empty:
                    event = {}
                kind = event.get("type")
                if kind == "done":
                    raise RuntimeError(event["error"] or "测试会话提前结束")
                if kind == "resizing":
                    raise RuntimeError("源窗口没有切换，却触发了重新连接")
                if kind in ("scaling", "verified"):
                    if (kind != ("verified" if fg else "scaling") or len(children) != 1 or
                            event["worker_pid"] != children[0].pid or event["hwnd"] != hwnd or
                            event["source_pid"] != pid or event["settings"]["scale_mode"] != mode):
                        raise RuntimeError("引擎状态、测试来源或缩放算法不匹配")
                    ready = True
                    result["loaded"] = event.get("overlay_loaded")
                    result["selected"] = engine.overlay_target(pid,event["worker_pid"])
                    print("实际尺寸", tuple(event.get(k) for k in
                        ("width","height","scaled_width","scaled_height","screen_width","screen_height")),
                        "源窗口在前台", win.user.GetForegroundWindow()==hwnd, flush=True)
                if kind == "desktop_overlay":
                    result["desktop"].append(event["state"])
                    print("桌面浮窗层级",event["state"],flush=True)
                if kind == "rates":
                    result["trace"].extend(t for t,_,_ in event.pop("frames",()))
                    result["rates"].append(event)
                    if hud and event["fps"]:
                        values = tuple(event[k] for k in ("fps","low","base","base_low"))
                        hud.position((hwnd,pid),0,True,values,event["base_source"],scaled=True,
                                     worker_pid=children[0].pid)
                if kind == "instant":
                    result["quick"].append(event)
                if kind == "sent" and switching and switching == event["settings"]["scale_mode"]:
                    countdown = time.monotonic()+.30
                if kind == "stats" and event.get("generated"):
                    if not fg or not event["real"] or event["multiplier"] != multiplier:
                        raise RuntimeError(f"帧生成状态不符 {event}")
                    stats = event
                if not children:
                    continue
                worker = children[0]
                if not covered:
                    out = output_window(worker.pid)
                    if out:
                        if (not matches_fullscreen((out[0], worker.pid), screen, out[1]) or
                                win.bounds(out[0], None, True) != monitor):
                            raise RuntimeError(f"输出层没有覆盖目标显示器 {out[1]}")
                        check_opacity(out[0])
                        covered = True
                if not pixels:
                    jpeg = proof.poll(native=inspect)
                    if jpeg is not None:
                        check_pixels(jpeg, original[:2], screen)
                        if inspect:
                            result["frame"] = jpeg
                        pixels = True
                if switching:
                    if countdown and time.monotonic() >= countdown:
                        proof.request("real")
                        countdown = None
                    raster = proof.poll(native=True)
                    if raster is not None:
                        check_pixels(raster,original[:2],screen)
                        result["variants"].append((switching,raster))
                        print("已收到",SCALERS[switching][0],"原尺寸输出",flush=True)
                        switching = None
                    continue
                if ready and covered and pixels and (not fg or stats):
                    seen = seen or time.monotonic()
                    if inspect and (time.monotonic()-seen < (1.35 if cycle else 3.5 if fg else .60)):
                        continue
                    if switches:
                        switching = switches.pop(0)
                        window.status = f"缩放切换测试   ·   {SCALERS[switching][0]}"
                        job.changes.put(dict(settings,scale_mode=switching))
                        continue
                    if hud and hud.isVisible():
                        from framekite import nv_desktop as nv
                        anchor = nv.desktop_anchor()
                        out = output_window(worker.pid)
                        if anchor and out:
                            h = int(hud.winId())
                            result["stack"] = [nv._above(anchor,out[0]),nv._above(anchor,h),nv._above(h,out[0])]
                            print("NVIDIA > output / NVIDIA > HUD / HUD > output",result["stack"],flush=True)
                    if inspect:
                        print("NVIDIA",result["desktop"],"loaded",result["loaded"],
                              "selected", result["selected"],"quick",len(result["quick"]),flush=True)
                    print("四角、中心和输出区域通过", stats or "mfg=0", flush=True)
                    break
            else:
                raise TimeoutError(f"缩放验证超时 ready={ready} covered={covered} pixels={pixels} "
                                   f"switching={switching} desktop={result['desktop']} stats={stats}")
        finally:
            if hud:
                hud.close()
            job.cancel.set()
            deadline = time.monotonic()+13
            while job.thread.is_alive() and time.monotonic() < deadline:
                app.processEvents()
                job.thread.join(timeout=.015)
            if job.thread.is_alive() or any(child.poll() is None for child in children):
                raise RuntimeError("测试会话或子进程未退出")
            proof.close()
    engine.ensure_engine_available()
    return result


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--mode", type=int, choices=SCALERS)
    parser.add_argument("--fg", type=int, choices=(0, 1))
    args = parser.parse_args()
    app = QApplication([])
    engine.ensure_engine_available()
    window = MarkedPattern()
    window.setWindowTitle("缩放与帧生成 · 无声验证")
    try:
        window.show()
        window.raise_()
        window.activateWindow()
        app.processEvents()
        for fg in (0, 1) if args.fg is None else (args.fg,):
            for mode in SCALERS if args.mode is None else (args.mode,):
                app.processEvents()
                run_case(app, window, mode, fg)
    finally:
        window.close()
        app.processEvents()
    print("所有选定模式均通过，测试窗口及其引擎已退出。")


if __name__ == "__main__":
    main()
