"""Native Lossless Scaling 3.3 adapter. Always loaded in a private child process.

Interoperability reference: https://github.com/Jossec101/openls (MIT).
The installed 3.3 ABI differs: WGC and LSFG 4 are 0 and 1 respectively.
No extraction, DLL deployment, driver settings or global LS profile changes.
"""
import ctypes as c
from ctypes import wintypes as w
from dataclasses import dataclass
import hashlib
import json
import os
from pathlib import Path
import queue
import re
import sys
import time

if __name__ == "__main__" and not __package__:
    sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
from framekite import windows_api as win
from framekite.install_paths import GAME, LOSSLESS_DIR as DIR

HASHES = {
    "LosslessScaling.exe": "0d1dda580d92c2f0cd35ee73276a8c10d97fc148bc73054ebe430c3b13d8d4c3",
    "Lossless.dll": "91bf76c28891de37b93ebf34c21b4f195da518a0a6f69e9f5dd642e04bb0d540",
    "LosslessScaling.dll": "2700214ac8b17420834551f96a64b3154f89fd6cd1b1d7d05eb8a35806bc195f",
}
MUTEX = r"Local\GenshinDLSS.Lossless33"
WGC = 0
LSFG4 = 1
STATUS = c.CFUNCTYPE(None, c.c_int, w.HWND, c.c_int, c.c_int, c.c_int, c.c_int,
                     c.c_bool, c.c_float, c.c_int)
I, F, B = c.c_int, c.c_float, c.c_bool
ARG_TYPES = (I,I,I,I,F,B,I,B, I,I,I,F,F,I, B,B,B,B, I,I,B,B, I,I,B,I,I, I,I,I,I,B,I)


def verify():
    """The native interface is unversioned. Accept only the tested Steam build."""
    try:
        manifest = (DIR.parent.parent/"appmanifest_993090.acf").read_text("utf-8-sig")
        for key, value in (("appid","993090"), ("buildid","27515791"), ("installdir", DIR.name)):
            if not re.search(r'(?mi)^\s*"'+key+r'"\s+"'+re.escape(value)+r'"\s*$', manifest):
                raise RuntimeError("小黄鸭版本有变。请先核对 Steam 客户端版本和接口。")
        if DIR.resolve() != DIR or not (DIR/"LosslessScaling.exe").is_file():
            raise RuntimeError("未找到已核验的小黄鸭安装目录。")
        for name, digest in HASHES.items():
            file = DIR/name
            if file.resolve()!=file or not file.is_file():
                raise RuntimeError("小黄鸭组件路径异常。")
            with file.open("rb") as stream:
                if hashlib.file_digest(stream, "sha256").hexdigest() != digest:
                    raise RuntimeError("小黄鸭组件已变化，当前适配仅核验过 3.3.0.0。")
    except OSError as exc:
        raise RuntimeError("未找到 Steam 安装的小黄鸭 3.3。原有后端仍可使用。") from exc


class _Entry(c.Structure):
    _fields_ = [("size",w.DWORD), ("usage",w.DWORD), ("pid",w.DWORD), ("heap",c.c_size_t),
                ("module",w.DWORD), ("threads",w.DWORD), ("parent",w.DWORD),
                ("priority",w.LONG), ("flags",w.DWORD), ("exe",w.WCHAR*260)]


def client_pids():
    """Look for a second frontend without opening it or changing its state."""
    # Resolve private function objects instead of editing the shared ones:
    # game_launch sets the same prototypes for its own _Process struct, and
    # whichever module wrote last used to win, breaking the other one.
    local = c.WinDLL("kernel32", use_last_error=True)
    snapshot_fn = local.CreateToolhelp32Snapshot
    snapshot_fn.argtypes = (w.DWORD, w.DWORD)
    snapshot_fn.restype = w.HANDLE
    first, more = local.Process32FirstW, local.Process32NextW
    first.argtypes = more.argtypes = (w.HANDLE, c.POINTER(_Entry))
    first.restype = more.restype = w.BOOL
    snap = snapshot_fn(2, 0)  # TH32CS_SNAPPROCESS
    if not snap or snap == c.c_void_p(-1).value:
        raise OSError("无法核对小黄鸭运行状态。")
    try:
        found = []
        row = _Entry(c.sizeof(_Entry))
        ok = first(snap,c.byref(row))
        while ok:
            if row.exe.casefold() == "losslessscaling.exe":
                found.append(row.pid)
            ok = more(snap,c.byref(row))
        if c.get_last_error()!=18:
            raise OSError("无法读取小黄鸭运行状态。")
        return tuple(found)
    finally:
        win.kernel.CloseHandle(snap)


def client_running():
    return bool(client_pids())


def ensure_no_client():
    if client_running():
        raise RuntimeError("小黄鸭客户端正在运行，请先从托盘退出，避免重复捕获。")


@dataclass(frozen=True)
class Options:
    scaler: int = 0
    subtype: int = 0
    sharpness: int = 0
    fg: int = 1
    adaptive: int = 0
    multiplier: int = 2
    target: int = 180
    flow: int = 100
    sync: int = 0
    queue: int = 1

    def args(self):
        limits = ((self.scaler,0,6), (self.subtype,0,{1:1,2:1,6:4}.get(self.scaler,0)),
                  (self.sharpness,0,10), (self.fg,0,1), (self.adaptive,0,1),
                  (self.multiplier,2,6), (self.target,30,1000), (self.flow,25,100),
                  (self.sync,0,2), (self.queue,0,2))
        if any(type(v) is not int or not lo<=v<=hi for v,lo,hi in limits):
            raise ValueError("小黄鸭选项超出了已验证的参数范围。")
        if not self.scaler and not self.fg:
            raise ValueError("缩放和帧生成均已关闭。")
        return (
            0 if self.scaler else 1, 0, self.scaler, self.subtype, 1., False,
            self.sharpness if self.scaler else 0, False,
            LSFG4 if self.fg else 0, 0, self.adaptive if self.fg else 0,
            float(self.multiplier), float(self.target), self.flow,
            False,False,False,False,  # do not clip, hide or change cursor speed
            self.sync,3,True,False,
            WGC,self.queue,False,0,0,  # no native counter or desktop capture
            0,0,0,0,False,0,
        )


def bind():
    # Resolve native imports from this verified installation and System32 only.
    core = c.CDLL(str(DIR/"Lossless.dll"), winmode=0x900)
    for name, args, result in (("Init",(STATUS,),B), ("UnInit",(),None),
                               ("Activate",(w.HWND,),B), ("ApplySettings",ARG_TYPES,None)):
        fn = getattr(core,name)
        fn.argtypes = args
        fn.restype = result
    return core


def send(kind, **data):
    print(json.dumps(dict(type=kind,**data),ensure_ascii=True,separators=(",",":")),flush=True)


def pump():
    msg = w.MSG()
    # Keep the STA responsive while retaining a bounded opportunity to stop.
    for _ in range(128):
        if not win.user.PeekMessageW(c.byref(msg),None,0,0,1):
            break
        if msg.message == 0x12:
            return False
        win.user.TranslateMessage(c.byref(msg))
        win.user.DispatchMessageW(c.byref(msg))
    return True


def stopped():
    # Parent owns stdin. A stop byte or a broken pipe always ends this session.
    import msvcrt
    pending = w.DWORD()
    handle = w.HANDLE(msvcrt.get_osfhandle(sys.stdin.fileno()))
    return not win.kernel.PeekNamedPipe(handle,None,0,None,c.byref(pending),None) or bool(pending.value)


def confirmed(hwnd,pid,demo,video=False):
    if not hwnd or not pid or win.user.GetForegroundWindow()!=hwnd or not win.window_geometry(hwnd,pid):
        return False
    if video:
        from framekite.video.browser_target import matches
        return not demo and matches(hwnd,pid)
    return pid==os.getppid() if demo else win.foreground_game(GAME)==(hwnd,pid)


def run(request):
    verify()
    ensure_no_client()
    probe = request is None
    if not probe:
        hwnd,pid,demo = request["hwnd"],request["pid"],request["demo"]
        video=request.get("video",False)
        if (any(type(x) is not int or x<=0 for x in (hwnd,pid)) or type(demo) is not bool
                or type(video) is not bool or (demo and video)):
            raise ValueError("无效的小黄鸭目标。")
        args = Options(**request["options"]).args()
        if stopped() or not confirmed(hwnd,pid,demo,video):
            raise RuntimeError("激活前目标窗口已切换，未启动小黄鸭。")
        if video:
            from framekite.video.browser_target import foreground,FocusGuard
            selected=foreground()
            if not selected or selected.target!=(hwnd,pid):
                raise RuntimeError("浏览器窗口已切换。")
    win.kernel.CreateMutexW.argtypes = (c.c_void_p,w.BOOL,w.LPCWSTR)
    win.kernel.CreateMutexW.restype = w.HANDLE
    c.set_last_error(0)
    mutex = win.kernel.CreateMutexW(None,False,MUTEX)
    if not mutex or c.get_last_error()==183:
        if mutex:
            win.kernel.CloseHandle(mutex)
        raise RuntimeError("另一个小黄鸭适配会话正在运行。")
    ole = c.WinDLL("ole32")
    ole.OleUninitialize.restype = None
    initialized = False
    bound = None
    try:
        win.user.SetProcessDpiAwarenessContext(w.HANDLE(-4))
        if ole.OleInitialize(None)<0:
            raise RuntimeError("无法初始化小黄鸭线程。")
        try:
            pump()
            core = bind()
            events = queue.SimpleQueue()
            @STATUS
            def status(code,window,iw,ih,ow,oh,resized,factor,error):
                nonlocal bound
                bound = window if code in (1,2) and not error else None
                events.put((code,window,iw,ih,ow,oh,bool(resized),factor,error))
            if not core.Init(status):
                raise RuntimeError("小黄鸭引擎初始化失败。")
            initialized = True
            if probe:
                send("ready",version="3.3.0.0")
                return
            core.ApplySettings(*args)
            if (stopped() or not confirmed(hwnd,pid,demo,video)
                    or (video and not selected.still_selected())):
                raise RuntimeError("等待期间目标窗口已改变，未启动捕获。")
            if not core.Activate(hwnd):
                raise RuntimeError("小黄鸭未接受目标窗口。")
            deadline = time.monotonic()+12
            active = False
            if video:
                guard=FocusGuard(selected,os.getpid())
            next_check = time.monotonic()+1
            while pump() and not stopped():
                if win.owner(hwnd)!=pid:
                    return
                if video:
                    focus=guard.state()
                    if focus=="pending":
                        win.user.MsgWaitForMultipleObjects(0,None,False,8,0x04FF)
                        continue
                    # On some builds this child sees its own presentation window
                    # (or no foreground HWND) even while the browser has focus.
                    # The controller monitors real foreground independently, owns
                    # the stop pipe, and never follows a change of window.
                    if focus not in ("active","handoff"):
                        reason={"other":"前台已经切换","changed":"网页标题已变化",
                                "hidden":"播放窗口已隐藏"}[focus]
                        raise RuntimeError("小黄鸭已停止，"+reason+"。")
                if time.monotonic()>=next_check:
                    ensure_no_client()
                    next_check = time.monotonic()+1
                while not events.empty():
                    code,window,iw,ih,ow,oh,resized,factor,error = events.get_nowait()
                    if error:
                        raise RuntimeError(f"小黄鸭无法处理窗口，错误码 {error}。")
                    if code in (1,2) and window and window!=hwnd:
                        raise RuntimeError("小黄鸭返回的目标与原窗口不符，已停止。")
                    if code==2:
                        if window!=hwnd or min(iw,ih,ow,oh)<1 or max(iw,ih,ow,oh)>32768:
                            raise RuntimeError("小黄鸭返回的目标或尺寸无效。")
                        active = True
                        send("active",width=iw,height=ih,scaled_width=ow,scaled_height=oh,
                             scale=factor,resized=resized)
                    elif code==1:
                        send("paused")
                    elif code==0 and active:
                        if video and selected.still_selected():
                            raise RuntimeError("小黄鸭结束了捕获。请关闭其他窗口捕获，或改用 RIFE。")
                        return
                if not active and time.monotonic()>deadline:
                    raise RuntimeError("等待小黄鸭输出超时，请保持目标窗口在前台。")
                win.user.MsgWaitForMultipleObjects(0,None,False,16,0x04FF)
            if video and not stopped() and selected.still_selected():
                raise RuntimeError("小黄鸭请求退出，未继续捕获。")
        finally:
            if initialized:
                # Activate is a toggle. Stop the verified session before releasing
                # the STA, letting its pending window teardown run on this thread.
                if not probe and bound==hwnd and win.owner(hwnd)==pid:
                    send("stopping")
                    core.Activate(hwnd)
                    send("deactivated")
                    until = time.monotonic()+1.2
                    while bound and time.monotonic()<until and pump():
                        win.user.MsgWaitForMultipleObjects(0,None,False,10,0x04FF)
                send("releasing")
                core.UnInit()
            ole.OleUninitialize()
    finally:
        win.kernel.CloseHandle(mutex)


if __name__=="__main__":
    win.kernel.SetErrorMode(0x8003)  # no system error dialogs on native failure
    try:
        if sys.argv[1:]==["--probe"]:
            run(None)
        elif sys.argv[1:]==["--session"]:
            run(json.loads(sys.stdin.buffer.readline(4096)))
        else:
            raise ValueError("此组件由图形面板启动。")
        send("closed")
    except Exception as exc:
        send("error", message=str(exc)[:250])
        raise SystemExit(1)
