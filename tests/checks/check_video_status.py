"""Opt-in Chrome test. Muted loopback clip, separate profile, only our own output."""
import argparse
import ctypes as c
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
from framekite.video import video_regions
from framekite.video.video_profiles import AUTO_VIDEO, SiteStore, VideoStore
from framekite.video.video_session import VideoSession, preflight
from tests.checks.check_browser_video import LAB, Readback, StopTest, run
from tests.checks.check_video_sites import Lab
from tests.checks.check_video_clip import clock_file


def indicator_visible(notice, output):
    """Check HWND ordering, physical bounds and DWM visibility without a desktop capture."""
    hwnd = int(notice.winId())
    if (not notice.isVisible() or win.owner(hwnd) != os.getpid() or
            not win.user.IsWindowVisible(hwnd) or video_regions.cloaked(hwnd)):
        return False
    a, b, x, y = video_regions.bounds(hwnd)
    left, top, right, bottom = video_regions.bounds(output)
    if not (left <= a < x <= right and top <= b < y <= bottom):
        return False
    above = win.user.GetWindow
    above.argtypes = (w.HWND, w.UINT)
    above.restype = w.HWND
    cursor = output
    for _ in range(256):
        cursor = above(cursor, 3)  # GW_HWNDPREV
        if not cursor or cursor == hwnd:
            return cursor == hwnd
    return False


class StatusLab(Lab):
    def __init__(self, resume):
        super().__init__(False)
        self.resume = resume
        self.fps = 60 if resume else 30
        if resume:
            self.clip = clock_file(self.fps).read_bytes()

    def page(self, i):
        # Add a compositor-driven scrolling comment above the encoded motion.
        page = super().page(i).decode()
        page = page.replace("本地无声测试　1 / 2", "FrameKite　·　无声测试　·　滚动弹幕")
        if self.resume:
            # The local harness signals by changing the index. Freeze the complete
            # page in the same tab, then resume the 60 FPS clip at normal speed.
            page = page.replace("v.muted=true;", "v.muted=true; v.playbackRate=.5;")
            page = page.replace("if(next) location.replace(next);", """
  const comment = document.querySelector("p");
  if (next && !v.paused) {
    v.pause();
    comment.textContent = "FrameKite · 暂停测试 · 7 秒后继续";
    comment.style.animation = "none";
    comment.style.left = "38vw";
  } else if (!next && v.paused && v.readyState >= 2) {
    comment.textContent = "FrameKite · 已恢复 · 60 FPS";
    comment.removeAttribute("style");
    v.playbackRate = 1;
    await v.play();
  }""")
        return page.replace("</style>", """
p{left:0;top:2vh;animation:slide 7s linear infinite;white-space:nowrap;font-size:1.4vw}
@keyframes slide{from{transform:translateX(100vw)}to{transform:translateX(-100%)}}
</style>""").encode()

    def check(self, source, child, deadline):
        from framekite.ui import panel, qt_video
        from PySide6.QtCore import Qt
        app = panel.QApplication.instance() or panel.QApplication([])
        app.setQuitOnLastWindowClosed(False)
        panel.style_app(app)
        result = {}
        if not source.fullscreen:
            raise StopTest("需要独立全屏测试窗口")
        with tempfile.TemporaryDirectory(dir=LAB, prefix="test-panel-") as folder:
            prefs = Path(folder)
            VideoStore(prefs / "video.json").save("video", AUTO_VIDEO)
            SiteStore(prefs / "video-sites.json").save(self.rules)
            ui = panel.Panel(panel.ProfileStore(prefs / "profiles.json"))
            v = ui.video
            handle = int(ui.winId())
            output = {}
            events = v.event

            def observe(event):
                if event["type"] == "active":
                    output.update(event)
                events(event)

            def locked(config, requested=None, **kwargs):
                if requested != source or not source.still_selected():
                    raise StopTest("只允许测试本轮专用窗口")
                return VideoSession(config, requested, **kwargs)

            def pump(predicate, timeout):
                end = min(deadline, time.monotonic() + timeout)
                while time.monotonic() < end:
                    if not source.still_selected() or child.poll() is not None:
                        raise StopTest("测试窗口已切换")
                    app.processEvents()
                    if v.session_error:
                        raise StopTest("面板错误 "+v.session_error)
                    if predicate():
                        return
                    time.sleep(.007)
                raise StopTest("等待超时 "+v.status.text())

            def sample(hwnd, pid, seconds):
                if deadline-time.monotonic() < seconds+.6:
                    raise StopTest("剩余时间不足")
                reader = Readback(hwnd, pid, source, fps=self.fps)
                try:
                    until = time.monotonic() + seconds
                    pump(lambda: time.monotonic() >= until or reader.error, seconds+.5)
                    if reader.error:
                        raise StopTest(reader.error)
                finally:
                    reader.close()
                info, _ = reader.report(SimpleNamespace(events=[]), self.fps)
                return dict(hz=info.get("motion_full_hz"), **info.get("all", {}))

            try:
                if not ui.video_mode or not v.registered or win.owner(handle) != os.getpid():
                    raise StopTest("测试面板未取得快捷键")
                ui.setAttribute(Qt.WA_ShowWithoutActivating)
                ui.setWindowState(Qt.WindowMinimized)
                result["input"] = sample(*source.target, 3.0 if self.resume else 5.0)
                print("original", result["input"], flush=True)
                cases = [("combined", True)]
                if not self.resume:
                    cases.append(("rife", False))
                for key, scale in cases:
                    if deadline-time.monotonic() < 14:
                        raise StopTest("时间不足，结束本轮")
                    output.clear()
                    cfg = replace(AUTO_VIDEO, browser=source.key, scale=scale, scaler="vsr")
                    v.apply(cfg)
                    with patch.object(qt_video, "VideoSession", locked), patch.object(v, "event", observe):
                        if not win.user.PostMessageW(w.HWND(handle), 0x312, qt_video.HOTKEY, 0x00780003):
                            raise StopTest("无法向本轮测试面板提交快捷键")
                        pump(lambda: output and v.reading and v.reading.measured, 18)
                        if not v.site or v.site.protection != "both" or output["source"] != source.target:
                            raise StopTest("未能核对自动规则和测试窗口")
                        hwnd, pid = output["output"], output["worker"]
                        start = indicator_visible(v.notice, hwnd)
                        print("panel", key, v.notice.title.text(), v.notice.message.text(), flush=True)
                        if self.resume:
                            result["before"] = sample(hwnd, pid, 3.5)
                            print("before", result["before"], flush=True)
                            self.index = 1
                            paused_at = time.monotonic()
                            pump(lambda: time.monotonic() - paused_at >= 7.0, 7.6)
                            label = v.notice.title.text()
                            print("paused", label, flush=True)
                            if (not v.session or v.connected or not v.notice.isVisible()
                                    or "FPS" in label or not video_regions.cloaked(hwnd)):
                                raise StopTest("暂停后仍在显示旧画面或读数")
                            result["paused"] = label
                            self.index = 0
                            pump(lambda: v.connected and v.reading and v.reading.measured
                                 and v.last.get("source", 0) > 55, 12)
                            if output["worker"] != pid or output["output"] != hwnd:
                                raise StopTest("没有在同一会话恢复")
                            print("resumed", v.notice.title.text(), flush=True)
                        motion = sample(hwnd, pid, 8.0)
                        compact = indicator_visible(v.notice, hwnd) and v.notice.small
                        live = v.notice.title.text()
                        data = dict(motion=motion, start=start, compact=compact, status=live,
                                    protection=output["protection"], source=v.last.get("source"),
                                    fps=v.last.get("fps"), generated=v.last.get("generated"),
                                    shown=v.last.get("shown"), enhancing=v.last.get("enhancing"),
                                    vsrUnavailable=v.last.get("vsrUnavailable"))
                        v.stop()
                        pump(lambda: v.session is None, 7)
                        data.update(previous=v.previous.text(), stopped=v.notice.title.text())
                        print(key, data, flush=True)
                        result[key] = data
            finally:
                if v.session:
                    v.session.cancel.set()
                    v.session.thread.join(8)
                    v.tick()
                ui.close()
                app.processEvents()
            if v.registered or (prefs / "profiles.json").exists():
                raise StopTest("面板未正确释放")
        return result


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--foreground", action="store_true", required=True)
    parser.add_argument("--keep-visible", action="store_true")
    parser.add_argument("--resume", action="store_true", help="30 FPS, pause 7 seconds, then 60 FPS")
    args = parser.parse_args()
    preflight(replace(AUTO_VIDEO, scale=True, scaler="vsr"))
    lab = StatusLab(args.resume)
    with lab.http:
        thread = threading.Thread(target=lab.http.serve_forever, daemon=True)
        thread.start()
        try:
            report = run("chrome", lab.fps, [], 2, False, 43 if args.resume else 58, args.keep_visible,
                         visible=False, tab=True, site_lab=lab)
        finally:
            lab.http.shutdown()
            thread.join(2)
    results = report.get("sites", {})
    if not results or results["input"].get("intermediate", 1):
        raise SystemExit("未取得有效原画基准")
    if args.resume and not (results.get("paused") and results.get("before", {}).get("intermediate")):
        raise SystemExit("缺少暂停或首段补帧验证")
    for name in (("combined",) if args.resume else ("combined", "rife")):
        data = results.get(name, {})
        if not (data.get("start") and data.get("compact") and data.get("generated")
                and data["motion"].get("intermediate") and data.get("previous")):
            raise SystemExit("请复核 "+name+" 数据及实际浮窗层级")


if __name__ == "__main__":
    main()
