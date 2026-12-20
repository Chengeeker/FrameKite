"""Use the MIT Interpolate-it Core library in a separate process with one HWND."""
import hashlib
import json
from pathlib import Path
import queue
import subprocess
import threading

from framekite import ROOT
from framekite.video import browser_target
from framekite.engines import magpie_runtime
from framekite import windows_api as win

HOST_SCRIPT = Path(__file__).resolve().with_name("video_rife.ps1")
APP = ROOT/".local/video-rife-111/portable/{app}"
HOST = Path("C:/Program Files/PowerShell/7/pwsh.exe")
TREE = "8ad8a00f7699243736f7be81fdf078def99c2f2f229008515d5dedb86d8dcf8a"
CORE = "79300CC4A7BFB4B7F07791EB4DBAD26B494B217222A358C36592D061A5E542D6"


def verify():
    if not HOST.is_file():
        raise RuntimeError("RIFE 需要 PowerShell 7.6 与 .NET 10。可先改用 LSFG 4。")
    binary=APP.parent.parent/"directml"/f"Video.DirectML.{CORE[:12]}.dll"
    if (not binary.is_file() or binary.resolve()!=binary or binary.is_symlink() or
            hashlib.sha256(binary.read_bytes()).hexdigest().upper()!=CORE):
        raise RuntimeError("请恢复视频模式的 DirectML 组件，或改用 LSFG 4。")
    # Extracted once from the official SHA-256 verified distribution. Do not load
    # another app's assembly or any additional native DLL in the portable tree.
    check=hashlib.sha256()
    for f in sorted(APP.rglob("*")):
        if f.resolve()!=f or f.is_junction() or f.is_symlink():
            raise RuntimeError("RIFE 目录包含链接，未启动。")
        if f.is_file():
            check.update(f.relative_to(APP).as_posix().encode()+b"\0")
            with f.open("rb") as fp:
                check.update(hashlib.file_digest(fp,"sha256").digest())
    if check.hexdigest()!=TREE:
        raise RuntimeError("未找到完整的 RIFE 组件，或版本不符。请恢复 1.1.1 组件或选 LSFG 4。")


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
        if not browser.still_selected() or not browser_target.matches(*browser.target):
            raise RuntimeError("目标浏览器已切换。")
        self.process=subprocess.Popen(command(browser,cfg),cwd=APP,creationflags=subprocess.CREATE_NO_WINDOW,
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
            self.process.wait(timeout=6)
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
