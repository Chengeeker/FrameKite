"""Launch and stop only our own private LS worker. No game process injection."""
from dataclasses import asdict
import json
import os
from pathlib import Path
import queue
import subprocess
import sys
import threading

from framekite.game import genshin_mfg as engine
from framekite.engines import lossless_core as core
from framekite import windows_api as win
from framekite.game.profiles import LS_SCALERS as SCALERS


def options(settings, refresh):
    s = settings
    target = max(30,min(1000,round(refresh))) if s["match_refresh"] else s["target_fps"]
    scaler = s.get("ls_scaler",0) if s["scale_enabled"] else 0
    if s["scale_enabled"] and scaler not in SCALERS:
        raise ValueError("小黄鸭缩放算法不受支持。")
    return core.Options(
        scaler=scaler,subtype=int(scaler==6),
        sharpness=s.get("ls_sharpness",1),fg=s["fg_enabled"],
        adaptive=s["adaptive"],multiplier=s["multiplier"],target=target,
        flow=s.get("ls_flow",100),queue=s.get("ls_queue",1),
        sync=2 if s["fg_enabled"] and not s["adaptive"] and s["screen_limit"] else 0)


def start(target, options, *, video=False):
    hwnd, pid = target
    demo = pid == os.getpid()
    options.args()
    core.verify()
    core.ensure_no_client()
    engine.ensure_engine_available()
    if video:
        from framekite.video.browser_target import matches
        if demo or not matches(hwnd,pid):
            raise RuntimeError("浏览器不在前台，请重新连接。")
    elif not (win.window_geometry(hwnd,pid) and win.user.GetForegroundWindow()==hwnd
              and (demo or win.foreground_game(engine.GAME)==target)):
        raise RuntimeError("目标窗口不在前台，未启动小黄鸭。")
    return Worker(hwnd,pid,demo,options,video=video)


class Worker:
    def __init__(self, hwnd, pid, demo, options, *, video=False):
        self.events = queue.SimpleQueue()
        self.phase = "starting"
        self.forced = False
        exe = Path(sys.executable).with_name("python.exe")
        self.process = subprocess.Popen(
            [str(exe),"-I","-B","-X","utf8",str(Path(core.__file__).resolve()),"--session"],
            cwd=engine.ROOT, creationflags=subprocess.CREATE_NO_WINDOW,
            stdin=subprocess.PIPE,stdout=subprocess.PIPE,stderr=subprocess.DEVNULL)
        self.pid = self.process.pid
        self.reader = threading.Thread(target=self._read,name="LS status",daemon=True)
        try:
            self.reader.start()
            payload = dict(hwnd=hwnd,pid=pid,demo=demo,video=video,options=asdict(options))
            self.process.stdin.write(json.dumps(payload).encode("ascii")+b"\n")
            self.process.stdin.flush()
        except BaseException:
            self.close()
            raise

    def _read(self):
        try:
            for raw in self.process.stdout:
                if not raw.startswith(b'{"type":') or len(raw)>4096:
                    continue
                data = json.loads(raw)
                self.phase = data.get("type")
                if data.get("type") in ("active","paused","error","closed"):
                    self.events.put(data)
        except (ValueError,AttributeError,OSError):
            self.events.put(dict(type="error",message="无法读取小黄鸭引擎状态。"))

    def drain(self):
        while not self.events.empty():
            event = self.events.get_nowait()
            if event["type"]=="error":
                raise RuntimeError(event["message"])
            yield event

    def close(self):
        try:
            self.process.stdin.write(b"q")
            self.process.stdin.flush()
        except (OSError,ValueError):
            pass
        try:
            self.process.stdin.close()
        except OSError:
            pass
        try:
            self.process.wait(timeout=5)
        except subprocess.TimeoutExpired:
            # Only the handle that Popen returned, never a game or LS client PID.
            self.forced = True
            self.process.terminate()
            self.process.wait(timeout=3)
        if self.reader.ident:
            self.reader.join(timeout=1)
        self.process.stdout.close()
        if self.forced:
            raise RuntimeError(f"小黄鸭在 {self.phase} 阶段退出超时。已结束本次独立进程。")

    def __enter__(self):
        return self

    def __exit__(self,*_):
        self.close()
