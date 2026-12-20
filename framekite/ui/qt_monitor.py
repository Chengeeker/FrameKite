"""Qt frame telemetry and the optional, silent WGC input window."""
from functools import lru_cache
import math
from framekite.game.profiles import lossless_mode

from PySide6.QtCore import QElapsedTimer, QPointF, QRect, Qt, QTimer, Signal
from PySide6.QtGui import QColor, QFont, QPainter, QPen, QPixmap, QPolygonF
from PySide6.QtWidgets import QSizePolicy, QWidget


PANEL = QColor("#132222")
TEXT = QColor("#eff4f3")
SUB = QColor("#b1bfbe")
ACCENT = QColor("#72ebbf")
CENTER = Qt.AlignmentFlag.AlignCenter
LEFT = Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter
RIGHT = Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter


@lru_cache(maxsize=64)
def _font(size, bold=False, face="Microsoft YaHei UI"):
    font = QFont(face)
    font.setPixelSize(size)
    font.setBold(bold)
    return font


def _wave(dpr):
    # One raster per screen scale, including while the window is being resized.
    image = QPixmap(round(420*dpr), round(156*dpr))
    image.setDevicePixelRatio(dpr)
    image.fill(PANEL)
    with QPainter(image) as p:
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        for i in range(24):
            v = i / 23
            weight = .07 + .63 * math.sin(math.pi * v)**2
            color = QColor(ACCENT)
            color.setAlphaF(weight)
            p.setPen(QPen(color, .85))
            points = []
            for j in range(97):
                u = j / 96
                y = .5 + .61*(v-.5) + .15*math.sin(u*6.8+v*2.5) + .10*math.cos(u*10.4-v*3.5)
                points.append(QPointF(420*u, 156*y))
            p.drawPolyline(QPolygonF(points))
    return image


class Monitor(QWidget):
    def __init__(self, parent=None):
        super().__init__(parent)
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Expanding)
        self.setAttribute(Qt.WidgetAttribute.WA_OpaquePaintEvent)
        self._data = self._wave = None

    def set_data(self, config: dict, rate: int, running: bool, stats: dict | None, history: list):
        adaptive = config["adaptive"]
        mult = 6 if adaptive else config["multiplier"]
        if adaptive:
            refresh_target = rate if lossless_mode(config) else round(rate*.97)
            limit = refresh_target if config["match_refresh"] else config["target_fps"]
        else:
            limit = rate if config["screen_limit"] else 0
        sample = None
        points = ()
        if stats is not None:
            sample = (stats["input_fps"], stats["output_fps"], stats["real"], stats["generated"])
            points = tuple((s["input_fps"], s["output_fps"]) for s in history[-30:])
        data = (adaptive, mult, limit, rate, running, sample, points)
        if data != self._data:
            self._data = data
            self.update()

    def paintEvent(self, event):
        with QPainter(self) as p:
            p.fillRect(event.rect(), PANEL)
            if self._data and self.height() >= 88 and self.width() >= 160:
                self._paint(p)

    def _paint(self, p):
        adaptive, mult, limit, rate, running, sample, points = self._data
        w, h = self.width(), self.height()
        pad = 27 if w >= 270 else 12
        tag = ("最高 " if adaptive else "请求 ") + f"{mult}×"
        if sample is not None:
            captured, submitted, real, made = sample
            title, fps = "实时提交", str(round(submitted)) if submitted is not None else "—"
            tag = f"实际 {(real+made)/real:.2f}×" if real else "实际 —"
            if real is None:
                tag = "LSFG 4"
                note = f"游戏提交 {captured:.1f} FPS" if captured is not None else "未取得独立的游戏提交数据"
            else:
                note = f"捕获 {captured:.1f} FPS    ·    原始 {real} 帧   +   生成 {made} 帧"
                if w < 330:
                    note = f"捕获 {captured:.1f}   ·   原始 {real}  +  生成 {made}"
        elif running:
            title, fps, note = "等待采样", "—", "等待引擎提交帧数据"
        else:
            estimate = min(60*mult, limit) if limit else 60*mult
            title, fps = "60 FPS 输入估算", str(estimate)
            note = f"输入 30 FPS 时，理论可达 {min(estimate,30*mult)} FPS"

        def text(x, y, words, font, color=SUB, align=LEFT):
            p.setFont(font)
            p.setPen(color)
            p.drawText(QRect(x, y-12, w-pad-x, 24), align, words)

        top = min(48, max(12, round(h*.115)))
        middle = top + min(59, max(32, round(h*.205)))
        caption = middle + min(56, max(30, round(h*.205)))
        text(pad, top, title, _font(13))
        text(pad, top, tag, _font(13, True), ACCENT, RIGHT)
        size = min(68, max(31, round(h*.24)))
        p.setFont(_font(size, True, "Segoe UI"))
        p.setPen(TEXT)
        p.drawText(QRect(pad-2, middle-size, w, 2*size), LEFT, fps)
        end = pad + p.fontMetrics().horizontalAdvance(fps)
        text(end+8, middle+size//7, "FPS", _font(17, True, "Segoe UI"), ACCENT)
        text(pad, caption, note, _font(12))
        start, bottom = caption+20, h-18
        if bottom-start < 48:
            return
        if sample is None:
            if self._wave is None or self._wave.devicePixelRatio() != self.devicePixelRatioF():
                self._wave = _wave(self.devicePixelRatioF())
            height = min(bottom-start, 156)
            p.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform)
            p.drawPixmap(QRect(0, (start+bottom-height)//2, w, height), self._wave)
            return

        chart_h = bottom-17-start
        p.setPen(QPen(QColor("#304640"), 1, Qt.PenStyle.DashLine))
        for i in range(4):
            y = start + round(i*chart_h/3)
            p.drawLine(pad, y, w-pad, y)
        ceiling = max(60, rate, max((max(pair) for pair in points), default=0))
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        for index, (color, name) in enumerate(((SUB, "游戏" if real is None else "捕获"), (ACCENT, "提交"))):
            text(pad+index*75, bottom, "▬  "+name, _font(11), color)
            if not points:
                continue
            line = QPolygonF([QPointF(w-pad-(len(points)-1-i)*(w-2*pad)/29,
                                      start+chart_h*(1-pair[index]/ceiling))
                              for i, pair in enumerate(points)])
            p.setPen(QPen(color, 2))
            p.drawPolyline(line)
            p.setBrush(color)
            p.drawEllipse(line[len(points)-1], 2, 2)


class Demo(QWidget):
    finished = Signal()

    def __init__(self, fps: int, parent=None):
        super().__init__(parent, Qt.WindowType.Window)
        self.setAttribute(Qt.WidgetAttribute.WA_NativeWindow)
        self.setAttribute(Qt.WidgetAttribute.WA_OpaquePaintEvent)
        self.setWindowTitle("DLSS-G · 无声测试")
        self.setFixedSize(660, 382)
        if parent is not None:
            area = parent.screen().availableGeometry()
            owner = parent.frameGeometry()
            self.move(max(area.left(), min(owner.right()+12, area.right()-678)),
                      max(area.top(), min(owner.top(), area.bottom()-432)))
        self._fps = fps
        self.test_fps = fps or 60
        self._x, self._seconds = 330, 30
        self._done = False
        self._elapsed = QElapsedTimer()
        self._timer = QTimer(self)
        self._timer.setSingleShot(True)
        self._timer.setTimerType(Qt.TimerType.PreciseTimer)
        self._timer.timeout.connect(self._tick)

    def showEvent(self, event):
        super().showEvent(event)
        if not self._done and not self._elapsed.isValid():
            self._elapsed.start()
            self._tick()

    def _tick(self):
        # Anchor deadlines to the start, so a late paint never shifts the next phase.
        t = self._elapsed.nsecsElapsed() / 1e9
        if t >= 30:
            self._finish()
            return
        fps = self._fps or (30 if 11 <= t < 21 else 60)
        frame = int(t*fps)
        old = self._x
        self._x = 330 + 246*math.sin(frame/fps * 2.35)
        if self._seconds != 30-int(t) or self.test_fps != fps:
            self._seconds, self.test_fps = 30-int(t), fps
            self.update()
        else:
            self.update(int(min(old, self._x))-30, 161, int(abs(old-self._x))+62, 60)
        self._timer.start(max(1, math.ceil(1000*((frame+1)/fps-t))))

    def paintEvent(self, event):
        with QPainter(self) as p:
            p.fillRect(event.rect(), PANEL)
            p.setPen(QColor("#27433c"))
            for x in range(30, 660, 60):
                p.drawLine(x, 120, x, 260)
            if event.rect().top() < 120 or event.rect().bottom() > 260:
                p.setFont(_font(17, True))
                p.setPen(TEXT)
                p.drawText(QRect(0, 60, 660, 40), CENTER, f"无声测试   /   目标输入 {self.test_fps} FPS")
                p.setFont(_font(14))
                p.setPen(SUB)
                p.drawText(QRect(0, 292, 660, 40), CENTER,
                           f"{self._seconds} 秒后自动停止    ·    关闭此窗口可提前结束")
            p.setRenderHint(QPainter.RenderHint.Antialiasing)
            p.setPen(Qt.PenStyle.NoPen)
            p.setBrush(ACCENT)
            p.drawEllipse(QPointF(self._x, 191), 28, 28)

    def _finish(self):
        if not self._done:
            self._done = True
            self._timer.stop()
            self.finished.emit()

    def closeEvent(self, event):
        event.accept()
        self._finish()

    def shutdown(self):
        self._done = True
        self._timer.stop()
        self.close()
        self.deleteLater()
