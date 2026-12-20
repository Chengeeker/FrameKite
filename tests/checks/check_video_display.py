"""Display status and scoped playback request for the explicit foreground test only."""
from contextlib import contextmanager
import ctypes as c
from ctypes import wintypes as w
import threading
import time
import uuid

from framekite import windows_api as win

_subscriptions=[]


def display_state(timeout=1.0):
    # GUID_CONSOLE_DISPLAY_STATE. Windows immediately reports its current value.
    power=c.WinDLL("PowrProf.dll")
    setting=(c.c_ubyte*16).from_buffer_copy(uuid.UUID("6fe69556-704a-47a0-8f24-c28d936fda47").bytes_le)
    callback=c.WINFUNCTYPE(w.DWORD,c.c_void_p,w.DWORD,c.c_void_p)
    class Subscribe(c.Structure):
        _fields_=[("Callback",callback),("Context",c.c_void_p)]
    value=[]
    event=threading.Event()
    @callback
    def status(_,kind,data):
        if kind==0x8013 and data and c.string_at(data,16)==bytes(setting) and w.DWORD.from_address(data+16).value==4:
            value.append(w.DWORD.from_address(data+20).value)
            event.set()
        return 0
    opts=Subscribe(status,None)
    # Keep callback trampolines valid through deferred Win32 teardown.
    _subscriptions.append((opts,status,setting))
    notify=w.HANDLE()
    power.PowerSettingRegisterNotification.argtypes=(c.c_void_p,w.DWORD,c.c_void_p,c.POINTER(w.HANDLE))
    power.PowerSettingUnregisterNotification.argtypes=(w.HANDLE,)
    code=power.PowerSettingRegisterNotification(c.byref(setting),2,c.byref(opts),c.byref(notify))
    if code:
        raise c.WinError(code)
    try:
        event.wait(timeout)
        return value[-1] if value else None
    finally:
        power.PowerSettingUnregisterNotification(notify)


def request_on():
    # Target only a private, never-shown static control. No input simulation, no
    # broadcast, no settings writes. SC_MONITORPOWER (-1) requests display on.
    api=win.user
    api.CreateWindowExW.argtypes=(w.DWORD,w.LPCWSTR,w.LPCWSTR,w.DWORD,
                                 c.c_int,c.c_int,c.c_int,c.c_int,w.HWND,w.HMENU,w.HINSTANCE,c.c_void_p)
    api.CreateWindowExW.restype=w.HWND
    api.DestroyWindow.argtypes=(w.HWND,)
    api.SendMessageW.argtypes=(w.HWND,w.UINT,w.WPARAM,w.LPARAM)
    api.SendMessageW.restype=c.c_ssize_t
    window=api.CreateWindowExW(0,"STATIC","Video test",0x80000000,0,0,1,1,None,None,None,None)
    if not window:
        raise c.WinError(c.get_last_error())
    try:
        api.SendMessageW(window,0x0112,0xf170,-1)
    finally:
        api.DestroyWindow(window)


@contextmanager
def display_lease():
    """Scoped system and display requests. Releasing the last handle also revokes them."""
    class Reason(c.Structure):
        _fields_=[("version",w.ULONG),("flags",w.DWORD),("text",w.LPWSTR),("space",c.c_void_p*3)]
    api=win.kernel
    api.PowerCreateRequest.argtypes=(c.POINTER(Reason),)
    api.PowerCreateRequest.restype=w.HANDLE
    api.PowerSetRequest.argtypes=(w.HANDLE,c.c_int)
    api.PowerClearRequest.argtypes=(w.HANDLE,c.c_int)
    context=Reason(0,1,"浏览器视频增强测试正在比较画面和音轨")
    handle=api.PowerCreateRequest(c.byref(context))
    if not handle or handle==c.c_void_p(-1).value:
        raise c.WinError(c.get_last_error())
    held=[]
    try:
        for kind in (1,0):
            if not api.PowerSetRequest(handle,kind):
                raise c.WinError(c.get_last_error())
            held.append(kind)
        yield
    finally:
        for kind in reversed(held):
            api.PowerClearRequest(handle,kind)
        api.CloseHandle(handle)


@contextmanager
def playback_display(keep):
    if not keep:
        yield
        return
    with display_lease(),thread_display():
        yield


@contextmanager
def thread_display():
    request=win.kernel.SetThreadExecutionState
    request.argtypes=(w.DWORD,)
    request.restype=w.DWORD
    before=display_state()
    previous=request(0x80000003)
    if not previous:
        raise c.WinError(c.get_last_error())
    try:
        if before==0:
            time.sleep(.4)
            if display_state()==0:
                request_on()
        end=time.monotonic()+4
        while display_state()==0 and time.monotonic()<end:
            time.sleep(.25)
        on=display_state()
        print("display",before,"->",on,flush=True)
        if on!=1:
            raise RuntimeError("屏幕没有进入亮屏状态，已取消前台测试。")
        if before!=1:
            for _ in range(6):
                time.sleep(.25)
                request(0x00000002)
        if display_state()!=1:
            raise RuntimeError("屏幕重新熄灭，未打开测试窗口。")
        yield
    finally:
        if not request(previous|0x80000000):
            raise c.WinError(c.get_last_error())
        print("display released",flush=True)


if __name__=="__main__":
    print("Display state",display_state(),flush=True)
