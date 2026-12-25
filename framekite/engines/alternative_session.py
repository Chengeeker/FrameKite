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
        from framekite import magpiefx
        if s["mp_mode"] in magpiefx.MP_MODE_EFFECT and magpiefx.available():
            return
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


def _check_window(session, target, *, timeout=15.0, allow_covered=False):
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
    else:
        # The panel asks the user to switch back within 15 seconds, so the
        # window is often still minimized when this runs. Window construction
        # and activation arrive a moment later; give the switch a short grace
        # period instead of failing the whole session on the first tick.
        #
        # Clicking the panel's own button leaves the panel in front, so another
        # window being foreground is the normal case rather than a mismatch.
        # Only a missing window or a game owned by a different process is a
        # real problem worth reporting before the grace period.
        geom_now = win.window_geometry(hwnd,pid)
        if geom_now is None and not allow_covered and win.owner(hwnd) != pid:
            raise RuntimeError("原神窗口已关闭或更换，请重新连接。")
        end = time.monotonic()+timeout
        # Tell the panel why nothing has started yet instead of leaving the
        # previous status on screen for the whole grace period.
        session.events.put(dict(type="waiting_foreground"))
        while time.monotonic()<end:
            if _cancelled(session):
                return False
            if win.foreground_game(engine.GAME)==target:
                break
            # Raise the window rather than only waiting for the user to do it:
            # clicking our own button always leaves something else in front.
            if win.owner(hwnd)==pid:
                win.activate(hwnd,pid)
            session.cancel.wait(.05)
        if win.foreground_game(engine.GAME)!=target:
            raise RuntimeError("请把原神切到最前面，再点连接。")
    geom = win.window_geometry(hwnd,pid)
    if not geom or win.user.GetForegroundWindow()!=hwnd:
        raise RuntimeError("目标窗口不在前台，请把原神切到最前面再点连接。")
    return True


def scaling_fits(session, target):
    """Report whether the source window is genuinely smaller than its monitor.

    Scaling can only enlarge a window that has room to grow. A window already
    at (or beyond) the monitor size is a no-op, but it must never stop frame
    generation: the two effects are chosen separately. Callers demote the
    request to frame-generation-only instead of aborting the session.

    This answers a question about the window, never about the current request:
    a demoted session still needs the real answer, or the demotion looks like
    "there is room again" and the engine restarts forever.
    """
    hwnd,pid = target
    geom = win.window_geometry(hwnd,pid)
    if not geom:
        return False
    sw,sh = win.bounds(hwnd,None,True)[1]
    return geom.client_w < sw and geom.client_h < sh


def scaling_requested(session):
    """Whether the profile still asks for scaling, ignoring a live demotion.

    `run` lowers `scale_enabled` for the duration of a session when the window
    has no room to grow. The profile itself must keep the request so a later
    1080p window — or the next launch — scales again without re-enabling it.
    """
    wanted = getattr(session,"scale_requested",None)
    return bool(session.settings["scale_enabled"] if wanted is None else wanted)


class _ScaleNow(Exception):
    """Leave the current engine session so a scaled one can be started."""


def _magpie(session,target):
    from framekite import magpiefx
    hwnd,pid = target
    mode = session.settings["mp_mode"]
    name = MAGPIE_SCALERS[mode]
    if mode in magpiefx.MP_MODE_EFFECT and magpiefx.available():
        effect_id = magpiefx.MP_MODE_EFFECT[mode]
        last = None
        deadline = time.monotonic()+14
        with magpiefx.LiveFx(effect_id, hwnd) as live:
            while not _cancelled(session) and win.owner(hwnd)==pid:
                now = time.monotonic()
                active, out_w, out_h, err = live.status()
                if err:
                    raise RuntimeError(err)
                source = win.window_geometry(hwnd,pid)
                if active and source and out_w and out_h and win.user.GetForegroundWindow()==hwnd:
                    state = (source[:2], (out_w, out_h))
                    if state!=last:
                        session.events.put(dict(type="alternative_active",name=name+" (内置)",hwnd=hwnd,
                            source_pid=pid,worker_pid=os.getpid(),width=source.client_w,height=source.client_h,
                            scaled_width=out_w,scaled_height=out_h))
                        last = state
                    deadline = now+12
                elif win.user.GetForegroundWindow()!=hwnd or not source:
                    deadline = now+12
                    if last:
                        session.events.put(dict(type="alternative_paused"))
                        last = None
                elif now>=deadline:
                    raise RuntimeError("等待内置 MagpieFX 输出超时，请确认游戏使用窗口模式。")
                session.cancel.wait(.12)
        return f"{name} 内置缩放已停止。"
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
        try:
            smooth_motion.check_external(pid)
        except smooth_motion.SmoothMotionOn as exc:
            # Driver interpolation is on. Dropping frame generation keeps the
            # session usable, and scaling stays valid because it is not
            # interpolation. Tell the panel rather than failing outright.
            if not s["scale_enabled"]:
                raise
            session.events.put(dict(type="fg_skipped", reason=str(exc)))
            session.settings = dict(s, fg_enabled=0)
            s = session.settings  # Fall through with frame generation off.
    options = ls.options(s,session.refresh)
    name = "LSFG 4" if options.fg else ls.SCALERS[options.scaler]
    child = None
    for attempt in range(2):
        try:
            # ls.start refuses unless the game already has focus, and nothing
            # else raises it. Do that first so the engine can be handed a valid
            # window instead of retrying a check that cannot pass.
            if win.user.GetForegroundWindow() != hwnd:
                win.activate(hwnd, pid)
            child = ls.start(target,options)
            break
        except RuntimeError as exc:
            if "不在前台" not in str(exc) or attempt or _cancelled(session):
                raise
            # Launching the game or verifying LS files can briefly lose focus;
            # wait for the game window to come back before aborting.
            try:
                ready = _check_window(session,target,timeout=15.0,allow_covered=True)
            except RuntimeError:
                # Still not foreground after the grace period: surface the
                # engine's own message instead of an AttributeError on `child`.
                raise exc from None
            if not ready:
                return ""
    if child is None:
        raise RuntimeError("未能启动小黄鸭引擎，请把原神切到最前面后重试。")
    with child:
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
                # Scaling was skipped because the window filled the monitor.
                # Restart the engine as soon as the window has room to grow so
                # switching back to a smaller window scales without a relaunch.
                if not options.scaler and scaling_requested(session) and scaling_fits(session,target):
                    raise _ScaleNow()
                now = time.monotonic()
                for event in child.drain():
                    if event["type"]=="active":
                        if active:
                            # The engine re-announces its window on every
                            # resize or focus change. Forwarding each repeat
                            # made the panel rebuild its HUD in a tight loop,
                            # which shows up as the NVIDIA overlay flickering.
                            continue
                        active = True
                        deadline = None
                        if metrics:
                            metrics.reset()
                        session.events.put(dict(event,type="alternative_active",name=name,hwnd=hwnd,
                                                source_pid=pid,worker_pid=child.pid))
                    elif event["type"]=="paused":
                        if not active:
                            continue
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
    restarts = 0
    while True:
        if not scaling_fits(session,target):
            if not session.settings["fg_enabled"]:
                # Scaling is the only requested effect and it cannot enlarge a
                # window already at monitor size, so there is nothing to run.
                raise RuntimeError("窗口已达到屏幕尺寸，缩放没有放大空间。请缩小游戏窗口，或改开帧生成。")
            # Scaling has no room to grow, but frame generation is independent.
            # Keep the session alive and continue with scaling switched off.
            session.events.put(dict(type="scale_skipped",reason="window_fullscreen"))
            session.scale_requested = True
            session.settings = dict(session.settings,scale_enabled=0)
        elif not session.settings["scale_enabled"] and scaling_requested(session):
            # The window has room to grow again. Restore the profile's own
            # request before routing so the right backend is chosen.
            session.settings = dict(session.settings,scale_enabled=1)
            session.events.put(dict(type="scale_restored"))
        try:
            if magpie_mode(session.settings):
                return _magpie(session,target)
            if lossless_mode(session.settings):
                return _lossless(session,target)
            raise ValueError("连接期间已切换引擎，请重新连接。")
        except _ScaleNow:
            # The window has room to grow again. Restart with scaling enabled
            # rather than asking the user to stop and reconnect.
            if not scaling_fits(session,target):
                # The window shrank back during the restart. Keeping the
                # demotion is correct; looping again would just restart the
                # engine forever.
                continue
            restarts += 1
            if restarts > 3:
                # A window that keeps changing must not spin the engine.
                session.scale_requested = False
                session.settings = dict(session.settings,scale_enabled=0)
                session.events.put(dict(type="scale_skipped",reason="window_changing"))
                continue
            session.settings = dict(session.settings,scale_enabled=1)
            session.events.put(dict(type="scale_restored"))
            if _cancelled(session):
                return ""
