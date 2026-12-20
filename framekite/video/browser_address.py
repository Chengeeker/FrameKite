"""One-shot, read-only Windows UI Automation query for the selected browser.

The provider can block, so it lives in a short-lived child. Only the normalized
host travels back over an anonymous pipe. Never focus an edit box, read other
tabs, simulate input, touch the clipboard or pass an address on a command line.
"""
import ctypes as c
from ctypes import wintypes as w
from pathlib import Path
import subprocess
import sys
import time
from uuid import UUID

if __name__ == "__main__" and not __package__:
    sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from framekite.video.video_sites import hostname, rule_host

PTR = c.c_void_p
REF = c.byref
USER = c.WinDLL("user32")
USER.GetForegroundWindow.restype = w.HWND
USER.GetWindowThreadProcessId.argtypes = (w.HWND, c.POINTER(w.DWORD))
OLE = c.OleDLL("ole32")
OLE.CoUninitialize.restype = None  # void, unlike HRESULT-returning COM entry points
AUT = c.WinDLL("oleaut32")
AUT.SysAllocString.argtypes = (w.LPCWSTR,)
AUT.SysAllocString.restype = PTR
AUT.VariantClear.argtypes = (PTR,)
AUT.SysStringLen.argtypes = (PTR,)
AUT.SysStringLen.restype = c.c_uint


class Value(c.Union):
    _fields_ = [("integer", c.c_long), ("string", PTR), ("storage", PTR * 2)]


class Variant(c.Structure):
    _fields_ = [("vt", w.WORD), ("reserved", w.WORD * 3), ("value", Value)]


def guid(value):
    return (c.c_byte * 16).from_buffer_copy(UUID(value).bytes_le)


def invoke(obj, index, *args):
    """COM method indices from UIAutomationClient.h, including IUnknown."""
    fn = c.cast(obj, c.POINTER(c.POINTER(PTR)))[0][index]
    call = c.WINFUNCTYPE(c.c_long, PTR, *(kind for kind, _ in args))(fn)
    if call(obj, *(arg for _, arg in args)) < 0:
        raise OSError("UI Automation unavailable")


def selected(hwnd, pid):
    owner = w.DWORD()
    return (USER.GetForegroundWindow() == hwnd
            and USER.GetWindowThreadProcessId(hwnd, REF(owner)) and owner.value == pid)


def _document_or_bar(current, key, first, address):
    # Chromium sometimes exposes Document before its Value provider. Retry
    # within this one helper and its existing timeout, never poll during play.
    for attempt in range(2):
        if not current():
            return ""
        try:
            doc = first(30003, 50030)
            value = address(doc, False) if doc else None
        except OSError:
            value = None  # Accessibility tree was rebuilt while entering fullscreen.
        if value is not None:
            # An explicit non-web / invalid address is final. Do not substitute
            # a page title, subframe, search query or a previously visited host.
            return value if current() else ""
        if not attempt:
            time.sleep(.09)
    if key in ("chrome", "edge", "brave") and current():
        bar = first(30012, "OmniboxViewViews")
        if bar and current():
            return address(bar, True) or ""
    return ""


def read_host(hwnd, pid, key):
    """Read the visible top-level document value, including in player fullscreen."""
    if not selected(hwnd, pid):
        return ""
    refs = []

    def result(obj, index, *args):
        out = PTR()
        invoke(obj, index, *args, (PTR, REF(out)))
        if out.value:
            refs.append(out)
        return out

    def condition(prop, expected):
        v = Variant()
        if isinstance(expected, str):
            v.vt = 8  # VT_BSTR
            v.value.string = AUT.SysAllocString(expected)
        else:
            v.vt = 11 if type(expected) is bool else 3  # VT_BOOL / VT_I4
            v.value.integer = int(expected)
        try:
            return result(automation, 23, (c.c_int, prop), (Variant, v))
        finally:
            AUT.VariantClear(REF(v))

    def first(prop, expected):
        query = condition(prop, expected)
        shown = condition(30022, False)  # IsOffscreen
        match = result(automation, 25, (PTR, query), (PTR, shown))
        return result(root, 5, (c.c_int, 4), (PTR, match))  # FindFirst / Descendants

    def address(element, bare):
        for prop in (30045, 30093):  # Value.Value, LegacyIAccessible.Value
            if not selected(hwnd, pid):
                break
            v = Variant()
            try:
                invoke(element, 10, (c.c_int, prop), (PTR, REF(v)))
                if v.vt == 8 and v.value.string:
                    raw = c.wstring_at(v.value.string, min(32769, AUT.SysStringLen(v.value.string)))
                    if raw.strip():
                        return hostname(raw, bare=bare)
            except OSError:
                # Some providers expose only LegacyIAccessible.Value.
                continue
            finally:
                AUT.VariantClear(REF(v))
        return None  # No value yet. Distinct from an explicitly rejected URL.

    OLE.CoInitializeEx(None, 0)
    try:
        automation = PTR()
        OLE.CoCreateInstance(REF(guid("e22ad333-b25f-460c-83d0-0581107395c9")), None, 1,
                             REF(guid("30cbe57d-d9d0-452a-ab13-7ac5ac4825ee")), REF(automation))
        refs.append(automation)
        root = result(automation, 6, (w.HWND, hwnd))
        if not root:
            return ""
        return _document_or_bar(lambda: selected(hwnd, pid), key, first, address)
    finally:
        for obj in reversed(refs):
            invoke(obj, 2)  # Release
        OLE.CoUninitialize()


def selected_host(browser):
    if not browser.still_selected():
        return ""
    try:
        probe = subprocess.run(
            [sys.executable, "-I", "-S", "-B", str(Path(__file__).resolve()),
             str(browser.hwnd), str(browser.pid), browser.key],
            stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
            creationflags=subprocess.CREATE_NO_WINDOW, timeout=1.35)
        if not probe.returncode and browser.still_selected() and len(probe.stdout) <= 253:
            value = probe.stdout.decode("ascii")
            if rule_host(value) == value:
                return value
    except (OSError, subprocess.TimeoutExpired, ValueError):
        pass
    return ""


if __name__ == "__main__":
    window, process, browser_key = sys.argv[1:]
    handle, owner_pid = int(window), int(process)
    try:
        host = read_host(handle, owner_pid, browser_key)
        if host and selected(handle, owner_pid):
            sys.stdout.buffer.write(host.encode("ascii"))
    except (OSError, ValueError):
        sys.exit(1)
