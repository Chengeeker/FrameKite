"""Click-through, non-activating HUD. Only shown for the current foreground target."""
import time
from PySide6.QtCore import Qt, QRectF
from PySide6.QtGui import QColor, QPainter
from PySide6.QtWidgets import QWidget
from framekite.ui.qt_monitor import _font
from framekite.diagnostics.live_metrics import BASE_LABELS
from framekite import windows_api as win
from framekite import nv_desktop

win.user.ClientToScreen.argtypes = (win.w.HWND,win.c.POINTER(win.w.POINT))
win.user.SetWindowPos.argtypes = (win.w.HWND,win.w.HWND,win.c.c_int,win.c.c_int,
                                  win.c.c_int,win.c.c_int,win.w.UINT)
HWND_TOPMOST = -1


class FrameHud(QWidget):
    def __init__(self):
        super().__init__(None, Qt.Tool | Qt.FramelessWindowHint | Qt.WindowStaysOnTopHint |
                         Qt.WindowTransparentForInput | Qt.WindowDoesNotAcceptFocus | Qt.NoDropShadowWindowHint)
        self.setAttribute(Qt.WA_TranslucentBackground)
        self.setAttribute(Qt.WA_ShowWithoutActivating)
        self.setAttribute(Qt.WA_TransparentForMouseEvents)
        self.setAttribute(Qt.WA_QuitOnClose,False)
        self.setFixedSize(207,78)
        self.setWindowTitle("DLSS-G · 实时帧率")
        self.values = ("—",)*4
        self.base_label = "捕获"
        self.target = None
        self.rect_cache = None
        self.notice_until = 0.
        self.notice = ""
        # True while there is nothing to show. The window stays mapped so its
        # position in the topmost band never changes.
        self.blank = True

    def marked(self, text="已标记"):
        self.notice = text
        self.notice_until = time.monotonic()+2
        self.update()

    def position(self, target, corner, enabled, values, source="capture", *, scaled=False, worker_pid=None):
        # Never show/hide the window on a timer. Every ShowWindow and HideWindow
        # re-sorts the topmost band, and NVIDIA's overlay repaints each time,
        # which the user sees as constant flicker. The window is created once
        # and only its content is drawn or skipped, so its place in the band
        # never changes while the counter is running.
        visible = bool(enabled and target and values
                       and win.user.GetForegroundWindow()==target[0])
        if not visible:
            if self.blank is False:
                self.blank = True
                self.update()
            return
        self.blank = False
        hwnd,pid = target
        size = win.window_geometry(hwnd,pid)
        point = win.w.POINT(0,0)
        if not size or not win.user.ClientToScreen(hwnd,win.c.byref(point)):
            if self.blank is False:
                self.blank = True
                self.update()
            return
        text = tuple("—" if n is None else str(round(n)) for n in values)
        caption = BASE_LABELS.get(source, "实帧")
        if text != self.values or self.base_label != caption:
            self.base_label = caption
            self.values = text
            self.update()
        if not self.isVisible():
            self.show()
        dpr = self.devicePixelRatioF()
        gap = round(14*dpr)
        origin, area = (point.x, point.y), (size.client_w,size.client_h)
        if scaled:
            # Window fill moves the input window for cursor alignment. Keep the
            # counter anchored to the output monitor, including negative origins.
            try:
                origin, area = win.bounds(hwnd, None, True)
            except RuntimeError:
                if self.blank is False:
                    self.blank = True
                    self.update()
                return
        x = origin[0] + (area[0]-round(self.width()*dpr)-gap if corner&1 else gap)
        y = origin[1] + (area[1]-round(self.height()*dpr)-gap if corner&2 else gap)
        # Reorder only when the counter actually moved. Re-issuing SetWindowPos
        # on a timer re-sorts the entire topmost band, which the NVIDIA overlay
        # renders as constant flicker; the counter sits still for minutes at a
        # time, so there is nothing to re-assert.
        if self.rect_cache != (x,y):
            # Topmost without activation or resize. Coordinate space is physical
            # pixels, including a negative desktop origin.
            anchor = nv_desktop.hud_anchor(worker_pid)
            if anchor:
                win.user.SetWindowPos(int(self.winId()), anchor, x,y,0,0, 0x0010 | 0x0001)
            else:
                # No verified engine anchor exists, so do not force ourselves
                # above every other topmost window. Sliding in behind NVIDIA's
                # transparent desktop layer keeps the counter visible while no
                # longer pushing that overlay down and back, which it renders
                # as constant flicker.
                below = nv_desktop.topmost_below_nvidia()
                win.user.SetWindowPos(int(self.winId()), below or HWND_TOPMOST, x,y,0,0,
                                      0x0010 | 0x0001)
            self.rect_cache = x,y
            self.update()

    def paintEvent(self, event):
        if self.blank:
            return
        right = Qt.AlignRight | Qt.AlignVCenter
        with QPainter(self) as p:
            p.setRenderHint(QPainter.Antialiasing)
            p.setPen(Qt.NoPen)
            p.setBrush(QColor(11,24,25,224))
            p.drawRoundedRect(QRectF(0,0,self.width(),self.height()),10,10)
            p.setFont(_font(11,True,"Segoe UI"))
            p.setPen(QColor("#bed3ce"))
            p.drawText(QRectF(58,4,58,16),right,"FPS")
            p.drawText(QRectF(127,4,66,16),right,"1% LOW")
            badge = self.notice if time.monotonic() < self.notice_until else ""
            if badge:
                p.setPen(QColor("#ffdc9a"))
                p.setFont(_font(11,True))
                p.drawText(QRectF(13,4,55,16),Qt.AlignVCenter,badge)
            for row,caption,color in ((0,"补帧后","#79f2c5"),(1,self.base_label,"#edf6f4")):
                y = 20+row*26
                p.setPen(QColor(color))
                p.setFont(_font(13,True))
                p.drawText(QRectF(13,y,56,26),Qt.AlignVCenter,caption)
                p.setFont(_font(20,True,"Segoe UI"))
                p.drawText(QRectF(58,y,58,26),right,self.values[2*row])
                p.drawText(QRectF(127,y,66,26),right,self.values[2*row+1])
