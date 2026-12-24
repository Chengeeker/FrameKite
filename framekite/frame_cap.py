"""Load the optional frame-rate helper into a running game process.

Nothing here runs unless the user enabled the advanced page and turned the
option on. The module never scans for the game by name: the caller passes the
verified pid it already owns, so a stale or foreign process cannot be targeted.
"""
import ctypes
from ctypes import wintypes as w
import struct

from framekite import ASSETS
from framekite.advanced import FPS_MAX, FPS_MIN

STUB = ASSETS / "FrameCap.dll"
SHARED_NAME = r"Local\FrameKite.FrameCap.v1"

kernel = ctypes.WinDLL("kernel32", use_last_error=True)

kernel.OpenProcess.argtypes = (w.DWORD, w.BOOL, w.DWORD)
kernel.OpenProcess.restype = w.HANDLE
kernel.CloseHandle.argtypes = (w.HANDLE,)
kernel.VirtualAllocEx.argtypes = (w.HANDLE, ctypes.c_void_p, ctypes.c_size_t,
                                  w.DWORD, w.DWORD)
kernel.VirtualAllocEx.restype = ctypes.c_void_p
kernel.VirtualFreeEx.argtypes = (w.HANDLE, ctypes.c_void_p, ctypes.c_size_t, w.DWORD)
kernel.WriteProcessMemory.argtypes = (w.HANDLE, ctypes.c_void_p, ctypes.c_void_p,
                                      ctypes.c_size_t, ctypes.POINTER(ctypes.c_size_t))
kernel.GetModuleHandleW.argtypes = (w.LPCWSTR,)
kernel.GetModuleHandleW.restype = w.HMODULE
kernel.GetProcAddress.argtypes = (w.HMODULE, w.LPCSTR)
kernel.GetProcAddress.restype = ctypes.c_void_p
kernel.CreateRemoteThread.argtypes = (w.HANDLE, ctypes.c_void_p, ctypes.c_size_t,
                                      ctypes.c_void_p, ctypes.c_void_p, w.DWORD,
                                      ctypes.POINTER(w.DWORD))
kernel.CreateRemoteThread.restype = w.HANDLE
kernel.WaitForSingleObject.argtypes = (w.HANDLE, w.DWORD)
kernel.CreateFileMappingW.argtypes = (w.HANDLE, ctypes.c_void_p, w.DWORD, w.DWORD,
                                      w.DWORD, w.LPCWSTR)
kernel.CreateFileMappingW.restype = w.HANDLE
kernel.MapViewOfFile.argtypes = (w.HANDLE, w.DWORD, w.DWORD, w.DWORD, ctypes.c_size_t)
kernel.MapViewOfFile.restype = ctypes.c_void_p
kernel.UnmapViewOfFile.argtypes = (ctypes.c_void_p,)
kernel.UnmapViewOfFile.restype = w.BOOL

PROCESS_ALL = 0x1F0FFF
MEM_COMMIT_RESERVE = 0x3000
PAGE_READWRITE = 0x04
MEM_RELEASE = 0x8000
INFINITE = 0xFFFFFFFF

STATUS = {
    0: "尚未开始",
    1: "已生效",
    2: "无法读取游戏模块信息，可能不是原神客户端",
    3: "特征码不匹配，游戏版本可能已更新（当前适配 7.3）",
    4: "未找到帧率变量，游戏版本可能已更新",
    5: "写入帧率失败",
}
# The stub reports Idle until it finishes looking for the variable.
READY = 1


class Shared:
    """The 12-byte block the stub publishes its state through."""

    def __init__(self, name=SHARED_NAME):
        self.name = name
        self.handle = None
        self.view = None

    def open(self, size=12):
        self.close()
        handle = kernel.CreateFileMappingW(w.HANDLE(-1), None, PAGE_READWRITE, 0, size,
                                           self.name)
        if not handle:
            raise OSError(ctypes.get_last_error(), "无法创建共享内存")
        view = kernel.MapViewOfFile(handle, 0x000F001F, 0, 0, size)
        if not view:
            kernel.CloseHandle(handle)
            raise OSError(ctypes.get_last_error(), "无法映射共享内存")
        self.handle, self.view = handle, view
        # The mapping outlives a game restart: a previous session (or the game's
        # own copy) leaves the old status behind, and a fresh stub would read it
        # as "already applied" and never write. Always start from a clean block.
        ctypes.memset(self.view, 0, size)
        return self

    def _read(self):
        if not self.view:
            return None
        status, requested, applied = struct.unpack("<iii", ctypes.string_at(self.view, 12))
        return status, requested, applied

    @property
    def status(self):
        value = self._read()
        return value[0] if value else None

    def describe(self):
        value = self._read()
        if not value:
            return "未连接"
        status = value[0]
        return STATUS.get(status, f"未知状态 {status}")

    def request(self, fps):
        if not (FPS_MIN <= fps <= FPS_MAX):
            raise ValueError(f"帧率必须在 {FPS_MIN} 到 {FPS_MAX} 之间。")
        if not self.view:
            raise RuntimeError("共享内存尚未建立。")
        ctypes.memmove(self.view + 4, struct.pack("<i", fps), 4)

    def close(self):
        if self.view:
            kernel.UnmapViewOfFile(self.view)
            self.view = None
        if self.handle:
            kernel.CloseHandle(self.handle)
            self.handle = None

    def __enter__(self):
        return self.open()

    def __exit__(self, *_):
        self.close()


def available():
    """Whether the packaged stub exists for this build."""
    return STUB.is_file()


def load(pid, module):
    """Load one of our verified native modules into the game process.

    `module` is a pinned DLL next to FrameCap.dll (for example the in-game
    tools). The caller must have validated the module path and must own the
    pid it already connected to. Raises RuntimeError when loading fails.
    """
    if type(pid) is not int or pid <= 0:
        raise ValueError("目标进程无效。")
    process = None
    try:
        process = kernel.OpenProcess(PROCESS_ALL, False, pid)
        if not process:
            raise RuntimeError(f"无法打开游戏进程，系统错误 {ctypes.get_last_error()}。")
        path = str(module).encode("utf-16-le") + b"\x00\x00"
        size = len(path)
        remote = kernel.VirtualAllocEx(process, None, size, MEM_COMMIT_RESERVE, PAGE_READWRITE)
        if not remote:
            raise RuntimeError(f"无法在游戏进程内分配内存，系统错误 {ctypes.get_last_error()}。")
        try:
            written = ctypes.c_size_t()
            if not kernel.WriteProcessMemory(process, remote, path, size,
                                             ctypes.byref(written)) or written.value != size:
                raise RuntimeError("无法写入游戏进程内存。")
            k32 = kernel.GetModuleHandleW("kernel32.dll")
            load = kernel.GetProcAddress(k32, b"LoadLibraryW")
            if not load:
                raise RuntimeError("无法定位 LoadLibraryW。")
            thread = kernel.CreateRemoteThread(process, None, 0, load, remote, 0, None)
            if not thread:
                raise RuntimeError(f"无法在游戏进程内启动线程，系统错误 {ctypes.get_last_error()}。")
            try:
                kernel.WaitForSingleObject(thread, 15000)
            finally:
                kernel.CloseHandle(thread)
        finally:
            kernel.VirtualFreeEx(process, remote, 0, MEM_RELEASE)
    finally:
        if process:
            kernel.CloseHandle(process)


def inject(pid, fps):
    """Load the stub into the verified game process and request a frame limit.

    Returns the Shared block so the caller can report status. The caller owns
    it and must close it. Raises RuntimeError when the loader cannot start.
    """
    if not available():
        raise RuntimeError("本次构建没有包含帧率组件，请使用带 native 构建的版本。")
    if type(pid) is not int or pid <= 0:
        raise ValueError("目标进程无效。")
    if not (FPS_MIN <= fps <= FPS_MAX):
        raise ValueError(f"帧率必须在 {FPS_MIN} 到 {FPS_MAX} 之间。")

    # Create the block first so the stub finds it during its own attach.
    shared = Shared().open()
    try:
        # Publish the request before the stub loads: it reads the value as soon
        # as its worker finds the frame-limit variable, so writing afterwards
        # would race the first write.
        shared.request(fps)
        load(pid, STUB)
        shared.request(fps)  # Re-assert in case the game reset it during load.
        return shared
    except BaseException:
        shared.close()
        raise
