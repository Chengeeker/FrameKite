"""Foreground-only movement hint for smart buffering and image protection.

No input injection or hooks. Only relative mouse displacement is consumed. The
engine's image-based guard handles changes regardless of input device.
"""
from collections import deque
import ctypes as c
from ctypes import wintypes as w
import math

from framekite.windows_api import user

class _Device(c.Structure):
    _fields_ = [("page",w.WORD), ("usage",w.WORD), ("flags",w.DWORD), ("target",w.HWND)]


class _Header(c.Structure):
    _fields_ = [("kind",w.DWORD), ("size",w.DWORD), ("device",w.HANDLE), ("param",w.WPARAM)]


class _Mouse(c.Structure):
    _fields_ = [("header",_Header), ("flags",w.WORD), ("_reserved",c.c_byte*10),
                ("dx",w.LONG), ("dy",w.LONG), ("_extra",w.DWORD)]


user.CreateWindowExW.argtypes = (w.DWORD,w.LPCWSTR,w.LPCWSTR,w.DWORD,c.c_int,c.c_int,c.c_int,c.c_int,
                                 w.HWND,w.HMENU,w.HINSTANCE,w.LPVOID)
user.CreateWindowExW.restype = w.HWND
user.DestroyWindow.argtypes = (w.HWND,)
user.RegisterRawInputDevices.argtypes = (c.POINTER(_Device),w.UINT,w.UINT)
user.GetRawInputBuffer.argtypes = (w.LPVOID,c.POINTER(w.UINT),w.UINT)
user.GetRawInputBuffer.restype = w.UINT
user.GetRegisteredRawInputDevices.argtypes = (c.POINTER(_Device),c.POINTER(w.UINT),w.UINT)
user.GetRegisteredRawInputDevices.restype = w.UINT


class MouseSpeed:
    """Buffered reads from a message-only window on the controller thread."""
    def __init__(self):
        self.hwnd = None
        self.buffer = (_Mouse*256)()

    def open(self):
        # Raw mouse registration is process-wide. Leave an existing owner alone.
        registered = (_Device*64)()
        count = w.UINT(len(registered))
        n = user.GetRegisteredRawInputDevices(registered,c.byref(count),c.sizeof(_Device))
        if n > len(registered) or any(d.page==1 and d.usage in (0,2) for d in registered[:n]):
            raise OSError("鼠标输入已被本面板的其他组件使用")
        hwnd = user.CreateWindowExW(0,"STATIC",None,0,0,0,0,0,-3,None,None,None)
        if not hwnd:
            raise c.WinError()
        device = _Device(1,2,0x100,hwnd)  # Generic Desktop / Mouse / RIDEV_INPUTSINK
        if not user.RegisterRawInputDevices(c.byref(device),1,c.sizeof(device)):
            error = c.WinError()
            user.DestroyWindow(hwnd)
            raise error
        self.hwnd = hwnd

    def read(self):
        size = w.UINT(c.sizeof(self.buffer))
        n = user.GetRawInputBuffer(self.buffer,c.byref(size),c.sizeof(_Header))
        if n>len(self.buffer):
            raise c.WinError()
        distance = 0
        for i in range(n):
            m = self.buffer[i]
            if m.header.size != c.sizeof(_Mouse) or m.header.kind != 0:
                raise OSError("未知的输入数据格式")
            if not (m.flags & 1):  # Ignore absolute devices.
                distance += math.hypot(m.dx,m.dy)
        return distance

    def close(self):
        if self.hwnd:
            device = _Device(1,2,1,None)  # RIDEV_REMOVE
            user.RegisterRawInputDevices(c.byref(device),1,c.sizeof(device))
            user.DestroyWindow(self.hwnd)
            self.hwnd = None


class TurnGuard:
    """Observe fast movement without access to the native command pipe."""
    def __init__(self):
        self.sensor = MouseSpeed()
        self.failed = False
        self.active = False
        self.samples = deque()
        self.release = 0.
        self.prearm = 0.
        self.next_read = 0.

    def speed(self, now, distance):
        self.samples.append((now,distance))
        while self.samples and self.samples[0][0] < now-.05:
            self.samples.popleft()
        # Enter on a quick movement. Require a quiet interval before release,
        # so a direction reversal will not keep toggling the buffer.
        travel = sum(d for _,d in self.samples)
        if travel >= 8:
            self.prearm = now+.28
        if travel >= (24 if self.active else 64):
            self.release = now+.42
        return now < self.release

    @staticmethod
    def eligible(settings):
        """Whether a smart-buffer session can use the foreground movement hint."""
        return bool(settings["guard"] and not settings["adaptive"] and settings["multiplier"] > 2)

    def update(self, now, applied, foreground, meter, *, monitor=True):
        enabled = monitor and foreground and not self.failed and self.eligible(applied)
        moving = False
        if enabled:
            if now < self.next_read:
                return
            self.next_read = now+.008
            try:
                if not self.sensor.hwnd:
                    self.sensor.open()
                    self.sensor.read()  # Drop queued input after a focus change.
                moving = self.speed(now,self.sensor.read())
            except OSError:
                self.failed = True
                self.close()
                meter.report("warning",message="鼠标移动检测不可用，继续按画面变化保护。")
        else:
            self.close()
        if moving != self.active:
            self.active = moving
            meter.report("turn",active=moving,multiplier=applied["multiplier"])

    def close(self):
        self.sensor.close()
        self.samples.clear()
        self.prearm = self.release = self.next_read = 0.
