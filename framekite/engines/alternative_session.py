"""Window-only external backends. No DLSS runtime, profile writes or native SM options."""
import os
import time

from framekite.game import genshin_mfg as engine
from framekite.engines import lossless_session as ls
from framekite.engines import magpie_runtime as magpie
from framekite.game import smooth_motion
from framekite import windows_api as win
from framekite.diagnostics.game_present import GamePresent
from framekite.diagnostics.live_metrics import FrameRates
from framekite.game.profiles import MAGPIE_SCALERS, magpie_mode, lossless_mode


def preflight(s, *, refresh):
    engine.ensure_engine_available()
    if magpie_mode(s):
        magpie.check()
        magpie.idle()
    elif lossless_mode(s):
        ls.core.verify()
        ls.core.ensure_no_client()
        magpie.idle()
        ls.options(s,refresh).args()
    else:
        raise ValueError("未指定独立引擎。")


def _cancelled(session):
    return session.cancel.is_set() or win.stop_requested()


def _check_window(session, target):
    hwnd,pid = target
    if session.demo:
        if pid!=os.getpid():
            raise RuntimeError("无声图案窗口与面板不符。")
        # Native show/activate events can arrive after the GUI starts its worker.
        end = time.monotonic()+2
        while time.monotonic()<end and win.user.GetForegroundWindow()!=hwnd:
            if _cancelled(session):
                return False
            session.cancel.wait(.04)
    elif win.foreground_game(engine.GAME)!=target:
        raise RuntimeError("请切回已启动的官方原神窗口。")
    geom = win.window_geometry(hwnd,pid)
    if not geom or win.user.GetForegroundWindow()!=hwnd:
        raise RuntimeError("目标窗口不在前台。")
    if session.settings["scale_enabled"]:
        sw,sh = win.bounds(hwnd,None,True)[1]
        if geom.client_w>=sw or geom.client_h>=sh:
            raise RuntimeError("请在游戏中选择比屏幕小的窗口分辨率，再启用画面缩放。")
    return True


def _magpie(session,target):
    hwnd,pid = target
    name = MAGPIE_SCALERS[session.settings["mp_mode"]]
    last = None
    deadline = time.monotonic()+14
    with magpie.Worker(target,name) as child:
        while not _cancelled(session) and win.owner(hwnd)==pid:
            now = time.monotonic()
            if session.demo and win.user.GetForegroundWindow()!=hwnd:
                break
            dst = child.output()
            source = win.window_geometry(hwnd,pid)
            output = win.window_geometry(dst,child.pid) if dst else None
            if source and output and win.user.GetForegroundWindow()==hwnd:
                state = (source[:2],output[:2])
                if state!=last:
                    session.events.put(dict(type="alternative_active",name=name,hwnd=hwnd,
                        source_pid=pid,worker_pid=child.pid,width=source.client_w,height=source.client_h,
                        scaled_width=output.client_w,scaled_height=output.client_h))
                    last = state
                deadline = now+12
            elif win.user.GetForegroundWindow()!=hwnd or not source:
                deadline = now+12
                if last:
                    session.events.put(dict(type="alternative_paused"))
                    last = None
            elif now>=deadline:
                raise RuntimeError("等待 Magpie 输出超时，请确认使用小窗口或更换算法。")
            session.cancel.wait(.12)
    return f"{name} 缩放已停止。"


class PresentRates:
    """Measure independent source and output clocks. Never infer generated counts."""
    def __init__(self,pid,worker_pid):
        self.trace = GamePresent(pid,worker_pid)
        self.trace.start()
        self.reset()

    def reset(self):
        self.start = time.monotonic()
        self.base,self.output = FrameRates(),FrameRates()

    def read(self,now):
        def measure(rates,rows):
            rates.add_game(rows,self.start,now)
            stream = rates._game_stream(now)
            if not stream:
                return None,None,0.
            return *FrameRates.measure(stream,now),stream[-1]
        base,base_low,base_stamp = measure(self.base,self.trace.drain())
        fps,low,stamp = measure(self.output,self.trace.drain_output())
        return dict(type="rates",fps=fps,low=low,stamp=stamp,base=base,base_low=base_low,
                    base_stamp=base_stamp,base_source="game",method="DXGI · 小黄鸭进程提交")

    def close(self):
        self.trace.close()


def _lossless(session,target):
    hwnd,pid = target
    s = session.settings
    if s["fg_enabled"] and not session.demo:
        smooth_motion.check_external(pid)
    options = ls.options(s,session.refresh)
    name = "LSFG 4" if options.fg else ls.SCALERS[options.scaler]
    with ls.start(target,options) as child:
        active = False
        metrics = None
        next_sample = 0
        deadline = time.monotonic()+16
        try:
            if options.fg:
                try:
                    metrics = PresentRates(pid,child.pid)
                except (OSError,RuntimeError,ValueError,AttributeError):
                    session.events.put(dict(type="unavailable",feature="trace"))
            while not _cancelled(session) and win.owner(hwnd)==pid:
                if session.demo and win.user.GetForegroundWindow()!=hwnd:
                    break
                now = time.monotonic()
                for event in child.drain():
                    if event["type"]=="active":
                        active = True
                        deadline = None
                        if metrics:
                            metrics.reset()
                        session.events.put(dict(event,type="alternative_active",name=name,hwnd=hwnd,
                                                source_pid=pid,worker_pid=child.pid))
                    elif event["type"]=="paused":
                        active = False
                        session.events.put(dict(type="alternative_paused"))
                    elif event["type"]=="closed":
                        return f"{name} 会话已结束。"
                if child.process.poll() is not None:
                    child.reader.join(timeout=.25)
                    list(child.drain())
                    if child.process.returncode or deadline is not None:
                        raise RuntimeError(f"小黄鸭引擎提前退出，退出码 {child.process.returncode}。")
                    break
                if deadline is not None and now>=deadline:
                    raise RuntimeError("未收到小黄鸭的窗口确认。")
                if active and metrics and now>=next_sample:
                    session.events.put(metrics.read(now))
                    next_sample = now+.25
                session.cancel.wait(.04)
        finally:
            if metrics:
                metrics.close()
    return f"{name} 已停止。"


def run(session,target):
    if _cancelled(session) or not _check_window(session,target):
        return ""
    if magpie_mode(session.settings):
        return _magpie(session,target)
    if lossless_mode(session.settings):
        return _lossless(session,target)
    raise ValueError("连接期间已切换引擎，请重新连接。")
