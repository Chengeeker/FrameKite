"""Silent 1440p menu transitions on our own Qt surface. No game or input automation."""
import time
from pathlib import Path
import os
import sys
from types import SimpleNamespace

if __name__ == "__main__" and not __package__:
    sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from tests.checks.check_resize import QApplication, QColor, QPainter, QRect, Qt, QWidget, visible_rect, win
from framekite.windows_api import bounds
from framekite.game import genshin_mfg as fg
from framekite.game.profiles import DEFAULTS
from framekite.diagnostics.replay import output_window
from framekite.game.game_launch import matches_fullscreen, QHD


class _Cursor(win.c.Structure):
    _fields_ = [("size", win.w.DWORD), ("flags", win.w.DWORD), ("cursor", win.w.HANDLE),
                ("point", win.w.POINT)]


# Positions are relative to the client image. Keep patches well inside rounded
# window edges, but close enough to detect a title bar or a cropped viewport.
MARKERS = ((.035, .035, (245, 35, 35)), (.965, .035, (28, 240, 30)),
           (.035, .965, (40, 55, 245)), (.965, .965, (245, 222, 32)),
           (.5, .5, (243, 28, 223)))


class Target(QWidget):
    def __init__(self, args):
        super().__init__()
        self.setWindowTitle("DLSS-G · 全屏验证")
        self.setWindowFlag(Qt.FramelessWindowHint, not args.bordered)
        self.setAttribute(Qt.WA_NativeWindow)
        self.setAttribute(Qt.WA_OpaquePaintEvent)
        dpr = self.devicePixelRatioF()
        w, h = args.size
        area = self.screen().availableGeometry() if args.bordered else self.screen().geometry()
        rect = QRect(0, 0, round(w/dpr), round(h/dpr))
        rect.moveCenter(area.center())
        self.setGeometry(rect)
        self.period = 1 / args.fps
        self.next_frame = time.monotonic()
        self.paints = 0
        self.markers = args.markers

    def pump(self):
        now = time.monotonic()
        if now >= self.next_frame:
            self.update()
            self.next_frame += self.period
            if self.next_frame <= now:
                self.next_frame = now + self.period
        QApplication.processEvents()

    def paintEvent(self, event):
        with QPainter(self) as painter:
            stamp = time.monotonic()
            # Optional negative control. Exactly two paints per distinct grid.
            shift = ((self.paints//2)*4 if getattr(self,"repeat_grid",False) else int(stamp*240)) % 120
            horizontal = self.pan(stamp) if getattr(self,"pan",None) else shift
            painter.fillRect(self.rect(), QColor("#132222"))
            for x in range(horizontal-120, self.width(), 120):
                painter.fillRect(x, 0, 32, self.height(), QColor("#236255"))
            for y in range(shift-120, self.height(), 120):
                painter.fillRect(0, y, self.width(), 6, QColor("#72ebbf"))
            if self.markers:
                w, h = self.width(), self.height()
                r = max(4, round(.016*min(w, h)))
                for x, y, color in MARKERS:
                    painter.fillRect(round(x*w)-r, round(y*h)-r, 2*r, 2*r, QColor(*color))
            else:
                painter.setPen(Qt.white)
                painter.drawText(self.rect(), Qt.AlignCenter, self.windowTitle())
        self.paints += 1


def check_visible(hwnd, worker=None):
    """Spot-check the center and corners. Only our FG layer may cover the target."""
    rect = visible_rect(hwnd)
    if not rect:
        raise RuntimeError("无法取得窗口可见区域")
    left, top, right, bottom = rect
    at = win.user.WindowFromPoint
    at.argtypes, at.restype = (win.w.POINT,), win.w.HWND
    for x, y in ((left+16, top+16), (right-16, top+16), ((left+right)//2, (top+bottom)//2),
                 (left+16, bottom-16), (right-16, bottom-16)):
        front = win.user.GetAncestor(at(win.w.POINT(x, y)), 2)
        if front != hwnd and not (worker and win.owner(front) == worker):
            raise RuntimeError(f"测试窗口被遮挡或超出屏幕边界 ({x}, {y})")
    return rect


def check_markers(hwnd, geometry, markers):
    """Read only the expected points of our verified output. Never save screen data."""
    (left, top), (width, height) = bounds(hwnd, geometry[:2], False)
    user = win.user
    user.GetDC.argtypes, user.GetDC.restype = (win.w.HWND,), win.w.HDC
    user.ReleaseDC.argtypes = (win.w.HWND, win.w.HDC)
    pixel = win.c.WinDLL("gdi32").GetPixel
    pixel.argtypes, pixel.restype = (win.w.HDC, win.c.c_int, win.c.c_int), win.w.DWORD
    dc = user.GetDC(None)
    if not dc:
        raise RuntimeError("无法读取测试标记")
    try:
        for x, y, color in markers:
            if user.GetForegroundWindow() != hwnd or win.owner(hwnd) != os.getpid():
                raise RuntimeError("读取标记时测试窗口失焦或已被替换")
            pos = left+round(width*x), top+round(height*y)
            value = pixel(dc, *pos)
            if value == 0xffffffff or any(abs(((value >> (8*i)) & 255) - channel) > 65
                                           for i, channel in enumerate(color)):
                raise RuntimeError(f"未检出输出标记 {pos}。请检查裁切、遮挡或显示层是否支持读回。")
    finally:
        user.ReleaseDC(None, dc)
    print(f"已核对输出画面的 {len(markers)} 个颜色标记。", flush=True)


class MenuTarget(Target):
    menu = False

    def expected(self):
        return MARKERS + ((.22, .33, (245, 174, 28) if self.menu else (30, 77, 242)),)

    def paintEvent(self, event):
        super().paintEvent(event)
        with QPainter(self) as p:
            if self.menu:
                box = self.rect().adjusted(self.width()//10, self.height()//5,
                                           -2*self.width()//3, -self.height()//5)
                p.fillRect(box, QColor("#192132"))
                p.setPen(Qt.white)
                p.drawText(box, Qt.AlignCenter, "模拟菜单\n2560 × 1440   ·   6×")
            x, y, color = self.expected()[-1]
            p.fillRect(round(x*self.width())-20,round(y*self.height())-20,40,40,QColor(*color))


def check_opacity(hwnd):
    if win.user.GetWindowLongW(hwnd,-20) & 0x80000:
        read = win.user.GetLayeredWindowAttributes
        read.argtypes = (win.w.HWND, win.c.c_void_p, win.c.c_void_p, win.c.c_void_p)
        alpha, flags = win.c.c_ubyte(), win.w.DWORD()
        if not read(hwnd,None,win.c.byref(alpha),win.c.byref(flags)) or (flags.value & 2 and alpha.value != 255):
            raise RuntimeError("无法核实帧生成输出层不透明。")


def main():
    app = QApplication([])
    screen = app.primaryScreen()
    if tuple(round(v * screen.devicePixelRatio()) for v in screen.size().toTuple()) != QHD:
        raise RuntimeError("需要 2560×1440 显示器。")
    fg.ensure_engine_available()
    fg.preflight()
    window = MenuTarget(SimpleNamespace(bordered=False, size=QHD, fps=60, markers=True))
    try:
        measure(app,window)
    finally:
        window.close()
    app.processEvents()
    fg.ensure_engine_available()


def measure(app,window):
    window.setWindowTitle("2K 全屏与 6× 菜单切换 · 无声测试")
    window.setCursor(Qt.BlankCursor)
    window.showFullScreen()
    window.activateWindow()
    app.processEvents()
    target = int(window.winId()), os.getpid()
    hwnd, pid = target
    worker = None
    source = False
    phases = [[], [], []]
    counts = [0, 0, 0]
    cursor = [0, 0, 0]
    cursor_shapes = [set(), set(), set()]
    phase = 0
    next_sample = 0.

    def tick(t):
        nonlocal next_sample
        window.pump()
        if t < next_sample:
            return
        next_sample = t + .1
        if win.user.GetForegroundWindow() != hwnd or not matches_fullscreen(target, QHD):
            raise RuntimeError("测试窗口已失焦、关闭或离开全屏。")
        if not worker or not source or not phases[0]:
            return
        out = output_window(worker)
        if (not out or not matches_fullscreen((out[0],worker), QHD)
                or bounds(out[0],None,True) != bounds(hwnd,None,True)):
            raise RuntimeError(f"输出层与 2K 全屏窗口不匹配 {out}")
        info = _Cursor(win.c.sizeof(_Cursor))
        check_opacity(out[0])
        if win.user.GetCursorInfo(win.c.byref(info)):
            cursor_shapes[phase].add(info.cursor if info.flags & 1 else None)
            cursor[phase] += int(bool(info.flags & 1))
        counts[phase] += 1

    def observe(item):
        nonlocal worker, source, phase
        kind = item["type"]
        if kind == "verified":
            assert not worker and item["source_pid"] == pid and item["hwnd"] == hwnd
            worker = item["worker_pid"]
        elif kind == "source":
            assert (item["width"], item["height"]) == QHD
            source = True
        elif kind == "resizing":
            raise RuntimeError(f"出现意外切换 {kind}")
        elif kind == "stats":
            assert worker and source and item["multiplier"] == 6
            if not item["real"] or not item["generated"]:
                return
            phases[phase].append((item["real"], item["generated"]))
            if len(phases[phase]) == 2:
                check_visible(hwnd, worker)
                check_markers(hwnd, win.window_geometry(*target), window.expected())
                if phase < 2:
                    phase += 1
                    window.menu = phase == 1
                    window.setCursor(Qt.ArrowCursor if window.menu else Qt.BlankCursor)
                    window.update()
    try:
        result = fg.run(target,6,False,duration=12,tick=tick,emit=observe,fullscreen=QHD,
                        settings=dict(DEFAULTS,multiplier=6,counter=0))
        print("2K samples",counts,"cursor flags",cursor,"frames",phases)
        assert min(counts) >= 2 and min(map(len,phases)) >= 2 and cursor[1] > 0
        assert cursor_shapes[1] - (cursor_shapes[0] | cursor_shapes[2]), "未确认菜单光标形状变化"
        assert matches_fullscreen(target,QHD)
        print(f"含预热倍率 {(result.real+result.generated)/result.real:.3f}×")
        for phase,records in enumerate(phases):
            real, made = map(sum, zip(*records[1:]))
            actual = (real+made)/real
            print(f"阶段 {phase} 略过首段后实际 {actual:.3f}×")
            if not .95*6 <= actual <= 6.1:
                raise RuntimeError("实测倍率低于目标或超出范围。")
    finally:
        app.processEvents()


if __name__ == "__main__":
    import argparse
    argparse.ArgumentParser(description=__doc__).parse_args()
    main()
