"""An explicitly selected browser *window*, independent of the game's capture route."""
import ctypes as c
from ctypes import wintypes as w
from dataclasses import dataclass
import os
from pathlib import Path
import time

from framekite import windows_api as win

# Browser names are for the UI only. No arbitrary path from an imported preset.
INSTALLS = {
    "chrome": ("Chrome", "Chrome_WidgetWin_1", "Google/Chrome/Application/chrome.exe"),
    "edge": ("Edge", "Chrome_WidgetWin_1", "Microsoft/Edge/Application/msedge.exe"),
    "firefox": ("Firefox", "MozillaWindowClass", "Mozilla Firefox/firefox.exe"),
    "brave": ("Brave", "Chrome_WidgetWin_1", "BraveSoftware/Brave-Browser/Application/brave.exe"),
}
user = win.user
user.GetWindowTextW.argtypes = w.HWND, w.LPWSTR, c.c_int
user.GetWindowTextW.restype = c.c_int


def locations():
    result = {}
    for base in ("ProgramFiles", "ProgramFiles(x86)", "LocalAppData"):
        folder = os.environ.get(base)
        if not folder or not Path(folder).is_absolute():
            continue
        for key, (_, _, suffix) in INSTALLS.items():
            path = Path(folder)/suffix
            if path.resolve() == path and path.is_file():
                result[path] = key
    return result


def image_path(pid):
    handle = win.kernel.OpenProcess(0x1000, False, pid)
    if not handle:
        return None
    try:
        data, count = c.create_unicode_buffer(32768), w.DWORD(32768)
        if win.kernel.QueryFullProcessImageNameW(handle, 0, data, c.byref(count)):
            return Path(data.value)
    finally:
        win.kernel.CloseHandle(handle)
    return None


def caption_key(hwnd):
    # Retain only an ephemeral change detector. Never send, show or save tab titles.
    data = c.create_unicode_buffer(1024)
    size = user.GetWindowTextW(hwnd, data, len(data))
    return hash(data.value) if size else None


@dataclass(frozen=True)
class Browser:
    hwnd: int
    pid: int
    key: str
    path: Path
    geometry: tuple
    display: tuple
    caption: int | None

    @property
    def target(self):
        return self.hwnd, self.pid

    @property
    def name(self):
        return INSTALLS[self.key][0]

    @property
    def fullscreen(self):
        return all(abs(a-b) <= 2 for a,b in zip(self.geometry[:2], self.display))

    def same_page(self, other):
        """Pin the browser window and caption, allowing size and display changes."""
        return (isinstance(other, Browser) and self.caption is not None
                and self.target == other.target
                and self.key == other.key and self.path == other.path
                and self.caption == other.caption)

    def still_selected(self):
        return self.focus_state()=="active"

    def focus_state(self,worker=None):
        if win.owner(self.hwnd)!=self.pid or not user.IsWindowVisible(self.hwnd) or user.IsIconic(self.hwnd):
            return "hidden"
        if caption_key(self.hwnd)!=self.caption:
            return "changed"
        handle=user.GetForegroundWindow()
        if handle==self.hwnd:
            return "active"
        if not handle or (worker and win.owner(handle)==worker):
            return "handoff"
        return "other"


class FocusGuard:
    """Allow a transient focus gap while a pinned output is created, never retarget."""
    def __init__(self,source,worker=None):
        self.source=source
        self.worker=worker
        self.since=None
        self.start=time.monotonic()

    def state(self):
        state=self.source.focus_state(self.worker)
        now=time.monotonic()
        if state=="active":
            self.since=None
        elif state=="handoff" or (state=="other" and now-self.start<3):
            if self.since is None:
                self.since=now
            if now-self.since<(.22 if state=="handoff" else .11):
                return "pending"
        return state


def foreground(allowed=None, *, only="any"):
    hwnd = user.GetForegroundWindow()
    if not hwnd or user.GetAncestor(hwnd, 2) != hwnd:
        return None
    cls = c.create_unicode_buffer(128)
    if not user.GetClassNameW(hwnd, cls, len(cls)) or not any(
            cls.value == row[1] for row in INSTALLS.values()):
        return None
    pid = win.owner(hwnd)
    if not pid or pid == os.getpid():
        return None
    path = image_path(pid)
    key = (locations() if allowed is None else allowed).get(path)
    if not key or (only != "any" and key != only) or cls.value != INSTALLS[key][1]:
        return None
    geom = win.window_geometry(hwnd, pid)
    if not geom or geom.client_w < 320 or geom.client_h < 180:
        return None
    display = win.bounds(hwnd, None, True)[1]
    result = Browser(hwnd, pid, key, path, geom, display, caption_key(hwnd))
    if result.still_selected():
        return result
    return None


def matches(hwnd, pid):
    current = foreground()
    return current is not None and current.target == (hwnd, pid)


def wait_selected(cancel, *, only="any", requested=None, timeout=15):
    """Pin the foreground window, including its caption key across engine preflight."""
    allowed = locations()
    if not any(only in ("any", key) for key in allowed.values()):
        raise RuntimeError("没有找到支持的浏览器，请确认使用标准安装位置。")
    end = time.monotonic() + timeout
    candidate, since = None, 0
    while time.monotonic() < end:
        if cancel():
            return None
        current = foreground(allowed, only=only)
        if requested is not None:
            matches = ((current == requested or requested.same_page(current))
                       if isinstance(requested, Browser) else current and current.target == requested)
            if not matches:
                raise RuntimeError("播放窗口或页面已变化，请在目标页面重新启动。")
        if current is None or current != candidate:
            candidate, since = current, time.monotonic()
        elif time.monotonic()-since >= (.12 if requested else .45):
            return candidate
        time.sleep(.04)
    raise RuntimeError("未等到浏览器。先播放视频，再点开始并切回播放窗口。")
