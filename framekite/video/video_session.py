"""One foreground browser window for one session. Never uses the game or its settings."""
import queue
import threading
import time
from dataclasses import replace

from framekite.video import browser_target
from framekite.game import genshin_mfg as engine
from framekite.engines import lossless_session as ls
from framekite.engines import magpie_runtime as mp
from framekite.video import video_regions as regions
from framekite.video import video_rife
from framekite import windows_api as win
from framekite.video.video_profiles import MAGPIE, GENERATION, SCALING
from framekite.video.video_sites import classify
from framekite.video.video_status import VideoProgress

NO_RTX="外置 RTX 增强未生效。浏览器可能已调用驱动，请检查 NVIDIA App 视频设置，或改用小窗超分。"


def preflight(config):
    config.validate()
    if not config.active:
        raise ValueError("先开启补帧或超分。")
    engine.ensure_engine_available()
    mp.idle()
    if config.video_core:
        video_rife.verify()
    elif config.magpie:
        mp.check()
    else:
        ls.core.verify()
        ls.core.ensure_no_client()
        config.lossless_options().args()


_REOPEN = object()
_STALLED = object()


def window_mode(config, browser):
    """None means the chosen combination can run at the current size."""
    width, height = browser.geometry[:2]
    if config.vsr and width*height < 640*300:
        return "larger"
    if config.enlarge and (width >= browser.display[0] or height >= browser.display[1]):
        return "window"
    if config.generate and not config.rife and not config.enlarge and not browser.fullscreen:
        return "fullscreen"
    return None


def check_selection(browser):
    if not browser.still_selected():
        raise RuntimeError("已切换窗口，请在播放窗口重新开始。")


def prepare_window(config, browser):
    check_selection(browser)
    mode = window_mode(config, browser)
    if not mode:
        return
    if mode == "larger":
        raise RuntimeError("RTX 视频增强需要较大画面，请把播放窗口放大至 640 × 360 以上。")
    if mode == "window":
        raise RuntimeError("当前已占满屏幕。请用较小的独立播放窗口放大，或关闭超分只补帧。")
    raise RuntimeError("LSFG 单独补帧请先全屏播放。小窗可改用 RIFE，或开启小黄鸭超分。")


class OutputGuard:
    """A reporting worker can still have a frozen fullscreen surface on top."""
    def __init__(self):
        self.shown = 0
        self.changed = self.misaligned = None

    def report(self, event, now):
        count = event.get("shown", 0)
        if count > self.shown:
            self.changed = now
        self.shown = count

    def stuck(self, covering, aligned, now):
        # Never time out a paused browser which is already showing through.
        if not covering:
            self.changed = self.misaligned = None
            return False
        if self.changed is None:
            self.changed = now
        if aligned:
            self.misaligned = None
        elif self.misaligned is None:
            self.misaligned = now
        # A frame may arrive while a resize is being observed. Allow two
        # geometry polls, and about three 360 ms reports for a stalled swap chain.
        return (self.misaligned is not None and now - self.misaligned >= .28
                or now - self.changed >= 1.15)


class Resize:
    """A RIFE worker can rebuild its capture pool and swap chain in place."""
    def __init__(self, browser, now):
        self.size = browser.geometry[2:4]
        self.since = now
        self.base = None

    def fresh(self, event, now):
        # Counts are cumulative across sizes. Neither old reports nor the first
        # report for a new surface establish that it has presented new frames.
        size = (event.get("width"), event.get("height"))
        if size != self.size:
            self.base = None
            return False
        counts = (event.get("shown", 0), event.get("inserted", event.get("generated", 0)))
        if self.base is None or any(x < y for x,y in zip(counts, self.base)):
            self.base = counts
        return now-self.since >= .20 and all(x > y for x,y in zip(counts, self.base))


def open_worker(config,browser):
    if config.video_core:
        return video_rife.Worker(browser,config)
    if config.magpie:
        return mp.Worker(browser.target,MAGPIE[config.scaler],video=True)
    return ls.start(browser.target,config.lossless_options(),video=True)


class VideoSession:
    def __init__(self,config,requested=None,*,rules=None):
        self.config=config.validate()
        self.rules=dict(rules or {})
        self.site=None
        self.requested=requested
        self.events=queue.SimpleQueue()
        self.cancel=threading.Event()
        self.thread=threading.Thread(target=self._work,daemon=True,name="Browser video")
        self.last_problem=""

    def start(self):
        self.thread.start()

    def _stop(self):
        if win.stop_requested():
            self.cancel.set()
        return self.cancel.is_set()

    def _emit(self,kind,**data):
        self.events.put(dict(type=kind,**data))

    def _work(self):
        error=""
        reason="视频增强已停止"
        hotkey=False
        try:
            hotkey=win.user.RegisterHotKey(None,41,0x4003,0x79)
            if not hotkey:
                raise RuntimeError("Ctrl + Alt + F10 已被占用，请先停止其他增强会话。")
            preflight(self.config)
            if self._stop():
                return
            self._emit("waiting")
            browser=browser_target.wait_selected(self._stop,only=self.config.browser,requested=self.requested)
            if not browser or self._stop():
                return
            self._emit("connecting",name=browser.name,hwnd=browser.hwnd)
            check_selection(browser)
            if self.config.follow_site:
                from framekite.video.browser_address import selected_host
                match=classify(selected_host(browser),self.rules)
                if self._stop():
                    return
                # Never let UIA's launch time turn a tab change into a retarget.
                check_selection(browser)
                self.config=replace(self.config,protection=match.protection)
                self.site=match
            reason=self._run_window(browser)
        except (OSError,ValueError,RuntimeError,TimeoutError) as exc:
            error=str(exc)
        except Exception as exc:
            self.last_problem=repr(exc)
            error="视频处理失败，请重试或改用另一引擎。"
        finally:
            if hotkey:
                win.user.UnregisterHotKey(None,41)
            self._emit("done",error=error,reason=reason)

    def _resizing(self, browser, mode="resize"):
        self._emit("resizing", name=browser.name, hwnd=browser.hwnd, mode=mode)

    def _wait_size(self, source):
        # No output or capture is running here. Poll only the pinned window.
        if source.caption is None:
            return None
        candidate = mode = None
        since = 0
        while not self._stop():
            if not source.still_selected():
                return None
            geometry = win.window_geometry(*source.target)
            if geometry and geometry[0] >= 320 and geometry[1] >= 180:
                current = replace(source, geometry=geometry, display=win.bounds(source.hwnd, None, True)[1])
                wait = window_mode(self.config, current)
                if current != candidate:
                    candidate, since = current, time.monotonic()
                elif not wait and time.monotonic() - since >= .24:
                    # Verify process, class, path, caption and dimensions once more.
                    verified = browser_target.foreground(only=source.key)
                    if not source.same_page(verified):
                        return None
                    if verified == current:
                        return verified
            else:
                candidate, wait = None, "larger"
            if mode != (wait or "resize"):
                mode = wait or "resize"
                self._resizing(source, mode)
            self.cancel.wait(.055)
        return None

    def _run_window(self, browser):
        wait = window_mode(self.config, browser)
        last_recovery = None
        while not self._stop():
            if wait:
                browser = self._wait_size(browser)
                if self._stop():
                    break
                if not browser:
                    return "播放窗口或网页已切换，增强已停止"
                prepare_window(self.config, browser)
            with open_worker(self.config,browser) as worker:
                result = self._watch(browser,worker)
                if result is _REOPEN and not self.config.video_core and not self.config.magpie:
                    regions.withdraw_lossless(browser, worker)
            if result is _STALLED:
                # Retry a failed output once, never keep reopening an unusable one.
                now = time.monotonic()
                if last_recovery is not None and now-last_recovery < 15:
                    raise RuntimeError("画面未能恢复，已回到浏览器原画。请重新开启增强。")
                last_recovery = now
                result = _REOPEN
            if result is not _REOPEN:
                return result
            # Always finish closing the previous worker before opening another.
            wait = True
        return "视频增强已停止"

    def _watch(self,browser,worker):
        cfg=self.config
        name=GENERATION[cfg.generator].label if cfg.generate else SCALING[cfg.scaler].label
        deadline=time.monotonic()+(24 if cfg.video_core else 16)
        announced=None
        started=False
        hidden_since=None
        ready=False
        next_poll=0.
        resize=None
        last_report=None
        current=browser.geometry
        progress=VideoProgress()
        surface=OutputGuard()
        guard=browser_target.FocusGuard(browser,worker.pid)
        while not self._stop():
            focus=guard.state()
            if focus=="pending":
                self.cancel.wait(.008)
                continue
            if focus!="active":
                if focus=="changed":
                    return "网页标题变化，增强已停止"
                if focus=="handoff":
                    return "输出窗口未释放焦点，增强已停止"
                return "已离开播放窗口，增强已停止"
            now=time.monotonic()
            # A resize may stop an RTX-only worker before its next status report.
            # Check size before interpreting process closure as a playback failure.
            try:
                events=() if cfg.magpie else tuple(worker.drain())
            except RuntimeError:
                # LSFG reports its own output teardown as an error.
                latest=win.window_geometry(*browser.target)
                if not cfg.video_core and latest and latest[:4]!=browser.geometry[:4]:
                    self._resizing(browser)
                    return _REOPEN
                raise
            exited=worker.process.poll() is not None
            if now>=next_poll or events or exited:
                current=win.window_geometry(*browser.target)
            if current and current!=browser.geometry:
                if browser.caption is None:
                    return "无法确认原网页，增强已停止"
                browser=replace(browser,geometry=current,display=win.bounds(browser.hwnd,None,True)[1])
                mode=window_mode(cfg,browser)
                if resize is None or mode:
                    self._resizing(browser,mode or "resize")
                if not cfg.rife or mode or current[0]<320 or current[1]<180:
                    return _REOPEN
                resize=Resize(browser,now)
                announced=hidden_since=None
                ready=False
                progress=VideoProgress()
                deadline=now+24
                next_poll=now
            if not cfg.magpie:
                for event in events:
                    if event["type"]=="error":
                        if resize is not None:
                            return _REOPEN
                        self.last_problem=event.get("message","")
                        if cfg.vsr and event.get("vsrUnavailable"):
                            raise RuntimeError(NO_RTX)
                        if not cfg.generate:
                            raise RuntimeError("RTX 视频增强未能启动。请确认驱动设置，或试用小窗放大。")
                        raise RuntimeError("RIFE 初始化失败。请确认显卡驱动和组件完整，或改用 LSFG 4。")
                    if event["type"]=="active":
                        ready=True
                    if event["type"]=="closed":
                        if browser.still_selected() and not self._stop():
                            raise RuntimeError(f"{name} 已停止。请确认浏览器仍在全屏播放。")
                        return "播放窗口已关闭或切换"
                    if event["type"]=="paused":
                        ready=False
                        announced=None
                        self._emit("paused")
                    if event["type"]=="rates":
                        last_report=now
                        if cfg.video_core:
                            surface.report(event,now)
                        if event.get("protection","none")!=cfg.bands:
                            raise RuntimeError("文字保护未按所选方式生效，请重新启动。")
                        if resize is not None and not resize.fresh(event,now):
                            ready=False
                            continue
                        progress.update(event,now)
                        if progress.confirming(cfg,now):
                            ready=True
                        self.events.put(event)
                        if cfg.vsr and not cfg.rife and event.get("vsrUnavailable") and not event.get("enhancing"):
                            raise RuntimeError(NO_RTX)
                if exited:
                    if self._stop() or not browser.still_selected():
                        return "已离开播放窗口"
                    latest=win.window_geometry(*browser.target)
                    if resize is not None or (latest and latest[:4]!=browser.geometry[:4]):
                        return _REOPEN
                    raise RuntimeError(f"{name} 提前结束。请确认视频在播放，且没有重复启动增强程序。")
            if now>=next_poll:
                next_poll=now+.14
                if not current:
                    self._resizing(browser)
                    return _REOPEN
                if cfg.magpie:
                    hwnd=worker.output()
                    ready=bool(hwnd)
                else:
                    # Check the real private output even if Resize.fresh is waiting
                    # for a second report or no new interpolation has arrived.
                    inspect = ready or cfg.video_core
                    hwnd=regions.find_output(worker.pid,cfg.video_core) if inspect else None
                # A live DirectML worker can deliberately cloak its output for a pause,
                # a cadence change or a model rebuild. Only the initial wait is bounded
                # by the connection timeout. A dead worker must still time out.
                if started and cfg.video_core and last_report is not None and now-last_report>10:
                    worker.stalled=True
                    raise RuntimeError("视频引擎已停止回报，请重新启动增强。")
                covering=bool(hwnd and not regions.cloaked(hwnd))
                visible=covering and ready
                aligned=not (cfg.video_core and covering) or regions.aligned(browser.hwnd,hwnd)
                visible=visible and aligned
                if cfg.video_core and surface.stuck(covering,aligned,now):
                    worker.stalled=True
                    self._resizing(browser)
                    return _STALLED
                if visible and cfg.video_core:
                    visible=progress.pending(cfg,now) is None and (
                        bool(announced) or progress.confirming(cfg,now))
                if resize is not None:
                    # Never accept the old top-left rectangle. RIFE normally follows
                    # WGC in place. Reopen only if its geometry fails to converge.
                    if not visible:
                        if now-resize.since>5 and (resize.base is None or
                                (ready and progress.pending(cfg,now) is None)):
                            return _REOPEN
                        if now>deadline and not started:
                            raise RuntimeError("切换尺寸后未收到新画面，请确认视频正在播放。")
                        self.cancel.wait(.025)
                        continue
                    resize=None
                if visible:
                    hidden_since=None
                    region=None
                    if cfg.rife and cfg.bands=="both" and hwnd!=announced:
                        # The opening belongs to the RIFE window. Never alter the browser.
                        try:
                            region=regions.live_top(hwnd, worker.pid, browser.geometry[2:4])
                        except RuntimeError:
                            # The browser can resize again between sampling its bounds
                            # and reading the worker's region. Re-evaluate that change.
                            if win.window_geometry(*browser.target)==browser.geometry:
                                raise
                            next_poll=now
                            self.cancel.wait(.025)
                            continue
                    elif cfg.bands!="none" and not cfg.rife:
                        region=regions.apply(browser,hwnd,worker.pid,False,cfg.bands)
                    if hwnd!=announced:
                        self._emit("active",name=browser.name,source=browser.target,output=hwnd,
                                   worker=worker.pid,engine=name,region=region,protection=cfg.bands,
                                   model=progress.data.get("model",""),
                                   vsr_failed=bool(cfg.vsr and not progress.data.get("enhancing")))
                        announced=hwnd
                        started=True
                    deadline=now+5
                elif started and cfg.video_core:
                    if hidden_since is None:
                        hidden_since=now
                    if announced and now-hidden_since>=.65:
                        self._emit("paused")
                        announced=None
                        # Never resume on an old total, even if DWM uncovers the HWND.
                        progress.presented=progress.generated=None
                elif announced and now>deadline-4:
                    self._emit("paused")
                    announced=None
                elif now>deadline:
                    if cfg.rife and progress.data.get("state")=="Bypass":
                        raise RuntimeError("输入已接近显示器刷新率，当前未补帧。可尝试减少网页动画后重新启动。")
                    if cfg.rife and progress.data and not ready:
                        raise RuntimeError("未检测到有效的生成帧。请播放有运动的普通视频，或换用 LSFG 4。")
                    raise RuntimeError(f"没有收到 {name} 的输出。请检查视频窗口后重试。")
            self.cancel.wait(.025)
        return "视频增强已停止"
