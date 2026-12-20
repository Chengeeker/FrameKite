"""Opt-in, muted Chrome test. No desktop capture, global input or remote debugging."""
import argparse
from ctypes import wintypes as w
from dataclasses import replace
import os
from pathlib import Path
import tempfile
import threading
import time
from types import SimpleNamespace
from unittest.mock import patch

from framekite import windows_api as win
from framekite.video import video_regions as regions
from framekite.video.video_profiles import AUTO_VIDEO, SiteStore, VideoStore
from framekite.video.video_session import VideoSession, preflight
from tests.checks.check_browser_video import LAB, Readback, StopTest, run, visible_browser
from tests.checks.check_video_status import StatusLab, indicator_visible


class FullscreenLab(StatusLab):
    def __init__(self, immediate=False, canvas=False):
        super().__init__(False)
        self.immediate = immediate
        self.canvas = canvas

    def page(self, i):
        # The same marker as check_video_clip, to find the video inside browser chrome.
        page = super().page(i).decode().replace("</style>", """
body{height:100vh;display:grid;place-items:center}
main{position:relative;width:min(100vw,177.7777778vh);aspect-ratio:16/9;overflow:hidden}
main::after{content:"";position:absolute;inset:0;border:6px solid #18d886;pointer-events:none}
video{display:block;width:100%;height:100%}
</style>""")
        page = page.replace("<video ", "<main><video ").replace("</video>", "</video></main>")
        if self.canvas:
            # Match check_video_clip: render only decoded frames, at the source cadence.
            page = page.replace("v.muted=true;", """
v.muted=true;
const layer=document.createElement("canvas");
layer.width=1280; layer.height=720;
layer.style.cssText="position:absolute;inset:0;width:100%;height:100%";
const draw=layer.getContext("2d",{alpha:false});
v.style.visibility="hidden"; v.after(layer);
function copy(){draw.drawImage(v,0,0);v.requestVideoFrameCallback(copy)}
v.requestVideoFrameCallback(copy);""")
        return page.replace("setInterval(async()=>{", """
document.addEventListener("click", async () => {
  await document.documentElement.requestFullscreen();
  if (document.fullscreenElement) await fetch(location.pathname + "?entered");
}, {once:true});
setInterval(async()=>{""").replace("if(next) location.replace(next);",
    "if(next && document.fullscreenElement) await document.exitFullscreen();").encode()

    def check(self, source, child, deadline):
        from framekite.ui import panel, qt_video
        from PySide6.QtCore import Qt
        app = panel.QApplication.instance() or panel.QApplication([])
        app.setQuitOnLastWindowClosed(False)
        panel.style_app(app)
        cfg = replace(AUTO_VIDEO, browser="chrome", scale=True, scaler="vsr")
        result = {}
        active = []
        changes = []
        session = None
        stopping = False

        def own_window():
            selected = visible_browser(child, self.token, "chrome")
            if (not selected or selected.target != source.target or selected.caption != source.caption
                    or child.poll() is not None):
                raise StopTest("只允许本轮临时测试页")
            return selected

        def post(message, key, info):
            target = own_window()
            if not win.user.PostMessageW(w.HWND(target.hwnd), message, key, w.LPARAM(info)):
                raise StopTest("无法向本轮专用窗口投递消息")

        def f11():
            post(0x0100, 0x7A, 0x00570001)
            post(0x0101, 0x7A, 0xC0570001)

        def poll(predicate, timeout, optional=False):
            end = min(deadline, time.monotonic()+timeout)
            while time.monotonic() < end:
                if not source.still_selected() or child.poll() is not None:
                    raise StopTest("专用窗口已切换")
                app.processEvents()
                if v.session_error or (session and not stopping and v.session is not session):
                    raise StopTest(v.session_error or "增强会话已结束或替换")
                if predicate():
                    return True
                time.sleep(.009)
            if not optional:
                raise StopTest("等待超时 "+v.status.text())
            return False

        def observe(event):
            if event["type"] == "active":
                active.append(event)
            if event["type"] in ("active", "resizing", "done"):
                changes.append(event["type"])
                print("event", event["type"], event.get("reason", ""), flush=True)
            dispatch(event)

        def locked(config, requested=None, **kwargs):
            nonlocal session
            if session or requested != source or own_window() != source:
                raise StopTest("只允许一次启动并连接本轮专用页")
            session = VideoSession(config, requested, **kwargs)
            return session

        def stage(name, full, since):
            count = len(result)
            def ready():
                if len(active) <= count or not v.connected or not v.reading or not v.reading.measured:
                    return False
                event = active[-1]
                if event["source"] != source.target or event["protection"] != "both":
                    raise StopTest("浏览器或弹幕规则不符")
                output = event["output"]
                if not regions.is_output(output, event["worker"], True) or regions.cloaked(output):
                    return False
                cur = own_window()
                if cur.fullscreen != full or (not full and cur.geometry[:2] != source.geometry[:2]):
                    return False
                if any(abs(a-b) > 2 for a,b in zip(regions.bounds(cur.hwnd), regions.bounds(output))):
                    return False
                return ((v.last.get("width"), v.last.get("height")) == cur.geometry[2:4]
                        and indicator_visible(v.notice, output))

            poll(ready, 15)
            observed = time.monotonic()-since
            cur = own_window()
            event = active[-1]
            output, worker = event["output"], event["worker"]
            before = v.last
            reader = Readback(output, worker, cur)
            try:
                end = time.monotonic()+3.4
                poll(lambda: time.monotonic() >= end or reader.error, 4)
                if reader.error:
                    raise StopTest(reader.error)
            finally:
                reader.close()
            report, _ = reader.report(SimpleNamespace(events=[]), 30)
            poll(ready, 1)
            data = dict(frame=cur.geometry[2:4], output=reader.size,
                        seconds_to_ready=round(observed, 2), same_worker=worker == active[0]["worker"],
                        source=v.last["source"], fps=v.last["fps"], rtx=v.last["enhancing"],
                        generated=v.last["generated"]-before["generated"],
                        shown=v.last["shown"]-before["shown"], motion_hz=report.get("motion_full_hz"),
                        intermediate=report.get("all", {}).get("intermediate", 0), hud=True)
            print(name, data, flush=True)
            result[name] = data
            if (not data["intermediate"] or min(data["generated"], data["shown"]) <= 0
                    or data["frame"] != data["output"]):
                raise StopTest("未确认中间帧或输出尺寸不符")

        if own_window().fullscreen:
            raise StopTest("测试需要从普通窗口开始")
        with tempfile.TemporaryDirectory(dir=LAB, prefix="test-panel-") as folder:
            prefs = Path(folder)
            VideoStore(prefs/"video.json").save("video", cfg)
            SiteStore(prefs/"video-sites.json").save(self.rules)
            ui = panel.Panel(panel.ProfileStore(prefs/"profiles.json"))
            v = ui.video
            dispatch = v.event
            try:
                ui.setAttribute(Qt.WA_ShowWithoutActivating)
                ui.setWindowState(Qt.WindowMinimized)
                handle = int(ui.winId())
                if not ui.video_mode or not v.registered or win.owner(handle) != os.getpid():
                    raise StopTest("测试面板未取得快捷键")
                with patch.object(qt_video, "VideoSession", locked), patch.object(v, "event", observe):
                    started = time.monotonic()
                    if not win.user.PostMessageW(w.HWND(handle), 0x312, qt_video.HOTKEY, 0x00780003):
                        raise StopTest("面板启动消息失败")
                    if self.immediate:
                        poll(lambda: session is not None, 2)
                        if active or session.requested.fullscreen or own_window().fullscreen:
                            raise StopTest("未能在首帧前固定普通窗口")
                        changes.append("window_pinned")
                    else:
                        stage("window", False, started)
                    self.requested.discard((0, "html"))
                    # Only the verified temporary Chrome window receives the click.
                    point = (source.geometry[1]//2 << 16) | (source.geometry[0]//2)
                    if self.immediate:
                        changes.append("click")
                        print("hotkey_to_click_ms", round((time.monotonic()-started)*1000, 1), flush=True)
                    started = time.monotonic()
                    post(0x201, 1, point)
                    post(0x202, 0, point)
                    html = poll(lambda: (0, "html") in self.requested, 2, optional=True)
                    if self.immediate:
                        # Require the page's own acknowledgement, not the F11 fallback.
                        if not html or active:
                            raise StopTest("未能在首个 active 前确认网页全屏")
                        changes.append("page_fullscreen")
                        print("click_to_ack_ms", round((time.monotonic()-started)*1000, 1), flush=True)
                    elif not html and not own_window().fullscreen:
                        f11()
                    print("mode", "requestFullscreen" if html else "F11", flush=True)
                    stage("fullscreen", True, started)
                    started = time.monotonic()
                    if html:
                        self.index = 1
                    else:
                        f11()
                    stage("restored", False, started)
                    stopping = True
                    v.stop()
                    poll(lambda: v.session is None, 7)
                    result.update(mode="requestFullscreen" if html else "F11", events=changes)
                    if self.immediate:
                        print("immediate", changes, flush=True)
                        if changes.index("page_fullscreen") > changes.index("active"):
                            raise StopTest("启动与全屏确认顺序不符")
            finally:
                if v.session:
                    v.session.cancel.set()
                    v.session.thread.join(8)
                    v.tick()
                ui.close()
                app.processEvents()
        return result


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--foreground", required=True, action="store_true")
    parser.add_argument("--keep-visible", action="store_true")
    parser.add_argument("--immediate", action="store_true", help="enter page fullscreen before first active")
    parser.add_argument("--canvas", action="store_true", help="copy the muted video onto a canvas")
    args = parser.parse_args()
    preflight(replace(AUTO_VIDEO, scale=True, scaler="vsr"))
    lab = FullscreenLab(args.immediate, args.canvas)
    with lab.http:
        thread = threading.Thread(target=lab.http.serve_forever, daemon=True)
        thread.start()
        try:
            report = run("chrome", 30, [], 2, False, 48, args.keep_visible,
                         windowed=True, tab=True, canvas=args.canvas, site_lab=lab)
        finally:
            lab.http.shutdown()
            thread.join(2)
    if "restored" not in report.get("sites", {}):
        raise SystemExit("窗口切换验证未通过")


if __name__ == "__main__":
    main()
