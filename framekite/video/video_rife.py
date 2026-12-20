"""Use the MIT Interpolate-it Core library in a separate process with one HWND."""
import hashlib
import json
import os
from pathlib import Path
import queue
import subprocess
import threading

from framekite import PACKAGE, PORTABLE, ROOT
from framekite.components import CORE_NAME, SHELL_TREE, VIDEO_CORE as CORE, VIDEO_TREE, check_tree
from framekite.video import browser_target
from framekite.engines import magpie_runtime
from framekite import windows_api as win

HOST_SCRIPT = Path(__file__).resolve().with_name("video_rife.ps1")
APP = ROOT/".local/video-rife-111/portable/{app}"
HOST = APP.parent.parent/"host/pwsh.exe" if PORTABLE else Path("C:/Program Files/PowerShell/7/pwsh.exe")
LIBRARY = PACKAGE.parent/"video" if PORTABLE else APP.parent.parent/"directml"


def verify():
    if not HOST.is_file():
        if PORTABLE:
            raise RuntimeError("请在「组件与路径」里准备视频增强，或改用已安装的小黄鸭。")
        raise RuntimeError("RIFE 需要 PowerShell 7.6 与 .NET 10。可先改用 LSFG 4。")
    binary=LIBRARY/CORE_NAME
    if (not binary.is_file() or binary.resolve()!=binary or binary.is_symlink() or
            hashlib.sha256(binary.read_bytes()).hexdigest().upper()!=CORE):
        raise RuntimeError("请恢复视频模式的 DirectML 组件，或改用 LSFG 4。")
    # Extracted once from the official SHA-256 verified distribution. Do not load
    # another app's assembly or any additional native DLL in the portable tree.
    try:
        if PORTABLE:
            check_tree(HOST.parent, SHELL_TREE)
        check_tree(APP, VIDEO_TREE)
    except ValueError as error:
        raise RuntimeError("视频组件不完整或版本不符，请在「组件与路径」中检查。") from error


def command(browser,cfg):
    cfg.validate()
    if not cfg.video_core:
        raise ValueError("未选择 RIFE 或 RTX 视频增强。")
    return [str(HOST),"-NoLogo","-NoProfile","-NonInteractive","-MTA","-File",str(HOST_SCRIPT),
            "-WindowId",str(browser.hwnd),"-OwnerId",str(browser.pid),"-Protection",cfg.bands,
            "-Factor",str(cfg.multiple if cfg.rife else 2),
            "-Model","rife-v4.25" if cfg.generator=="quality" else "rife-v4.6"]+(
            ["-Enhance"] if cfg.vsr else [])+(["-EnhanceOnly"] if not cfg.generate else [])


class Worker:
    def __init__(self,browser,cfg):
        self.messages=queue.SimpleQueue()
        self.job=None
        self.stalled=False
        if not browser.still_selected() or not browser_target.matches(*browser.target):
            raise RuntimeError("目标浏览器已切换。")
        self.process=subprocess.Popen(command(browser,cfg),cwd=APP,creationflags=subprocess.CREATE_NO_WINDOW,
                                      env=dict(os.environ, POWERSHELL_TELEMETRY_OPTOUT="1", POWERSHELL_UPDATECHECK="Off"),
                                      stdin=subprocess.PIPE,stdout=subprocess.PIPE,stderr=subprocess.DEVNULL)
        self.pid=self.process.pid
        self.reader=threading.Thread(target=self._read,daemon=True,name="RIFE status")
        try:
            self.job=magpie_runtime.child_job(self.process)
            self.reader.start()
        except BaseException:
            self.close()
            raise

    def _read(self):
        for row in self.process.stdout:
            if not row.startswith(b"{") or len(row)>8192:
                continue
            try:
                data=json.loads(row)
                if data["type"] in ("rates","error"):
                    self.messages.put(data)
            except (ValueError,TypeError,KeyError):
                continue

    def drain(self):
        if self.process.poll() is not None:
            self.reader.join(timeout=.4)
        while not self.messages.empty():
            yield self.messages.get_nowait()

    def close(self):
        try:
            self.process.stdin.write(b"stop\n")
            self.process.stdin.flush()
        except (OSError,ValueError):
            pass
        finally:
            try:
                self.process.stdin.close()
            except OSError:
                pass
        try:
            # A stale covering window must step aside even when Present or
            # device teardown hangs. Only this worker owns the process handle.
            self.process.wait(timeout=.40 if self.stalled else 6)
        except subprocess.TimeoutExpired:
            self.process.terminate()
            self.process.wait(timeout=3)
        finally:
            if self.job:
                win.kernel.CloseHandle(self.job)
                self.job=None
            if self.reader.ident:
                self.reader.join(timeout=.6)
            self.process.stdout.close()

    def __enter__(self):
        return self

    def __exit__(self,*_):
        self.close()
