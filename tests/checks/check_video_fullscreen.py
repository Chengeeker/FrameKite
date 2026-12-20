"""Opt-in, muted Chrome test. No desktop capture, global input or remote debugging."""
import argparse
from contextlib import ExitStack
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
from framekite.video.video_sites import Match
from tests.checks.check_browser_video import LAB, Readback, StopTest, limits, np, probe, run, visible_browser
from tests.checks.check_video_status import StatusLab, indicator_visible


# A different color on return distinguishes the new webpage from the last
# fullscreen image. Keep it static to avoid an extra browser composition per frame.
CUES = """
<style>
#cue{position:absolute;left:84%;top:31%;height:38%;width:1.7%;background:#073bfa}
#cue.back{background:#ffc400}
#stream{position:absolute;inset:2% 0 auto;height:4%;overflow:hidden;background:#102739}
#stream b{position:absolute;left:5%;top:0;height:100%;width:24%;display:flex;align-items:center;
  box-sizing:border-box;padding-left:3%;white-space:nowrap;color:white;will-change:transform;
  font:700 min(1.35vw,2.4vh) 'Microsoft YaHei UI';animation:drift 2.25s linear infinite alternate}
#stream b::before{content:"";position:absolute;left:0;top:8%;width:7%;height:84%;background:#0ceaff}
@keyframes drift{to{transform:translateX(260%)}}
</style>
<div id="cue"></div>
"""
STREAM = '<div id="stream"><b>向前看 · 独立滚动弹幕 123</b></div>'


def center(mask, minimum):
    hits = np.flatnonzero(mask)
    return float(hits.mean())+.5 if len(hits) >= minimum else None


def positions(video, comment):
    """Inspect only the midline and the independently scrolling cyan marker."""
    b,g,r,_ = np.frombuffer(video, np.uint8).reshape(-1,4).T
    w = len(r)
    x = center((r>175)&(g<125)&(b<190)&(b>45), w*.025)
    tail = slice(round(.83*w),round(.97*w))
    blue = (b[tail]>220)&(g[tail]<100)&(r[tail]<60)
    gold = (r[tail]>224)&(g[tail]>150)&(g[tail]<225)&(b[tail]<45)
    cue = center(gold, w*.007)
    back = cue is not None
    if not back:
        cue = center(blue, w*.007)
    b,g,r,_ = np.frombuffer(comment, np.uint8).reshape(-1,4).T
    label = center((b>220)&(g>195)&(r<60), w*.007)
    return back, cue, x*1280/w if x is not None else None, label


def motion(rows, key, start, end, threshold=1):
    stamps, last = [start], None
    seen = 0
    for row in rows:
        value = row[key]
        if not start <= row[0] <= end or value is None:
            continue
        seen += 1
        if last is not None and abs(value-last)>threshold:
            stamps.append(row[0])
        last = value
    duration = max(.001, end-start)
    return dict(samples=seen, hz=round((len(stamps)-1)/duration, 2),
                longest_hold_ms=round(1000*max(b-a for a,b in zip(stamps,stamps[1:]+[end]))))


def recovery(rows, since):
    """Arrival times include reader reopening and are not physical display latency."""
    prior = [t for t,back,x,*_ in rows if t<since and not back and x is not None]
    after = [(t,dot) for t,back,cue,dot,*_ in rows if t>=since and back and cue is not None]
    def ms(stamp):
        return round((stamp-since)*1000) if stamp is not None else None
    first = after[0][0] if after else None
    # Only movement of the disc encoded in the video proves playback resumed.
    dots = [(t,x) for t,x in after if x is not None]
    moving = next((t for t,x in dots if abs(x-dots[0][1])>2), None)
    return dict(first_back_ms=ms(first), moving_ms=ms(moving),
                transition_gap_ms=round((first-prior[-1])*1000) if prior and first else None)


def overlay_state(source, active):
    """Classify the known overlays without reading another window's contents."""
    try:
        rect = regions.bounds(source.hwnd)
        restored = (rect[2]-rect[0], rect[3]-rect[1]) == source.geometry[2:4]
        state, visible = "gone", {}
        for hwnd,pid in {(e["output"],e["worker"]) for e in active if e["source"]==source.target}:
            if not regions.is_output(hwnd,pid,True):
                continue
            if regions.cloaked(hwnd):
                state = "cloaked"
            elif not win.user.IsWindowVisible(hwnd) or win.user.IsIconic(hwnd):
                state = "hidden"
            else:
                a,b,x,y = out = regions.bounds(hwnd)
                if x<=rect[0] or y<=rect[1] or a>=rect[2] or b>=rect[3]:
                    state = "offscreen"
                else:
                    visible[hwnd] = "aligned" if all(abs(m-n)<=2 for m,n in zip(rect,out)) else "mismatch"
        if not visible:
            return state, restored
        # GetWindow was typed by indicator_visible during the fullscreen stage.
        cursor = source.hwnd
        for _ in range(256):
            cursor = win.user.GetWindow(cursor, 3)  # GW_HWNDPREV
            if not cursor:
                return "below", restored
            if cursor in visible:
                return visible[cursor], restored
    except (RuntimeError,OSError):
        pass
    return "unknown", False


def visibility(samples, start, end, ack, browser_move, output_move):
    """Time spent on top is an upper bound on visible waiting, not a proven freeze."""
    shown = ("aligned","mismatch")
    hidden = ("cloaked","hidden","below","gone","offscreen")
    def first(states, restored=False):
        return next((round((t-start)*1000) for t,state,back in samples
                     if state in states and (not restored or (back and t>=start+ack/1000))), None)
    durations = {}
    longest = run = wait = longest_wait = max_poll = 0
    for (t,state,_), (until,*_) in zip(samples, samples[1:]+[(end,)]):
        dt = until-t
        max_poll = max(max_poll,dt)
        durations[state] = durations.get(state,0)+dt
        run = run+dt if state=="mismatch" else 0
        longest = max(longest,run)
        if browser_move is not None and state in shown:
            a = max(t,start+browser_move/1000)
            b = min(until,start+output_move/1000) if output_move is not None else until
            wait += max(0,b-a)
            longest_wait = max(longest_wait,wait)
        else:
            wait = 0
    return dict(samples=len(samples), max_poll_ms=round(1000*max_poll),
                first_hidden_ms=first(hidden), first_cloaked_ms=first(("cloaked",)),
                first_restored_visible_ms=first(("aligned",),True),
                longest_mismatch_ms=round(1000*longest),
                covered_wait_bound_ms=round(1000*longest_wait) if browser_move is not None else None,
                states_ms={k:round(v*1000) for k,v in durations.items()})


class Strips:
    """Follow only the pinned test browser or its verified output across resizes."""
    def __init__(self, source, active, browser=None):
        self.source, self.active, self.browser = source, active, browser
        self.rows, self.size, self.box = [], None, None
        self.stop = threading.Event()
        self.reopens = 0
        self.error = ""

    def __enter__(self):
        self.thread = threading.Thread(target=self._run, daemon=True)
        self.thread.start()
        return self

    def __exit__(self, *_):
        self.stop.set()
        self.thread.join(3)
        if self.thread.is_alive():
            raise StopTest("测试条读取未停止")

    def target(self):
        if self.browser is None:
            return self.source.target
        if self.active:
            event = self.active[-1]
            hwnd, pid = event["output"], event["worker"]
            if event["source"] == self.source.target and regions.is_output(hwnd, pid, True):
                return hwnd, pid

    def _run(self):
        while not self.stop.wait(.01) and self.source.still_selected():
            target = self.target()
            if not target:
                continue
            try:
                self._capture(target)
            except RuntimeError as exc:
                if "尺寸或 PID 已改变" not in str(exc) and self.target() == target:
                    self.error = str(exc)
                    return
            except Exception as exc:
                self.error = str(exc)
                return
            self.reopens += 1

    def _capture(self, target):
        # The output may be cropped by SetWindowRgn. Locate the video from
        # the browser's green border, even if the outer HWND size never changed.
        box = None
        def areas(w, h):
            spans = [(0,h//2,w,1),(w//2,0,1,h)]
            if box:
                l,t,width,height = box
                spans += [(l,t+round(height*f),width,1) for f in (.5,.04)]
            return spans

        capture = probe.Capture(*target, areas)
        try:
            self.size = capture.w, capture.h
            while not self.stop.wait(.001) and self.source.still_selected() and self.target()==target:
                sample = capture.next()
                if not sample:
                    continue
                now = time.monotonic()
                data = sample[1]
                if self.browser is None:
                    x,y = map(limits,data[:2])
                    if not x or not y or abs((x[1]-x[0])/(y[1]-y[0])-16/9)>.035:
                        continue
                    new = (x[0], y[0], x[1]-x[0], y[1]-y[0])
                else:
                    if self.browser.size != self.size or regions.cloaked(target[0]):
                        continue
                    new = self.browser.box
                if not new or new[0]+new[2]>capture.w or new[1]+new[3]>capture.h:
                    continue
                if box != new:
                    box = self.box = new
                    capture.set_areas(areas)
                    continue
                self.rows.append((now, *positions(*data[2:])))
        finally:
            capture.close()


class FullscreenLab(StatusLab):
    def __init__(self, immediate=False, canvas=False, *, maximized=False, danmaku=False, pause_exit=False):
        super().__init__(False)
        self.immediate = immediate
        self.canvas = canvas
        self.maximized, self.danmaku = maximized, danmaku
        self.pause_exit = pause_exit
        self.trace = maximized or danmaku or pause_exit

    def page(self, i):
        # The same marker as check_video_clip, to find the video inside browser chrome.
        page = super().page(i).decode().replace("</style>", """
body{height:100vh;display:grid;place-items:center}
main{position:relative;width:min(100vw,177.7777778vh);aspect-ratio:16/9;overflow:hidden}
main::after{content:"";position:absolute;inset:0;border:6px solid #18d886;pointer-events:none}
video{display:block;width:100%;height:100%}
</style>""")
        page = page.replace("<video ", "<main><video ").replace("</video>", "</video></main>")
        leave = "if(next && document.fullscreenElement) await document.exitFullscreen();"
        if self.trace:
            page = page.replace("</main>", CUES + (STREAM if self.danmaku else "") + "</main>")
            page = page.replace("<p>", "<p hidden>")
            leave = """if(next && document.fullscreenElement){
  await document.exitFullscreen();
  document.querySelector("#cue").classList.add("back");
  await fetch(location.pathname+"?returned");
}"""
        if self.pause_exit:
            # A paused video can keep delivering CSS updates without any new
            # video content. The original browser must stay usable throughout.
            leave = leave.replace("await document.exitFullscreen();",
                                  "v.pause(); await document.exitFullscreen();")
            leave = leave.replace('await fetch(location.pathname+"?returned");',
                                  'setTimeout(()=>v.play(),6000); await fetch(location.pathname+"?returned");')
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
setInterval(async()=>{""").replace("if(next) location.replace(next);",leave).encode()

    def check(self, source, child, deadline):
        from framekite.ui import panel, qt_video
        from PySide6.QtCore import Qt
        app = panel.QApplication.instance() or panel.QApplication([])
        app.setQuitOnLastWindowClosed(False)
        panel.style_app(app)
        cfg = replace(AUTO_VIDEO, browser="chrome", scale=not self.trace, scaler="vsr")
        result = {}
        active = []
        changes = []
        session = None
        stopping = False
        sight, resumed = None, []
        zoomed = win.user.IsZoomed
        zoomed.argtypes = (w.HWND,)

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
                if sight is not None:
                    sight.append((time.monotonic(), *overlay_state(source,active)))
                if self.trace and not stopping and (browser.error or enhanced.error):
                    raise StopTest(browser.error or enhanced.error)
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
                if sight is not None:
                    resumed.append(time.monotonic())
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
            previous = v.last
            def ready():
                if not active or not v.connected or not v.reading or not v.reading.measured:
                    return False
                if self.trace:
                    if v.last is previous or not browser.box or enhanced.box != browser.box:
                        return False
                    if v.site != Match("both", "网站规则", True):
                        raise StopTest("未命中本轮专用页面的自动规则")
                elif len(active) <= count:
                    return False
                event = active[-1]
                if event["source"] != source.target or event["protection"] != "both":
                    raise StopTest("浏览器或弹幕规则不符")
                output = event["output"]
                if not regions.is_output(output, event["worker"], True) or regions.cloaked(output):
                    return False
                cur = own_window()
                if self.maximized and not full:
                    if not zoomed(cur.hwnd) or cur.geometry[:2] != source.geometry[:2]:
                        return False
                elif cur.fullscreen != full or (not full and cur.geometry[:2] != source.geometry[:2]):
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
            details = {}
            if self.trace:
                start = time.monotonic()
                end = start+3.4
                poll(lambda: time.monotonic() >= end, 4)
                raw, rendered = list(browser.rows), list(enhanced.rows)
                dots = [x for t,_,_,x,_ in rendered if start<=t<end and x is not None]
                middle = sum(abs((x+8)%16-8)>3 for x in dots)
                details["input_motion"] = motion(raw,3,start,end,2)
                details["output_motion"] = motion(rendered,3,start,end,2)
                hz = details["output_motion"]["hz"]
                size = enhanced.size
                details["custom_rule"] = v.site.custom
                details["video_bounds"] = browser.box
                if self.danmaku:
                    top = browser.box[1]+.06*browser.box[3]
                    region = regions.read_region(output)
                    cropped = bool(region and region[1]>=top)
                    details.update(comment_end=round(top), protected_end=round(size[1]*.22),
                                   output_region=region, exposed=cropped,
                                   browser_comment=motion(raw,4,start,end),
                                   output_comment=motion(rendered,4,start,end))
                    if top > size[1]*.22 or not details["browser_comment"]["hz"]:
                        raise StopTest("弹幕条超出顶部保护区或未检测到移动")
            else:
                reader = Readback(output, worker, cur)
                try:
                    end = time.monotonic()+3.4
                    poll(lambda: time.monotonic() >= end or reader.error, 4)
                    if reader.error:
                        raise StopTest(reader.error)
                finally:
                    reader.close()
                report, _ = reader.report(SimpleNamespace(events=[]), 30)
                size = reader.size
                middle = report.get("all", {}).get("intermediate", 0)
                hz = report.get("motion_full_hz")
            poll(ready, 1)
            data = dict(frame=cur.geometry[2:4], output=size,
                        seconds_to_ready=round(observed, 2), same_worker=worker == active[0]["worker"],
                        source=v.last["source"], fps=v.last["fps"], rtx=v.last["enhancing"],
                        generated=v.last["generated"]-before["generated"],
                        shown=v.last["shown"]-before["shown"], motion_hz=hz,
                        intermediate=middle, hud=True, **details)
            print(name, data, flush=True)
            result[name] = data
            if (not data["intermediate"] or min(data["generated"], data["shown"]) <= 0
                    or data["frame"] != data["output"]):
                raise StopTest("未确认中间帧或输出尺寸不符")

        if own_window().fullscreen:
            raise StopTest("测试需要从普通窗口开始")
        if self.maximized:
            post(0x0112, 0xF030, 0)  # WM_SYSCOMMAND, SC_MAXIMIZE, only our window
            until = min(deadline,time.monotonic()+3)
            while not zoomed(own_window().hwnd):
                if time.monotonic() >= until:
                    raise StopTest("临时浏览器未能最大化")
                time.sleep(.04)
            time.sleep(.5)
            source = own_window()
        with tempfile.TemporaryDirectory(dir=LAB, prefix="test-panel-") as folder:
            prefs = Path(folder)
            VideoStore(prefs/"video.json").save("video", cfg)
            SiteStore(prefs/"video-sites.json").save(self.rules)
            with ExitStack() as setup:
                if self.trace:
                    register = win.user.RegisterHotKey
                    def local(hwnd, key, mods, vk):
                        if (key,mods,vk) == (qt_video.HOTKEY,0x4003,0x78):
                            return 0
                        return register(hwnd,key,mods,vk)
                    setup.enter_context(patch.object(win.user,"RegisterHotKey",local))
                ui = panel.Panel(panel.ProfileStore(prefs/"profiles.json"))
            v = ui.video
            dispatch = v.event
            try:
                ui.setAttribute(Qt.WA_ShowWithoutActivating)
                ui.setWindowState(Qt.WindowMinimized)
                handle = int(ui.winId())
                if not ui.video_mode or (not v.registered and not self.trace) or win.owner(handle) != os.getpid():
                    raise StopTest("测试面板未取得快捷键")
                with ExitStack() as stack:
                    stack.enter_context(patch.object(qt_video, "VideoSession", locked))
                    stack.enter_context(patch.object(v, "event", observe))
                    if self.trace:
                        browser = stack.enter_context(Strips(source,active))
                        enhanced = stack.enter_context(Strips(source,active,browser))
                    started = time.monotonic()
                    if self.trace:
                        v.toggle(source)
                    elif not win.user.PostMessageW(w.HWND(handle), 0x312, qt_video.HOTKEY, 0x00780003):
                        raise StopTest("面板启动消息失败")
                    if self.immediate:
                        poll(lambda: session is not None, 2)
                        if active or (not self.maximized and (session.requested.fullscreen or own_window().fullscreen)):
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
                    if self.trace and not html:
                        raise StopTest("未收到网页全屏确认")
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
                    if self.trace:
                        if any(not r.rows or not any(not row[1] and row[2] is not None
                                   for row in r.rows[-25:]) for r in (browser, enhanced)):
                            raise StopTest("全屏内未读到退回标记的初始位置")
                        opens = [browser.reopens, enhanced.reopens]
                    started = time.monotonic()
                    if self.trace:
                        sight = [(started, *overlay_state(source,active))]
                    if html:
                        self.requested.discard((0, "html"))
                        self.index = 1
                    else:
                        f11()
                    if self.trace:
                        poll(lambda: (0, "html") in self.requested, 3)
                        ack = round(1000*(time.monotonic()-started))
                    if self.pause_exit:
                        poll(lambda: time.monotonic() - started >= ack/1000 + 5.2, 6)
                        idle = [state for t,state,_ in sight if .9 < t-started-ack/1000 < 5.1]
                        hidden = sum(state in ("hidden","cloaked","below","gone","offscreen") for state in idle)
                        print("idle", hidden, "of", len(idle), flush=True)
                    try:
                        stage("restored", False, started)
                    finally:
                        if self.trace:
                            back = dict(page_ack_ms=ack)
                            for key, reader, base in (("browser",browser,opens[0]),("output",enhanced,opens[1])):
                                back[key] = dict(recovery(list(reader.rows),started), reopens=reader.reopens-base)
                            for key in ("first_back_ms","moving_ms"):
                                if all(back[name][key] is not None for name in ("browser","output")):
                                    back["output_minus_browser_"+key] = back["output"][key]-back["browser"][key]
                            back["visibility"] = visibility(sight,started,time.monotonic(),ack,
                                back["browser"]["moving_ms"],back["output"]["moving_ms"])
                            back["visibility"]["first_active_ms"] = (
                                round((resumed[0]-started)*1000) if resumed else None)
                            if self.pause_exit:
                                back.update(pause_ms=6000, idle_samples=len(idle), idle_uncovered=hidden)
                            sight = None
                            print("exit", back, flush=True)
                            result["exit"] = back
                    if self.trace:
                        if self.pause_exit and (not idle or len(idle)!=hidden or back["browser"]["moving_ms"] is None
                                                or back["browser"]["moving_ms"] < 5500):
                            raise StopTest("暂停时有输出层遮挡或未观察到完整暂停")
                        back["same_outer"] = result["restored"]["frame"] == result["fullscreen"]["frame"]
                        if any(back[key]["moving_ms"] is None for key in ("browser","output")):
                            raise StopTest("退回后未测到新画面与标记移动")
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
    parser.add_argument("--maximized", action="store_true", help="maximize the isolated browser before testing")
    parser.add_argument("--danmaku", action="store_true", help="measure independent scrolling comments")
    parser.add_argument("--pause-exit", action="store_true", help="exit fullscreen paused, resume after 6 seconds")
    args = parser.parse_args()
    preflight(replace(AUTO_VIDEO, scale=not (args.maximized or args.danmaku or args.pause_exit), scaler="vsr"))
    lab = FullscreenLab(args.immediate, args.canvas, maximized=args.maximized, danmaku=args.danmaku,
                        pause_exit=args.pause_exit)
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
