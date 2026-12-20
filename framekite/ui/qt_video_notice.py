"""A click-through video status window. The main panel may be minimized."""
import time

from PySide6.QtCore import Qt, QRectF
from PySide6.QtGui import QColor, QPainter, QPen
from PySide6.QtWidgets import QApplication, QFrame, QLabel, QVBoxLayout

from framekite import windows_api as win
from framekite.ui.qt_style import ACCENT, WARM


class VideoNotice(QFrame):
    def __init__(self, panel):
        # Windows hides owned tool windows with their owner. Keep only a lifetime
        # connection to the panel, never activate this window or take input.
        super().__init__(None, Qt.Tool | Qt.FramelessWindowHint | Qt.WindowStaysOnTopHint |
                         Qt.WindowTransparentForInput | Qt.WindowDoesNotAcceptFocus |
                         Qt.NoDropShadowWindowHint)
        panel.destroyed.connect(self.deleteLater)
        self.setWindowTitle("FrameKite · 视频状态")
        for flag in (Qt.WA_ShowWithoutActivating, Qt.WA_TransparentForMouseEvents,
                     Qt.WA_TranslucentBackground):
            self.setAttribute(flag)
        self.setAttribute(Qt.WA_QuitOnClose, False)
        body = QVBoxLayout(self)
        body.setSpacing(4)
        self.title = QLabel()
        self.title.setObjectName("status")
        self.message = QLabel()
        self.message.setObjectName("videoNote")
        for label in (self.title, self.message):
            label.setTextFormat(Qt.PlainText)
            label.setWordWrap(True)
            body.addWidget(label)
        self.source = None
        self.until = 0
        self.live = None
        self.small = False
        self.raised_at = 0
        self.color = ACCENT

    def paintEvent(self, event):
        with QPainter(self) as painter:
            painter.setRenderHint(QPainter.Antialiasing)
            painter.setBrush(QColor(11, 27, 29, 235))
            painter.setPen(QPen(QColor(81, 107, 109, 155), 1))
            painter.drawRoundedRect(QRectF(self.rect()).adjusted(.5, .5, -.5, -.5), 10, 10)
            painter.setPen(Qt.NoPen)
            painter.setBrush(QColor(self.color))
            y = (self.height()-7)/2 if self.small else 18
            painter.drawEllipse(QRectF(12, y, 7, 7))

    def clear(self):
        self.live = None
        self.source = None
        self.until = 0
        self.hide()

    def display(self, hwnd, title, detail, warn=False, *, seconds=None):
        self.clear()
        if not hwnd or win.user.GetForegroundWindow() != hwnd:
            return
        self.source = hwnd
        self.until = time.monotonic() + (seconds if seconds is not None else (6 if warn else 4))
        self._draw(title, detail, warn)

    def revise(self, title, detail, warn=False):
        # Refresh live values without hiding, flashing or extending the intro.
        if self.source and not self.small and time.monotonic() < self.until:
            self._draw(title, detail, warn)

    def compact(self, text, warn=False):
        new = (text, warn)
        if self.live == new:
            return
        self.live = new
        if self.source and time.monotonic() >= self.until:
            self._draw(text, "", warn)

    def _area(self):
        (x, y), (w, h) = win.bounds(self.source, None, True)
        # Use the visible intersection, in physical pixels, even on mixed-DPI displays.
        left, top, right, bottom = x, y, x+w, y+h
        client = win.w.RECT()
        if win.user.GetClientRect(self.source, win.c.byref(client)):
            (cx, cy), _ = win.bounds(self.source, None, False)
            left, top = max(x, cx), max(y, cy)
            right, bottom = min(right, cx+client.right), min(bottom, cy+client.bottom)
        screen = next((s for s in QApplication.screens()
                       if s.geometry().topLeft().toTuple() == (x, y)), self.screen())
        return left, top, right-left, bottom-top, screen

    def _draw(self, title, detail, warn):
        if not self.source or win.user.GetForegroundWindow() != self.source:
            self.clear()
            return
        try:
            left, top, width, height, screen = self._area()
        except RuntimeError:
            self.clear()
            return
        if width < 160 or height < 80:
            self.clear()
            return
        if self.screen() != screen:
            self.setScreen(screen)
        self.color = WARM if warn else ACCENT
        self.small = not detail
        self.title.setText(title)
        style = "color:"+self.color+("; font-size:13px" if self.small else "")
        if self.title.styleSheet() != style:
            self.title.setStyleSheet(style)
        self.message.setText(detail)
        self.message.setVisible(not self.small)
        pad = 6 if self.small else 11
        self.layout().setContentsMargins(27, pad, 13, pad)
        dpi = screen.devicePixelRatio()
        available = max(100, int(width / dpi)-24)
        desired = self.title.fontMetrics().horizontalAdvance(title)+46 if self.small else 388
        self.setFixedWidth(min(desired, available))
        self.layout().invalidate()
        self.setFixedHeight(max(31 if self.small else 66, self.layout().totalHeightForWidth(self.width())))
        self.show()
        self._place(left, top, dpi)
        self.update()

    def _place(self, left, top, dpi):
        if QApplication.platformName() == "windows":
            # The worker creates its own topmost output after the connecting card.
            # Reassert Z order without focus, resize, or modification of the browser.
            gap = round(12*dpi)
            win.user.SetWindowPos(int(self.winId()), -1, left+gap, top+gap, 0, 0, 0x0011)
        self.raised_at = time.monotonic()

    def check(self):
        if not self.source:
            return
        if win.user.GetForegroundWindow() != self.source:
            self.clear()
            return
        now = time.monotonic()
        if now >= self.until and not self.small:
            if self.live:
                self._draw(self.live[0], "", self.live[1])
            else:
                self.clear()
        elif now - self.raised_at >= .6:
            try:
                x, y, _, _, screen = self._area()
                self._place(x, y, screen.devicePixelRatio())
            except RuntimeError:
                self.clear()
