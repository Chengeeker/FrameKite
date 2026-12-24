"""Only query the game's image path/window. Module inspection is for our own worker."""
import ctypes as c
from ctypes import wintypes as w
import os
from pathlib import Path
from typing import NamedTuple

kernel = c.WinDLL("kernel32", use_last_error=True)
user = c.WinDLL("user32", use_last_error=True)
dwm = c.WinDLL("dwmapi", use_last_error=True)
kernel.OpenProcess.restype = w.HANDLE
kernel.CloseHandle.argtypes = (w.HANDLE,)
kernel.QueryFullProcessImageNameW.argtypes = (w.HANDLE, w.DWORD, w.LPWSTR, c.POINTER(w.DWORD))
kernel.K32EnumProcessModules.argtypes = (w.HANDLE, c.POINTER(w.HMODULE), w.DWORD, c.POINTER(w.DWORD))
kernel.K32GetModuleFileNameExW.argtypes = (w.HANDLE, w.HMODULE, w.LPWSTR, w.DWORD)
kernel.GetCurrentThreadId.argtypes = ()
kernel.GetCurrentThreadId.restype = w.DWORD
user.GetForegroundWindow.restype = w.HWND
user.RegisterHotKey.argtypes = (w.HWND,c.c_int,w.UINT,w.UINT)
user.UnregisterHotKey.argtypes = (w.HWND,c.c_int)
user.GetAncestor.restype = w.HWND
user.GetAncestor.argtypes = (w.HWND, w.UINT)
user.GetWindowThreadProcessId.argtypes = (w.HWND, c.POINTER(w.DWORD))
user.GetClassNameW.argtypes = (w.HWND, w.LPWSTR, c.c_int)
user.GetClientRect.argtypes = (w.HWND, c.POINTER(w.RECT))
user.GetWindowRect.argtypes = (w.HWND, c.POINTER(w.RECT))
user.IsWindowVisible.argtypes = (w.HWND,)
user.IsIconic.argtypes = (w.HWND,)
user.GetWindowLongW.argtypes = (w.HWND, c.c_int)
user.GetWindowLongW.restype = w.LONG
user.MonitorFromWindow.argtypes = (w.HWND, w.DWORD)
user.MonitorFromWindow.restype = w.HANDLE
user.GetMonitorInfoW.argtypes = (w.HANDLE, c.c_void_p)
user.ClientToScreen.argtypes = (w.HWND, c.POINTER(w.POINT))
user.SetForegroundWindow.argtypes = (w.HWND,)
user.SetForegroundWindow.restype = w.BOOL
user.ShowWindow.argtypes = (w.HWND, c.c_int)
user.ShowWindow.restype = w.BOOL
user.BringWindowToTop.argtypes = (w.HWND,)
user.BringWindowToTop.restype = w.BOOL
user.AttachThreadInput.argtypes = (w.DWORD, w.DWORD, w.BOOL)
user.AttachThreadInput.restype = w.BOOL
user.GetWindowThreadProcessId.restype = w.DWORD
_ENUM_PROC = c.WINFUNCTYPE(w.BOOL, w.HWND, w.LPARAM)
user.EnumWindows.argtypes = (_ENUM_PROC, w.LPARAM)
user.EnumWindows.restype = w.BOOL
dwm.DwmGetWindowAttribute.argtypes = (w.HWND, w.DWORD, c.c_void_p, w.DWORD)
dwm.DwmGetWindowAttribute.restype = w.LONG

DWMWA_EXTENDED_FRAME_BOUNDS = 9
GWL_STYLE = -16
FRAME_STYLE = 0x00C00000 | 0x00040000  # WS_CAPTION | WS_THICKFRAME


class _Monitor(c.Structure):
    _fields_ = [("size", w.DWORD), ("screen", w.RECT), ("work", w.RECT), ("flags", w.DWORD)]


def bounds(hwnd, size, monitor):
    """Return desktop origin and physical pixel extent for the client or its monitor."""
    if monitor:
        info = _Monitor(c.sizeof(_Monitor))
        if not user.GetMonitorInfoW(user.MonitorFromWindow(hwnd, 2), c.byref(info)):
            raise RuntimeError("无法确定游戏所在屏幕。")
        rect = info.screen
        return (rect.left, rect.top), (rect.right - rect.left, rect.bottom - rect.top)
    origin = w.POINT()
    if not user.ClientToScreen(hwnd, c.byref(origin)):
        raise RuntimeError("无法确定游戏窗口位置。")
    return (origin.x, origin.y), size


def check_profile():
    # The upstream default removes its own pre-existing preset profile. Never let it
    # do that. Only initialize, load, look up and destroy the read-only DRS session.
    nv = c.CDLL(str(Path(os.environ["SystemRoot"]) / "System32" / "nvapi64.dll"))
    query = nv.nvapi_QueryInterface
    query.argtypes, query.restype = (c.c_uint,), c.c_void_p
    ptr = c.c_void_p

    def api(index, *args):
        address = query(index)
        if not address:
            raise RuntimeError("NVAPI 接口不可用，无法确认驱动配置。")
        return c.CFUNCTYPE(c.c_int, *args)(address)

    session, profile = ptr(), ptr()
    if api(0x0150E828)() or api(0x0694D52E, c.POINTER(ptr))(c.byref(session)):
        raise RuntimeError("无法建立 NVIDIA 驱动配置查询会话。")
    try:
        if api(0x375DBD6B, ptr)(session):
            raise RuntimeError("无法读取 NVIDIA 驱动配置。")
        lookup = api(0x7E4A9A0B, ptr, c.c_wchar_p, c.POINTER(ptr))
        status = lookup(session, "MFG SUPER MOTION engine", c.byref(profile))
        if status == 0:
            raise RuntimeError("检测到已有的 MFG SUPER MOTION engine 驱动配置。为保留它，已取消启动。")
        if status != -163:  # NVAPI_PROFILE_NOT_FOUND
            raise RuntimeError(f"无法确认引擎驱动配置，NVAPI 错误 {status}。")
    finally:
        api(0xDAD9CFF8, ptr)(session)


def owner(hwnd):
    pid = w.DWORD()
    user.GetWindowThreadProcessId(hwnd, c.byref(pid))
    return pid.value


class WindowGeometry(NamedTuple):
    client_w: int
    client_h: int
    frame_w: int
    frame_h: int
    style: int


def window_geometry(hwnd, pid) -> WindowGeometry | None:
    """Read client and visible frame sizes without tracking desktop position."""
    if not hwnd or not pid or owner(hwnd) != pid:
        return None
    if not user.IsWindowVisible(hwnd) or user.IsIconic(hwnd):
        return None
    client, frame = w.RECT(), w.RECT()
    if not user.GetClientRect(hwnd, c.byref(client)):
        return None
    # DWM omits invisible resize borders, matching the WGC window bounds.
    hr = dwm.DwmGetWindowAttribute(hwnd, DWMWA_EXTENDED_FRAME_BOUNDS,
                                   c.byref(frame), c.sizeof(frame))
    if hr != 0 and not user.GetWindowRect(hwnd, c.byref(frame)):
        return None
    sizes = (client.right - client.left, client.bottom - client.top,
             frame.right - frame.left, frame.bottom - frame.top)
    if min(sizes) <= 0:
        return None
    c.set_last_error(0)
    style = user.GetWindowLongW(hwnd, GWL_STYLE)
    if (not style and c.get_last_error()) or owner(hwnd) != pid:
        return None
    return WindowGeometry(*sizes, style & FRAME_STYLE)


def game_windows(executable):
    """List (hwnd, pid) pairs for the real game window, whatever is in front.

    `foreground_game` only reports the window that already has focus, which is
    never true right after the user clicks a button in our own panel. This walks
    the top-level windows instead so the caller can raise the right one.
    """
    found = []
    wanted = os.path.normcase(os.path.abspath(str(executable)))

    @_ENUM_PROC
    def visit(hwnd, _):
        if not user.IsWindowVisible(hwnd):
            return True
        name = c.create_unicode_buffer(128)
        if not user.GetClassNameW(hwnd, name, len(name)) or name.value != "UnityWndClass":
            return True
        pid = owner(hwnd)
        if not pid:
            return True
        process = kernel.OpenProcess(0x1000, False, pid)
        if not process:
            return True
        try:
            buf = c.create_unicode_buffer(32768)
            size = w.DWORD(len(buf))
            if (kernel.QueryFullProcessImageNameW(process, 0, buf, c.byref(size))
                    and os.path.normcase(os.path.abspath(buf.value)) == wanted):
                found.append((int(hwnd), pid))
        finally:
            kernel.CloseHandle(process)
        return True

    user.EnumWindows(visit, 0)
    return found


def foreground_game(executable):
    hwnd = user.GetForegroundWindow()
    name, rect = c.create_unicode_buffer(128), w.RECT()
    if not hwnd or not user.GetClassNameW(hwnd, name, len(name)) or name.value != "UnityWndClass":
        return None
    if not user.GetClientRect(hwnd, c.byref(rect)) or rect.right < 640 or rect.bottom < 360:
        return None
    pid = owner(hwnd)
    process = kernel.OpenProcess(0x1000, False, pid)  # PROCESS_QUERY_LIMITED_INFORMATION
    if not process:
        return None
    try:
        buf = c.create_unicode_buffer(32768)
        size = w.DWORD(len(buf))
        if kernel.QueryFullProcessImageNameW(process, 0, buf, c.byref(size)):
            # Windows paths are case-insensitive, and the kernel reports the
            # on-disk casing, which need not match how the caller spelled the
            # path. Compare normalised forms so a case difference cannot make a
            # running game look absent.
            if _same_file(buf.value, executable) and owner(hwnd) == pid:
                return hwnd, pid
    finally:
        kernel.CloseHandle(process)
    return None


def _same_file(actual, expected):
    """Compare two paths the way Windows does: case- and separator-insensitive."""
    try:
        left = os.path.normcase(os.path.abspath(actual))
        right = os.path.normcase(os.path.abspath(str(expected)))
    except (OSError, ValueError):
        return False
    return left == right


SW_RESTORE = 9


def activate(hwnd, pid):
    """Bring the game window forward and confirm it became the foreground one.

    Windows only lets the foreground application change focus, so attach our
    input queue to the current foreground thread for the duration of the call.
    The result is verified rather than assumed.
    """
    if not hwnd or not pid or owner(hwnd) != pid:
        return False
    try:
        if user.IsIconic(hwnd):
            user.ShowWindow(hwnd, SW_RESTORE)
        foreground = user.GetForegroundWindow()
        if foreground == hwnd:
            return True
        ours = kernel.GetCurrentThreadId()
        theirs = w.DWORD()
        if foreground:
            user.GetWindowThreadProcessId(foreground, c.byref(theirs))
        theirs = theirs.value
        attached = bool(theirs and theirs != ours
                        and user.AttachThreadInput(ours, theirs, True))
        try:
            user.BringWindowToTop(hwnd)
            user.SetForegroundWindow(hwnd)
        finally:
            if attached:
                user.AttachThreadInput(ours, theirs, False)
        return user.GetForegroundWindow() == hwnd
    except OSError:
        return False


def worker_runtime(child):
    """Return the DLSS-G runtime path actually mapped by this child, if present."""
    if child.poll() is not None:
        return None
    handle = kernel.OpenProcess(0x410, False, child.pid)
    if not handle:
        return None
    try:
        modules, used = (w.HMODULE * 1024)(), w.DWORD()
        if not kernel.K32EnumProcessModules(handle, modules, c.sizeof(modules), c.byref(used)):
            return None
        path = c.create_unicode_buffer(1024)
        for module in modules[:used.value // c.sizeof(w.HMODULE)]:
            if kernel.K32GetModuleFileNameExW(handle, module, path, len(path)):
                if path.value.lower().endswith(r"\nvngx_dlssg.dll"):
                    return Path(path.value)
    finally:
        kernel.CloseHandle(handle)
    return None


def stop_requested():
    msg = w.MSG()
    return bool(user.PeekMessageW(c.byref(msg), None, 0x312, 0x312, 1))  # WM_HOTKEY
