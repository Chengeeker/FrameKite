"""Background frame-generation sessions. Keep widgets on the GUI thread."""
import os
import queue
import threading
import time

from framekite.game import genshin_mfg as engine
from framekite import windows_api as win
from framekite.game.profiles import driver_mode, validate, alternative, lossless_mode
from framekite.game import smooth_motion
from framekite.game import game_launch


class Session:
    def __init__(self, settings, test_target=None, *, launch_size=None, fullscreen=False, restore=False):
        self.events = queue.SimpleQueue()
        self.changes = queue.SimpleQueue()
        self.cancel = threading.Event()
        self.settings = settings.copy()
        self.test_target = test_target
        self.launch_size = launch_size
        self.refresh = 60
        self.fullscreen = fullscreen
        self.restore = restore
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
        while time.monotonic() < end:
            if self.cancel.is_set() or win.stop_requested():
                return None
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
                target = self.test_target or self._wait()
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
            if self.fullscreen:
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
            target = self.test_target or self._wait(pid)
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
            self.events.put({"type": "done", "error": error,
                             "summary": result.summary() if result else summary})
