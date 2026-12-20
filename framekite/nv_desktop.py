"""Keep our own output below NVIDIA App's existing desktop statistics layer.

No driver writes, injection, global hotkeys or changes to NVIDIA windows.
A verified Z order says nothing about which process NVIDIA is counting.
"""
import os
from pathlib import Path

from framekite.windows_api import c, w, user, kernel, owner


user.FindWindowW.argtypes = (w.LPCWSTR, w.LPCWSTR)
user.FindWindowW.restype = w.HWND
user.GetWindow.argtypes = (w.HWND, w.UINT)
user.GetWindow.restype = w.HWND
user.SetWindowPos.argtypes = (w.HWND, w.HWND, c.c_int, c.c_int, c.c_int, c.c_int, w.UINT)
GWL_EXSTYLE = -20
TOPMOST, TRANSPARENT, TOOLWINDOW, LAYERED = 8, 0x20, 0x80, 0x80000
PREVIOUS = 3  # GW_HWNDPREV
ORDER_ONLY = 0x0001 | 0x0002 | 0x0010 | 0x0200 | 0x4000  # no size/move/activation/owner changes, async
OUTPUT = ("SuperMotionOutput", "MFG SUPER MOTION Output")
DESKTOP = ("CEF-OSC-WIDGET", "NVIDIA GeForce Overlay DT")


def _visible(hwnd, required):
    return bool(hwnd and user.IsWindowVisible(hwnd) and not user.IsIconic(hwnd)
                and user.GetWindowLongW(hwnd, GWL_EXSTYLE) & required == required)


def desktop_anchor():
    """Match only the click-through desktop HUD, never the interactive Alt+Z menu."""
    hwnd = user.FindWindowW(*DESKTOP)
    if not _visible(hwnd, TOPMOST | TRANSPARENT | TOOLWINDOW | LAYERED):
        return None
    pid = owner(hwnd)
    handle = kernel.OpenProcess(0x1000, False, pid)  # QUERY_LIMITED_INFORMATION
    if not handle:
        return None
    try:
        name = c.create_unicode_buffer(1024)
        size = w.DWORD(len(name))
        if not kernel.QueryFullProcessImageNameW(handle, 0, name, c.byref(size)):
            return None
        expected = Path(os.environ.get("ProgramFiles", r"C:\Program Files")) / (
            "NVIDIA Corporation/NVIDIA App/CEF/NVIDIA Overlay.exe")
        if Path(name.value) == expected and owner(hwnd) == pid:
            return hwnd
    finally:
        kernel.CloseHandle(handle)


def _above(desktop, output):
    """Confirm relative order directly. A third window above both is irrelevant."""
    upper, lower = output, desktop
    barrier = False
    for _ in range(96):
        upper = user.GetWindow(upper, PREVIOUS) if upper else None
        if upper == desktop:
            return True
        lower = user.GetWindow(lower, PREVIOUS) if lower else None
        if lower == output:
            return None if barrier else False
        if not upper and not lower:
            return None
        if lower and user.IsWindowVisible(lower):
            barrier |= not (user.GetWindowLongW(lower, GWL_EXSTYLE) & TRANSPARENT)
    return None


def _output(worker_pid):
    if not worker_pid:
        return None
    out = user.FindWindowW(*OUTPUT)
    if _visible(out, TOPMOST | TOOLWINDOW | TRANSPARENT) and owner(out) == worker_pid:
        return out


def _same_monitor(anchor, out):
    screen = user.MonitorFromWindow(out, 0)
    return bool(screen and user.MonitorFromWindow(anchor, 0) == screen)


def hud_anchor(worker_pid):
    """Only put the local HUD below NVIDIA if it stays above our output."""
    out = _output(worker_pid)
    if not out:
        return None
    anchor = desktop_anchor()
    if anchor and _same_monitor(anchor, out) and _above(anchor, out) is True:
        return anchor


def maintain(target, worker_pid):
    """Only lower the known output of our live child. Verify on the next tick."""
    hwnd, pid = target
    if not worker_pid or not hwnd or user.GetForegroundWindow() != hwnd or owner(hwnd) != pid:
        return None
    out = _output(worker_pid)
    if not out:
        return None
    anchor = desktop_anchor()
    if not anchor:
        return "missing"
    if not _same_monitor(anchor, out):
        return "other_screen"
    above = _above(anchor, out)
    if above is not False:
        return "above" if above else "unverified"
    if (owner(out) != worker_pid or user.FindWindowW(*OUTPUT) != out or
            user.GetForegroundWindow() != hwnd or not _visible(anchor, TOPMOST | TRANSPARENT)):
        return None
    return "pending" if user.SetWindowPos(out, anchor, 0, 0, 0, 0, ORDER_ONLY) else "blocked"
