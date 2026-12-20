"""Qt widgets for the desktop panel. All dimensions are DPI-independent."""
from PySide6.QtCore import Qt, QRectF, QSize, QPointF
from PySide6.QtGui import (QColor, QIcon, QPainter, QPen, QPixmap, QPolygonF,
                           QPalette, QFont)
from PySide6.QtWidgets import (QApplication, QCheckBox, QSlider, QStyle,
                               QStyleOptionSlider)

PANEL, BACK, BUTTON = "#132222", "#1b1f23", "#2b3137"
TEXT, SUB, ACCENT = "#eff4f3", "#b1bfbe", "#72ebbf"
ERROR, WARM = "#ffb4ab", "#ffdc9a"
FAMILY = "Microsoft YaHei UI"
VIDEO_SKY, VIDEO_HORIZON, VIDEO_INK = "#16404b", "#78e5cd", "#0b2c33"
VIDEO_MID, VIDEO_RIDGE, VIDEO_SUN = "#246068", "#359397", "#ffe1a7"

STYLES = """
QWidget { color: #eff4f3; }
QWidget#left { background-color: #132222; }
QWidget#right, QWidget#scrollBody, QScrollArea, QDialog { background-color: #1b1f23; }
QLabel { background: transparent; }
QLabel#brand { font-size: 21px; font-weight: 700; }
QLabel#solo { font-size: 38px; font-weight: 700; }
QLabel#section { font-size: 18px; font-weight: 700; }
QFrame#divider { background-color: #394345; border: none; }
QLabel#status { font-size: 15px; font-weight: 600; }
QLabel#hint { color: #b1bfbe; font-size: 12px; }
QLabel#value { color: #72ebbf; font-size: 14px; font-weight: 600; }
QLabel#engine { color: #72ebbf; font: 700 12px "Segoe UI"; }
QPushButton {
  background-color: #2b3137; border: 1px solid transparent; border-radius: 9px;
  padding: 0px 13px; min-height: 41px;
}
QPushButton:hover { background-color: #383f47; }
QPushButton:pressed { background-color: #444e54; }
QPushButton:disabled { color: #8c9899; }
QPushButton:focus { border-color: #72ebbf; }
QPushButton::menu-indicator { width: 0; height: 0; }
QPushButton#compact { min-height: 32px; padding: 0 12px; }
QPushButton#compare { min-height: 32px; padding: 0 9px; color: #72ebbf; background: transparent; }
QPushButton#tune { min-height: 25px; padding: 0 8px; font-size: 12px; color: #b1bfbe; background: transparent; }
QPushButton#compare:hover, QPushButton#compare:focus,
QPushButton#tune:hover, QPushButton#tune:focus { color: #72ebbf; background: #2b3137; }
QPushButton#detail {
  text-align: left; min-height: 33px; padding: 0 9px; font-size: 12px;
  color: #b1bfbe; background: #252c30;
}
QPushButton#detail:hover, QPushButton#detail:focus { color: #eff4f3; background: #2b3137; }
QPushButton#detail:checked { color: #72ebbf; }
QSlider::handle:horizontal:focus { border: 1px solid #eff4f3; }
QPushButton#flat, QPushButton#tab {
  background: transparent; color: #b1bfbe; padding: 0px 15px;
}
QPushButton#flat:hover, QPushButton#tab:hover { color: #eff4f3; background-color: #2b3137; }
QPushButton#tab { font-weight: 600; min-height: 39px; }
QPushButton#tab:checked { color: #72ebbf; background-color: #255543; }
QPushButton#nav {
  color: #b1bfbe; font-weight: 600; background: transparent; border: none;
  border-radius: 0; border-bottom: 2px solid transparent; padding: 0 10px; min-height: 39px;
}
QPushButton#nav:hover, QPushButton#nav:focus { color: #eff4f3; background: #2b3137; }
QPushButton#nav:checked { color: #72ebbf; border-bottom: 2px solid #72ebbf; }
QPushButton#mode {
  background: transparent; color: #b1bfbe; font-weight: 600; padding: 0 6px; min-height: 39px;
}
QPushButton#mode:hover, QPushButton#mode:focus { color:#eff4f3; background:#263d3b; }
QPushButton#mode:checked { background:#255543; color:#93f8d3; }
QPushButton#mode:disabled { color:#82938f; }
QPushButton#pick { text-align: left; padding: 0 12px; min-height: 37px; }
QPushButton#recipe { padding: 0 5px; min-height: 34px; color:#d0dcd9; }
QPushButton#recipe:checked { color:#92f8d2; background:#244c40; border:1px solid #518a76; }
QPushButton#choice { text-align:left; background:transparent; border-radius:10px; }
QPushButton#choice:hover, QPushButton#choice:focus { background:#2b3137; }
QPushButton#choice:checked { background:#214438; }
QLabel#videoRate { color:#eff4f3; font:700 24px "Microsoft YaHei UI"; }
QLabel#videoNote { font-size:13px; color:#b1bfbe; }
QLabel#videoTitle { font-weight:700; font-size:21px; }
QFrame#videoNotice { background:#132222; border:1px solid #40715f; }
QLabel#caption { color:#72ebbf; font-size:13px; font-weight:600; }
QLabel#warning { color:#ffdc9a; font-size:12px; }
QPushButton#segment { font: 600 16px "Microsoft YaHei UI"; padding: 0px 4px; min-height: 52px; }
QPushButton#segment:checked, QPushButton#start {
  color: #07392b; background-color: #72ebbf;
}
QPushButton#segment:checked:hover, QPushButton#start:hover { background-color: #94f6d3; }
QPushButton#segment:checked:focus, QPushButton#start:focus { border-color: #eff4f3; }
QPushButton#segment:checked:disabled, QPushButton#tab:checked:disabled, QPushButton#start:disabled {
  color: #b1bfbe; background-color: #3c504b;
}
QPushButton#start, QPushButton#stop {
  border-radius: 13px; min-height: 60px; font-size: 16px; font-weight: 700;
}
QPushButton#start:pressed { background-color: #50cfa6; }
QPushButton#stop { background-color: #573637; color: #ffd3ce; }
QPushButton#stop:hover { background-color: #694346; }
QSlider::groove:horizontal { background: #52605f; height: 4px; border-radius: 2px; }
QSlider::sub-page:horizontal { background: #5bc9a2; border-radius: 2px; }
QSlider::handle:horizontal { background: #72ebbf; margin: -7px 0px; width: 18px; border-radius: 9px; }
QSlider::handle:horizontal:hover, QSlider::handle:horizontal:focus { background: #92f6d3; }
QLineEdit { background: #2b3137; padding: 9px; border: 1px solid #637372; border-radius: 6px; }
QLineEdit:focus { border: 1px solid #72ebbf; }
QMenu { background-color: #252c30; border: 1px solid #434e50; padding: 5px; }
QMenu::item { padding: 8px 24px; border-radius: 5px; }
QMenu::item:selected { background: #255543; }
QMenu::item:disabled { color: #879292; }
QMenu::separator { height: 1px; margin: 4px 10px; background: #3b4549; }
QScrollBar:vertical { border: 0; background: transparent; width: 8px; }
QScrollBar::handle:vertical { border-radius: 4px; background: #52605f; min-height: 24px; }
QScrollBar::handle:vertical:hover { background: #7a9090; }
QScrollBar::add-line:vertical, QScrollBar::sub-line:vertical { height: 0; }
QScrollBar::add-page:vertical, QScrollBar::sub-page:vertical { background: transparent; }
"""


def mark(size):
    pixmap = QPixmap(size, size)
    pixmap.fill(Qt.transparent)
    painter = QPainter(pixmap)
    painter.setRenderHint(QPainter.Antialiasing)
    painter.scale(size/40, size/40)
    painter.setPen(Qt.NoPen)
    for x, fill in ((1, "#38896d"), (12, "#48b88e"), (23, ACCENT)):
        painter.setBrush(QColor(fill))
        painter.drawPolygon(QPolygonF([QPointF(x, 33), QPointF(x+9, 7),
                                       QPointF(x+17, 7), QPointF(x+8, 33)]))
    painter.end()
    return pixmap


def style_app(app: QApplication):
    app.setStyle("Fusion")
    palette = app.palette()
    for role, value in ((QPalette.Window, BACK), (QPalette.Base, BUTTON),
                        (QPalette.Button, BUTTON), (QPalette.Text, TEXT),
                        (QPalette.ButtonText, TEXT), (QPalette.WindowText, TEXT),
                        (QPalette.Highlight, "#255543"), (QPalette.HighlightedText, TEXT)):
        palette.setColor(role, QColor(value))
    app.setPalette(palette)
    font = QFont(FAMILY)
    font.setPixelSize(14)
    app.setFont(font)
    app.setStyleSheet(STYLES)
    icon = QIcon()
    for size in (16, 32, 48, 64, 128):
        icon.addPixmap(mark(size))
    app.setWindowIcon(icon)


class Switch(QCheckBox):
    """Keep the checkbox's native keyboard and accessibility behavior."""
    def __init__(self, title):
        super().__init__(title)
        self.setFixedHeight(36)
        self.setCursor(Qt.PointingHandCursor)
        self.setMouseTracking(True)
        self.setAttribute(Qt.WA_Hover)

    def sizeHint(self):
        return QSize(self.fontMetrics().horizontalAdvance(self.text())+65, 36)

    def hitButton(self, pos):
        return self.rect().contains(pos)

    def paintEvent(self, event):
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing)
        if not self.isEnabled():
            p.setOpacity(.5)
        hot = self.underMouse() or self.hasFocus()
        p.setPen(QColor(ACCENT if hot else TEXT))
        p.drawText(self.rect(), Qt.AlignVCenter | Qt.AlignLeft, self.text())
        x, y = self.width()-48, (self.height()-24)/2
        on = self.isChecked()
        p.setBrush(QColor(ACCENT if on else "#637372"))
        p.setPen(Qt.NoPen)
        p.drawRoundedRect(QRectF(x, y, 44, 24), 12, 12)
        p.setBrush(QColor("#07392b" if on else TEXT))
        p.drawEllipse(QPointF(x+(32 if on else 12), y+12), 9 if hot else 8, 9 if hot else 8)
        if self.hasFocus() and self.focusPolicy() != Qt.NoFocus:
            p.setPen(QPen(QColor(TEXT), 1))
            p.setBrush(Qt.NoBrush)
            p.drawRoundedRect(QRectF(x-3, y-3, 50, 30), 15, 15)
        p.end()


class Slider(QSlider):
    def __init__(self, minimum, label):
        super().__init__(Qt.Horizontal)
        self.setRange(minimum, 100)
        self.setFixedHeight(27)
        self.setAccessibleName(label)
        self.setCursor(Qt.PointingHandCursor)

    def _jump(self, event):
        opt = QStyleOptionSlider()
        self.initStyleOption(opt)
        r = self.style().subControlRect(QStyle.CC_Slider, opt, QStyle.SC_SliderHandle, self)
        v = QStyle.sliderValueFromPosition(self.minimum(), self.maximum(),
                round(event.position().x()-r.width()/2), max(1,self.width()-r.width()), opt.upsideDown)
        self.setSliderPosition(v)

    def mousePressEvent(self, event):
        if event.button() == Qt.LeftButton:
            self.setSliderDown(True)
            self._jump(event)
        else:
            super().mousePressEvent(event)

    def mouseMoveEvent(self, event):
        if self.isSliderDown():
            self._jump(event)
        else:
            super().mouseMoveEvent(event)

    def mouseReleaseEvent(self, event):
        if event.button() == Qt.LeftButton:
            self._jump(event)
            self.setSliderDown(False)
        else:
            super().mouseReleaseEvent(event)

    def wheelEvent(self, event):
        # Scrolling the settings page should not alter a profile.
        event.ignore()
