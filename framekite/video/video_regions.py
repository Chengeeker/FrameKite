"""Leave the browser's own subtitle/danmaku bands visible, without another capture."""
import ctypes as c
from ctypes import wintypes as w

from framekite import windows_api as win

gdi = c.WinDLL("gdi32", use_last_error=True)
gdi.CreateRectRgn.restype = w.HANDLE
gdi.CreateRectRgn.argtypes = (c.c_int,)*4
gdi.DeleteObject.argtypes = (w.HANDLE,)
gdi.GetRgnBox.argtypes = (w.HANDLE,c.POINTER(w.RECT))
win.user.SetWindowRgn.argtypes = (w.HWND,w.HANDLE,w.BOOL)
win.user.ShowWindowAsync.argtypes = (w.HWND, c.c_int)
win.user.GetWindowRgn.argtypes = (w.HWND,w.HANDLE)


def is_output(hwnd, pid, rife):
    cls=c.create_unicode_buffer(160)
    if not hwnd or not pid or win.owner(hwnd)!=pid or not win.user.GetClassNameW(hwnd,cls,len(cls)):
        return False
    # Only the presentation window in our own video child. Never the browser.
    return cls.value=="LosslessScaling" if not rife else cls.value.startswith("InterpolatItOverlay")


def cloaked(hwnd):
    # A DWM-cloaked swap chain can still have WS_VISIBLE and a valid client size.
    hidden=w.DWORD()
    return (win.dwm.DwmGetWindowAttribute(hwnd,14,c.byref(hidden),c.sizeof(hidden))==0
            and bool(hidden.value))


def find_output(pid, rife):
    matches=[]
    @c.WINFUNCTYPE(w.BOOL,w.HWND,w.LPARAM)
    def check(hwnd,_):
        if is_output(hwnd,pid,rife) and win.window_geometry(hwnd,pid):
            matches.append(hwnd)
        return True
    if win.user.EnumWindows(check,0) and len(matches)==1:
        return matches[0]


def bounds(hwnd):
    rect=w.RECT()
    if win.dwm.DwmGetWindowAttribute(hwnd,9,c.byref(rect),c.sizeof(rect))!=0:
        raise RuntimeError("无法核对视频输出位置。")
    return rect.left,rect.top,rect.right,rect.bottom


def aligned(source, output):
    """After a resize, confirm both DWM rectangles, including their origins."""
    try:
        return all(abs(a-b) <= 2 for a,b in zip(bounds(source), bounds(output)))
    except RuntimeError:
        return False


def protected_area(source,output,mode):
    if mode not in ("bottom","both"):
        raise ValueError("字幕保护模式无效。")
    if any(abs(a-b)>2 for a,b in zip(source,output)):
        raise RuntimeError("文字保护需要输出与原画重合。请全屏播放或关闭文字保护。")
    w,h=output[2]-output[0],output[3]-output[1]
    if w<320 or h<180:
        raise RuntimeError("请放大视频窗口。")
    return (0,round(h*.22) if mode=="both" else 0,w,round(h*.80))


def read_region(hwnd):
    region=gdi.CreateRectRgn(0,0,1,1)
    if not region:
        raise c.WinError(c.get_last_error())
    try:
        kind=win.user.GetWindowRgn(hwnd,region)
        if kind==0:
            return None
        box=w.RECT()
        if kind!=2 or gdi.GetRgnBox(region,c.byref(box))!=2:
            raise RuntimeError("输出窗口已使用自定义区域，请关闭文字保护。")
        return box.left,box.top,box.right,box.bottom
    finally:
        gdi.DeleteObject(region)


def withdraw_lossless(source, worker):
    """On resize, request that only our LS video child hide before it shuts down."""
    if worker.pid == source.pid or worker.process.poll() is not None:
        return
    output = find_output(worker.pid, False)
    if (output and output != source.hwnd and worker.process.poll() is None
            and is_output(output, worker.pid, False)):
        # Post SW_HIDE. Never wait on another process's window procedure.
        win.user.ShowWindowAsync(output, 0)


def live_top(output, pid, size):
    """Verify the worker left room for the browser's own scrolling comments."""
    width, height = size
    if is_output(output, pid, True):
        region = read_region(output)
        if region == (0, round(height * .22), width, height):
            return region
    raise RuntimeError("顶部弹幕区域未就绪，已回到浏览器原画。")


def apply(source, destination, worker_pid, rife, mode):
    if (worker_pid==source.pid or destination==source.hwnd or not source.still_selected()
            or not is_output(destination,worker_pid,rife)):
        raise RuntimeError("浏览器或输出窗口已切换，已取消文字保护。")
    area=protected_area(bounds(source.hwnd),bounds(destination),mode)
    current=read_region(destination)
    if current==area:
        return area
    if current is not None:
        raise RuntimeError("输出区域发生变化，请重新启动增强。")
    region=gdi.CreateRectRgn(*area)
    if not region:
        raise c.WinError(c.get_last_error())
    # Windows owns the region on success. It goes away with the private worker.
    if not is_output(destination,worker_pid,rife) or not win.user.SetWindowRgn(destination,region,True):
        gdi.DeleteObject(region)
        raise RuntimeError("无法保留原生文字区，请关闭文字保护。")
    if read_region(destination)!=area:
        raise RuntimeError("文字保护区域未生效。")
    return area
