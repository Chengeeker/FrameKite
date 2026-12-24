"""Background frame-generation sessions. Keep widgets on the GUI thread."""
import ctypes
import os
import struct
import queue
import threading
import time

from framekite.game import genshin_mfg as engine
from framekite import windows_api as win
from framekite.game.profiles import driver_mode, validate, alternative, lossless_mode
from framekite.game import smooth_motion
from framekite.game import game_launch


class Session:
    def __init__(self, settings, test_target=None, *, launch_size=None, fullscreen=False,
                 restore=False, direct_launch=False, framecap=None, gametools=None):
        self.events = queue.SimpleQueue()
        self.changes = queue.SimpleQueue()
        self.cancel = threading.Event()
        self.settings = settings.copy()
        self.test_target = test_target
        self.launch_size = launch_size
        self.refresh = 60
        self.fullscreen = fullscreen
        self.restore = restore
        # Advanced options, both off unless the user unlocked and enabled them.
        self.direct_launch = bool(direct_launch)
        self.framecap = framecap
        # Packed native ModConfig bytes when the in-game tools are on, else None.
        self.gametools = gametools
        self.tools_block = None
        self.shared = None
        self.demo = bool(test_target and test_target[1] == os.getpid())
        self.driver = not (self.demo or restore) and driver_mode(settings)
        self.lsfg = bool(not restore and settings.get("fg_enabled") and lossless_mode(settings))
        self.tools = None
        self.thread = threading.Thread(target=self._work, name="DLSS-G controller")

    def _wait(self, pid=None):
        self.events.put({"type": "waiting"})
        end = time.monotonic() + 600
        last = None
        mismatches = 0
        attempts = 0
        while time.monotonic() < end:
            if self.cancel.is_set() or win.stop_requested():
                return None
            # The engine only accepts a game that is already in front. Nothing
            # else in the panel raises the window, so do it here instead of
            # waiting for the user to alt-tab while the session looks stalled.
            if not attempts % 4:
                for hwnd, owner_pid in win.game_windows(engine.GAME):
                    if pid and owner_pid != pid:
                        continue
                    if win.activate(hwnd, owner_pid):
                        break
            attempts += 1
            target = win.foreground_game(engine.GAME)
            if pid and target and target[1] != pid:
                raise RuntimeError("当前原神进程与刚启动的客户端不符，未连接。")
            if target and target == last:
                if self.fullscreen and not game_launch.matches_fullscreen(target, self.launch_size):
                    # Unity can briefly expose its old window during startup.
                    mismatches += 1
                    if mismatches >= 8:
                        raise RuntimeError("原神未进入 2560×1440 无边框全屏，已取消连接。")
                    self.cancel.wait(.4)
                    continue
                return target
            last, mismatches = target, 0
            self.cancel.wait(.4)
        raise RuntimeError("等待超过 10 分钟，请将原神还原到前台后重试。")

    def _launch_directly(self):
        """Start YuanShen.exe itself and wait for its window, then unlock fps."""
        self.events.put({"type": "launching"})
        try:
            client = game_launch.launch_game_directly()
        except game_launch.GameRunning:
            return None
        self.events.put({"type": "launched", "pid": client.pid})
        target = self._wait(pid=client.pid)
        if target and self.framecap:
            self._apply_framecap(target[1])
        if target and self.gametools:
            self._apply_gametools(target[1])
        return target

    def _apply_framecap(self, pid):
        """Load the optional stub into the freshly started game.

        A failure here must not stop frame generation: the user still gets the
        rest of the session, and the panel reports why unlocking did not apply.
        """
        from framekite import frame_cap as helper
        try:
            self.shared = helper.inject(pid, self.framecap)
        except (OSError, RuntimeError, ValueError) as exc:
            self.events.put({"type": "framecap_failed", "message": str(exc)})
            return
        # Injection only proves the DLL loaded. The stub still has to find the
        # frame-limit variable, which can fail on an unrecognised build, so wait
        # for the status it publishes and report the real outcome.
        status = self._await_cap_status()
        if status is None:
            self.events.put({"type": "framecap_failed",
                             "message": "组件已载入，但未在 10 秒内确认结果。"})
            return
        if status != helper.READY:
            self.events.put({"type": "framecap_failed",
                             "message": helper.STATUS.get(status, f"未知状态 {status}")})
            return
        self.events.put({"type": "framecap_applied", "fps": self.framecap})

    # The stub retries for about a minute while the game finishes mapping its
    # code section, so the panel has to wait at least that long before deciding.
    def _await_cap_status(self, timeout=70.0):
        """Poll the stub's shared block until it leaves the starting state."""
        end = time.monotonic() + timeout
        while time.monotonic() < end:
            if self.cancel.is_set() or win.stop_requested():
                return None
            try:
                status = self.shared.status
            except (OSError, ValueError):
                return None
            if status is not None and status != 0:
                return status
            self.cancel.wait(.1)
        try:
            return self.shared.status
        except (OSError, ValueError):
            return None

    def _apply_gametools(self, pid):
        """Publish settings in a read-only mapping, then load the tools DLL.

        The DLL reads the mapping once during attach. It installs hooks that
        stay active until the game exits; closing the mapping only drops our
        handle. A failure never stops the frame-generation session.
        """
        from framekite import frame_cap
        try:
            block = frame_cap.Shared(name="Local\\FrameKite.GameTools.v1")
            block.open(size=8 + len(self.gametools))
            ctypes.memmove(block.view, struct.pack("<II", 0x31474B46, len(self.gametools)), 8)
            ctypes.memmove(block.view + 8, self.gametools, len(self.gametools))
            self.tools_block = block
            frame_cap.load(pid, frame_cap.STUB.with_name("FrameKiteGameTools.dll"))
        except (OSError, RuntimeError, ValueError) as exc:
            self.events.put({"type": "gametools_failed", "message": str(exc)})
            return
        self.events.put({"type": "gametools_applied"})

    def _drive(self, preference):
        if self.test_target is not None:
            raise RuntimeError("驱动 2× 仅支持重新启动官方原神客户端。")
        engine.ensure_engine_available()
        self.events.put({"type":"driver_preparing"})
        def prepare():
            preference.prepare()
            if self.cancel.is_set() or win.stop_requested():
                raise RuntimeError("已取消启动原神。")
        client = game_launch.launch_driver_game(fullscreen=self.fullscreen,prepare=prepare)
        preference.started(client.pid)
        self.events.put({"type":"driver_started","pid":client.pid,"changed":bool(preference.data)})
        if self.framecap and client.poll() is None:
            self._apply_framecap(client.pid)
        if self.gametools and client.poll() is None:
            self._apply_gametools(client.pid)
        while client.poll() is None:
            if self.cancel.wait(.25) or win.stop_requested():
                return "驱动会话已停止。请重启游戏后再使用外置补帧。"
        if client.returncode:
            raise RuntimeError(f"原神已退出，退出码 {client.returncode}。")
        return "原神已退出，驱动配置已还原。"

    def _work(self):
        registered = False
        result = None
        error = ""
        summary = ""
        preference = None
        try:
            registered = win.user.RegisterHotKey(None, 1, 0x4003, 0x79)
            if not registered:
                raise RuntimeError("Ctrl + Alt + F10 已被占用，请检查其他帧生成会话。")
            if self.fullscreen is not False or self.launch_size is not None:
                game_launch.require_fullscreen(self.launch_size, self.fullscreen)
                if self.restore or self.test_target is not None:
                    raise ValueError("当前模式不支持启动游戏。")
            if self.restore:
                summary = smooth_motion.recover()
                return
            self.settings = validate(self.settings)
            if not (self.settings["fg_enabled"] or self.settings["scale_enabled"]):
                raise ValueError("帧生成已关闭，画面缩放也未开启。")
            if self.fullscreen and self.settings["scale_enabled"]:
                raise ValueError("请先以窗口模式启动原神，再连接画面缩放。")
            if alternative(self.settings):
                if self.fullscreen:
                    raise ValueError("独立引擎只连接已有窗口。")
                from framekite.engines import alternative_session
                alternative_session.preflight(self.settings,refresh=self.refresh)
                target = self.test_target
                if not target and self.direct_launch:
                    target = self._launch_directly()
                if not target and not self.cancel.is_set() and not win.stop_requested():
                    target = self._wait()
                if target and not self.cancel.is_set():
                    if not self.changes.empty():
                        raise RuntimeError("独立引擎设置已变化，请重新连接。")
                    self.events.put({"type":"starting"})
                    summary = alternative_session.run(self,target)
                return
            gpu = engine.check_device() if self.driver else engine.preflight()
            self.events.put({"type": "device", "gpu": gpu})
            if self.cancel.is_set() or win.stop_requested():
                return
            if self.driver:
                preference = smooth_motion.Preference(True)
                summary = self._drive(preference)
                return
            pid = None
            target = self.test_target
            if not target and self.fullscreen:
                engine.ensure_engine_available()
                if self.cancel.is_set() or win.stop_requested():
                    return
                preference = smooth_motion.Preference(False)
                preference.prepare()
                if self.cancel.is_set() or win.stop_requested():
                    return
                pid = game_launch.launch_game(self.launch_size, fullscreen=True)
                if type(pid) is not int or pid <= 0:
                    raise RuntimeError("无法确认刚启动的原神进程，未连接帧生成。")
                preference.started(pid)
                target = self._wait(pid)
                if target and self.framecap:
                    self._apply_framecap(target[1])
                if target and self.gametools:
                    self._apply_gametools(target[1])
            elif not target and self.direct_launch:
                target = self._launch_directly()
                # _launch_directly already injected into the process it started.
                pid = target[1] if target else None
            if not target and not self.cancel.is_set() and not win.stop_requested():
                target = self._wait(pid)
                # The game was already running: nothing above launched it, so
                # the unlock was never applied. Do it here as well, or enabling
                # the limit has no effect unless the panel starts the game.
                if target and self.framecap and pid is None:
                    self._apply_framecap(target[1])
                if target and self.gametools and pid is None:
                    self._apply_gametools(target[1])
            if not target or self.cancel.is_set():
                return
            while not self.changes.empty():
                self.settings = validate(self.changes.get_nowait())
            if not (self.settings["fg_enabled"] or self.settings["scale_enabled"]):
                return
            if self.fullscreen and self.settings["scale_enabled"]:
                raise RuntimeError("全屏启动期间不能切换到窗口缩放。")
            if not self.demo and driver_mode(self.settings):
                raise RuntimeError("后端已切换为驱动 2×，请退出游戏后重新启动。")
            if alternative(self.settings):
                raise RuntimeError("引擎已变更，请停止后重新连接。")
            self.events.put({"type": "starting"})
            result = engine.run(target, self.settings["multiplier"], self.settings["counter"],
                                settings=self.settings, changes=self.changes,
                                cancel=self.cancel, emit=self.events.put,
                                **({"fullscreen": self.launch_size} if self.fullscreen else {}),
                                **({"tools": self.tools} if self.tools else {}))
        except Exception as exc:
            error = str(exc) or type(exc).__name__
        finally:
            if preference:
                try:
                    preference.close()
                except Exception as exc:
                    summary = ""
                    error = " ".join(filter(None,(error,"驱动设置未恢复。",str(exc),smooth_motion.RECOVER)))
            if registered:
                win.user.UnregisterHotKey(None, 1)
            if self.tools_block:
                try:
                    self.tools_block.close()
                except OSError:
                    pass
                self.tools_block = None
            if self.shared:
                # Release the block the stub reports through. The game keeps the
                # applied limit until it exits; only our own mapping goes away.
                try:
                    self.shared.close()
                except OSError:
                    pass
                self.shared = None
            self.events.put({"type": "done", "error": error,
                             "summary": result.summary() if result else summary})
