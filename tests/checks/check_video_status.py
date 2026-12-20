"""Opt-in Chrome test. Muted loopback clip, separate profile, only our own output."""
import argparse
from contextlib import nullcontext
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
from tests.checks.video_metrics import VideoMetrics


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


# Use the decoded video clock, including after a loop. Freeze the scenery while
# retaining the original timing marks, disc, subtitle strips and rolling text during the broad motion phase.
SUBTLE_SCRIPT = """
const fps=SOURCE_FPS, layer=document.createElement("canvas");
layer.width=1280; layer.height=720;
layer.style.cssText="position:fixed;inset:0;width:100vw;height:100vh;object-fit:contain";
const ctx=layer.getContext("2d",{alpha:false});
v.style.visibility="hidden"; v.after(layer);
const bullet=document.querySelector("p");
bullet.style.animation="none";
let reset=true, gate=false, first=true, origin=0;
function subtle(_,meta){
  const f=Math.round(meta.mediaTime*fps);
  if(reset){ origin=f; reset=false; }
  const phase=(f-origin+12*fps)%(6*fps);
  if(first){ ctx.drawImage(v,0,0); first=false; }
  // A translated, low-contrast water pattern covers 144/720 of the picture.
  // It stays still for the second three seconds of each six-second cycle.
  if(phase<3*fps){
    const colors=["#316e78","#45828c","#5996a0","#45828c"];
    for(let j=0;j<40;j++){
      ctx.fillStyle=colors[(j-f)&3];
      ctx.fillRect(j*32,444,32,144);
    }
  }
  const x=256+16*(f%48);
  ctx.fillStyle="#265661"; ctx.fillRect(203,316,858,88);
  ctx.save(); ctx.beginPath();
  ctx.rect(38,212,264,26); ctx.rect(40,313,88,88);
  // Freeze only the scrolling labels in the subtle phase. Frame IDs, the
  // moving disc and subtitles continue across both transitions.
  if(phase<3*fps){
    ctx.rect(0,76,1280,53);
    bullet.style.transform="translateX("+(100-(f%(6*fps))*125/(6*fps))+"vw)";
  }
  ctx.rect(0,620,1280,96);
  ctx.moveTo(x+24,360); ctx.arc(x,360,24,0,Math.PI*2);
  ctx.clip(); ctx.drawImage(v,0,0); ctx.restore();
  v.requestVideoFrameCallback(subtle);
}
v.requestVideoFrameCallback(subtle);
"""


class StatusLab(Lab):
    def __init__(self, resume, *, fps=30, subtle=False, compare_engine=None):
        super().__init__(False)
        self.resume = resume
        self.fps = 60 if resume else fps
        self.subtle = subtle
        self.compare_engine = compare_engine
        self.direct = subtle or compare_engine is not None
        if self.fps == 60:
            self.clip = clock_file(self.fps).read_bytes()

    def page(self, i):
        # Add a compositor-driven scrolling comment above the encoded motion.
        page = super().page(i).decode()
        page = page.replace("本地无声测试　1 / 2", "FrameKite　·　无声测试　·　滚动弹幕")
        if self.subtle:
            page = page.replace("v.muted=true;", "v.muted=true;\n" +
                                SUBTLE_SCRIPT.replace("SOURCE_FPS", str(self.fps)))
            # Restart the stress cycle for each engine without seeking the source.
            page = page.replace("if(next) location.replace(next);",
                                "if(Boolean(next)!==gate){ gate=Boolean(next); reset=true; }")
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
        # Scope this to the test pane's own F9 request during construction.
        # F10 belongs to VideoSession and must keep its normal stop behavior.
        selected = qt_video.VideoPane.selected

        def direct_select(pane, visible, persist):
            handle = int(pane.panel.winId())
            register = win.user.RegisterHotKey

            def register_key(hwnd, ident, mods, key):
                if (hwnd, ident, mods, key) == (handle, qt_video.HOTKEY, 0x4003, 0x78):
                    return 0
                return register(hwnd, ident, mods, key)

            with patch.object(win.user, "RegisterHotKey", register_key):
                return selected(pane, visible, persist)

        with tempfile.TemporaryDirectory(dir=LAB, prefix="test-panel-") as folder:
            prefs = Path(folder)
            VideoStore(prefs / "video.json").save("video", AUTO_VIDEO)
            SiteStore(prefs / "video-sites.json").save(self.rules)
            keys = patch.object(qt_video.VideoPane, "selected", direct_select) if self.direct else nullcontext()
            with keys:
                ui = panel.Panel(panel.ProfileStore(prefs / "profiles.json"))
            v = ui.video
            handle = int(ui.winId())
            output = {}
            events = v.event

            def observe(event):
                metrics.observe(event)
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
                if self.direct and v.session:
                    print("events before timeout", metrics.summary().get("before_output"), flush=True)
                raise StopTest("等待超时 "+v.status.text())

            def sample(hwnd, pid, seconds, cycle=None):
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
                result = dict(hz=info.get("motion_full_hz"), **info.get("all", {}))
                if cycle is not None:
                    # Trim the reset poll (250 ms), pipeline delay and transitions.
                    # Keep freezes in the denominator, even when no frames arrive.
                    for i, name in enumerate(("strong", "weak", "strong", "weak")):
                        start = cycle + i*3 + 1.1
                        changes = sum(a[3] is not None and b[3] is not None and abs(a[3]-b[3])>2
                                      for a,b in zip(reader.rows, reader.rows[1:])
                                      if start <= b[1] < start+1.7)
                        result.setdefault(name+"_hz", []).append(round(changes/1.7, 2))
                return result

            try:
                if not ui.video_mode or win.owner(handle) != os.getpid():
                    raise StopTest("测试面板不匹配")
                if not self.direct and not v.registered:
                    raise StopTest("测试面板未取得快捷键")
                ui.setAttribute(Qt.WA_ShowWithoutActivating)
                ui.setWindowState(Qt.WindowMinimized)
                result["input"] = sample(*source.target, 3.0 if self.resume or self.direct else 5.0)
                print("original", result["input"], flush=True)
                cases = [("combined", True)]
                if self.compare_engine is not None:
                    cases = [("old", False), ("new", False)]
                elif not self.resume:
                    cases.append(("rife", False))
                for key, scale in cases:
                    if deadline-time.monotonic() < (15 if self.direct else 14):
                        raise StopTest("时间不足，结束本轮")
                    output.clear()
                    metrics = VideoMetrics(source)
                    cfg = replace(AUTO_VIDEO, browser=source.key, scale=scale, scaler="vsr")
                    if self.compare_engine is not None:
                        cfg = replace(cfg, generator="rife", generate=True, multiple=2, adaptive=False)
                    v.apply(cfg)
                    engine = self.compare_engine(key) if self.compare_engine is not None else nullcontext()
                    with engine, patch.object(qt_video, "VideoSession", locked), patch.object(v, "event", observe):
                        if self.direct:
                            v.toggle(source)
                        elif not win.user.PostMessageW(w.HWND(handle), 0x312, qt_video.HOTKEY, 0x00780003):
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
                        cycle = None
                        if self.direct:
                            cycle = time.monotonic()
                            if self.subtle:
                                self.index = 1-self.index
                            pump(lambda: time.monotonic()-cycle >= 1, 1.6)
                        motion = sample(hwnd, pid, 12 if self.direct else 8, cycle if self.subtle else None)
                        stats = metrics.summary(warmup=1 if self.direct else 0)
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
                        from framekite.video.video_rife import CORE
                        data["video_component"] = CORE
                        data["metrics"] = stats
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


def main(*, compare_engine=None):
    """Optional trusted in-process hook compare_engine(key) returns a context manager."""
    parser = argparse.ArgumentParser()
    parser.add_argument("--foreground", action="store_true", required=True)
    parser.add_argument("--keep-visible", action="store_true")
    parser.add_argument("--resume", action="store_true", help="30 FPS, pause 7 seconds, then 60 FPS")
    parser.add_argument("--fps", type=int, choices=(30, 60), help="source clip FPS (default 30)")
    parser.add_argument("--subtle", action="store_true", help="alternate broad and small motion every 3 s")
    parser.add_argument("--compare", action="store_true", help="old/new RIFE 2x via an in-process hook")
    args = parser.parse_args()
    if args.resume and (args.subtle or args.compare or args.fps == 30):
        parser.error("--resume uses a fixed 60 FPS clip and its own scenario")
    if args.compare and not callable(compare_engine):
        parser.error("--compare requires a caller-supplied compare_engine context manager factory")
    preflight(replace(AUTO_VIDEO, scale=not args.compare, scaler="vsr"))
    lab = StatusLab(args.resume, fps=args.fps or 30, subtle=args.subtle,
                    compare_engine=compare_engine if args.compare else None)
    with lab.http:
        thread = threading.Thread(target=lab.http.serve_forever, daemon=True)
        thread.start()
        try:
            limit = 50 if lab.direct else (43 if args.resume else 58)
            report = run("chrome", lab.fps, [], 2, False, limit, args.keep_visible,
                         visible=False, tab=True, site_lab=lab)
        finally:
            lab.http.shutdown()
            thread.join(2)
    results = report.get("sites", {})
    if not results or results["input"].get("intermediate", 1):
        raise SystemExit("未取得有效原画基准")
    if args.resume and not (results.get("paused") and results.get("before", {}).get("intermediate")):
        raise SystemExit("缺少暂停或首段补帧验证")
    expected = ("old", "new") if args.compare else (("combined",) if args.resume else ("combined", "rife"))
    for name in expected:
        data = results.get(name, {})
        if args.compare and data.get("metrics", {}).get("seconds", 0) < 11:
            raise SystemExit("统计时长不足 "+name)
        if name == "old":
            continue  # Missing interpolation is a valid baseline finding.
        if not (data.get("start") and data.get("compact") and data.get("generated")
                and data["motion"].get("intermediate") and data.get("previous")):
            raise SystemExit("请复核 "+name+" 数据及实际浮窗层级")


if __name__ == "__main__":
    main()
