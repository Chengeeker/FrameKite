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


def prepare_window(config,browser):
    if not browser.still_selected():
        raise RuntimeError("已切换窗口，请在播放窗口重新开始。")
    width,height=browser.geometry[:2]
    if config.vsr and width*height<640*300:
        raise RuntimeError("RTX 视频增强需要较大画面，请把播放窗口放大至 640 × 360 以上。")
    if config.enlarge and (width>=browser.display[0] or height>=browser.display[1]):
        raise RuntimeError("当前已占满屏幕。请用较小的独立播放窗口放大，或关闭超分只补帧。")
    if config.bands!="none" and not config.rife and not browser.fullscreen:
        raise RuntimeError("文字保护只用于全屏视频。请先全屏播放，或选择「整幅补帧」。")
    if config.generate and not config.rife and not config.enlarge and not browser.fullscreen:
        raise RuntimeError("LSFG 单独补帧请先全屏播放。小窗可改用 RIFE，或开启小黄鸭超分。")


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
            prepare_window(self.config,browser)
            if self.config.follow_site:
                from framekite.video.browser_address import selected_host
                match=classify(selected_host(browser),self.rules)
                if self._stop():
                    return
                # Never let UIA's launch time turn a tab change into a retarget.
                prepare_window(self.config,browser)
                self.config=replace(self.config,protection=match.protection)
                self.site=match
            with open_worker(self.config,browser) as worker:
                reason=self._watch(browser,worker)
        except (OSError,ValueError,RuntimeError,TimeoutError) as exc:
            error=str(exc)
        except Exception as exc:
            self.last_problem=repr(exc)
            error="视频处理失败，请重试或改用另一引擎。"
        finally:
            if hotkey:
                win.user.UnregisterHotKey(None,41)
            self._emit("done",error=error,reason=reason)

    def _watch(self,browser,worker):
        cfg=self.config
        name=GENERATION[cfg.generator].label if cfg.generate else SCALING[cfg.scaler].label
        deadline=time.monotonic()+(24 if cfg.video_core else 16)
        announced=None
        started=False
        hidden_since=None
        ready=False
        next_poll=0.
        progress=VideoProgress()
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
            if not cfg.magpie:
                for event in worker.drain():
                    if event["type"]=="error":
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
                        progress.update(event,now)
                        if event.get("protection","none")!=cfg.bands:
                            raise RuntimeError("文字保护未按所选方式生效，请重新启动。")
                        if progress.confirming(cfg,now):
                            ready=True
                        self.events.put(event)
                        if cfg.vsr and not cfg.rife and event.get("vsrUnavailable") and not event.get("enhancing"):
                            raise RuntimeError(NO_RTX)
                if worker.process.poll() is not None:
                    if self._stop() or not browser.still_selected():
                        return "已离开播放窗口"
                    raise RuntimeError(f"{name} 提前结束。请确认视频在播放，且没有重复启动增强程序。")
            if now>=next_poll:
                next_poll=now+.14
                current=win.window_geometry(*browser.target)
                if not current or current[:2]!=browser.geometry[:2]:
                    return "播放窗口尺寸已变化，请重新开始"
                if cfg.magpie:
                    hwnd=worker.output()
                    ready=bool(hwnd)
                else:
                    hwnd=regions.find_output(worker.pid,cfg.video_core) if ready else None
                # A live DirectML worker can deliberately cloak its output for a pause,
                # a cadence change or a model rebuild. Only the initial wait is bounded
                # by the connection timeout. A dead worker must still time out.
                if started and cfg.video_core and progress.received is not None and now-progress.received>10:
                    raise RuntimeError("视频引擎已停止回报，请重新启动增强。")
                visible=bool(hwnd and ready and not regions.cloaked(hwnd))
                if visible and cfg.video_core:
                    visible=progress.pending(cfg,now) is None and (
                        bool(announced) or progress.confirming(cfg,now))
                if visible:
                    hidden_since=None
                    region=None
                    if cfg.bands!="none" and not cfg.rife:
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
