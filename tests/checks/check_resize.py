"""Exercise WGC resizing only on a silent Qt test window owned by this process."""
import os
import queue
import time
from unittest.mock import patch

from framekite.ui.panel import QApplication, QWidget, Qt, QTimer, Session, DEFAULTS, win
from framekite.diagnostics.live_metrics import LiveTools
from PySide6.QtCore import QRect
from PySide6.QtGui import QColor, QPainter


def visible_rect(hwnd):
    rect = win.w.RECT()
    hr = win.dwm.DwmGetWindowAttribute(hwnd, win.DWMWA_EXTENDED_FRAME_BOUNDS,
                                      win.c.byref(rect), win.c.sizeof(rect))
    if hr == 0:
        return rect.left, rect.top, rect.right, rect.bottom


def output_rects(pid):
    """Read only the visible windows belonging to this test's engine."""
    bounds = []
    @win.c.WINFUNCTYPE(win.w.BOOL, win.w.HWND, win.w.LPARAM)
    def collect(hwnd, unused):
        if win.owner(hwnd) == pid:
            geo = win.window_geometry(hwnd, pid)
            if geo:
                bounds.append(visible_rect(hwnd))
        return True
    if not win.user.EnumWindows(collect, 0):
        raise win.c.WinError()
    return bounds


class Pattern(QWidget):
    def __init__(self):
        super().__init__()
        self.setWindowTitle("DLSS-G · 无声窗口切换测试")
        self.setAttribute(Qt.WA_NativeWindow)
        self.setAttribute(Qt.WA_OpaquePaintEvent)
        screen = self.screen().geometry()
        dpr = self.devicePixelRatioF()
        scale = min(1, screen.width()*dpr/2160, screen.height()*dpr/1440)
        self.rects = []
        for w, h in ((1920, 1080), (2160, 1440)):
            rect = QRect(0, 0, round(w*scale/dpr), round(h*scale/dpr))
            rect.moveCenter(screen.center())
            self.rects.append(rect)
        self.setGeometry(self.rects[0])
        self.clock = QTimer(self, interval=16, timerType=Qt.PreciseTimer)
        self.clock.timeout.connect(self.update)
        self.clock.start()

    def paintEvent(self, event):
        with QPainter(self) as p:
            w, h = self.width(), self.height()
            shift = int(time.monotonic()*200) % 120
            p.fillRect(self.rect(), QColor("#132222"))
            for x in range(shift-120, w, 120):
                p.fillRect(x, 0, 32, h, QColor("#236255"))
            for y in range(shift-120, h, 120):
                p.fillRect(0, y, w, 6, QColor("#72ebbf"))
            p.setPen(Qt.white)
            p.drawText(self.rect(), Qt.AlignCenter,
                       getattr(self,"caption","窗口 → 无边框 → 窗口    ·    无声测试"))

    def switch(self, borderless):
        # Set the native QWindow flag directly. QWidget.setWindowFlag can hide
        # and re-create the widget, invalidating the handle under observation.
        native = self.windowHandle()
        native.setFlag(Qt.FramelessWindowHint, borderless)
        target = self.rects[int(borderless)]
        native.setGeometry(target.adjusted(0, 0, -4, -4))
        # Reapply the requested client size after the new margins settle.
        QTimer.singleShot(100, lambda: native.setGeometry(target))


def check():
    app = QApplication([])
    window = Pattern()
    window.show()
    app.processEvents()
    hwnd, pid = int(window.winId()), os.getpid()
    initial = win.window_geometry(hwnd, pid)
    if not initial or not initial.style:
        raise RuntimeError(f"测试窗口未就绪 {initial}")
    print(f"HWND {hwnd}, DPI scale {window.devicePixelRatioF()}, initial {initial}", flush=True)
    profile = dict(DEFAULTS, multiplier=2, counter=0)
    job = Session(profile, (hwnd, pid))
    job.tools = LiveTools()
    end = time.monotonic()+46
    children = []
    runtime = win.worker_runtime
    def observe(child):
        if not children or child is not children[-1]:
            children.append(child)
        return runtime(child)
    probe = patch.object(win, "worker_runtime", side_effect=observe)
    probe.start()
    job.thread.start()
    try:
        def next_event():
            while time.monotonic() < end:
                app.processEvents()
                if not window.isVisible() or int(window.winId()) != hwnd or win.owner(hwnd) != pid:
                    raise RuntimeError("测试窗口已关闭或句柄已改变")
                try:
                    item = job.events.get(timeout=.005)
                except queue.Empty:
                    continue
                if item["type"] == "done":
                    raise RuntimeError(item["error"] or "测试提前结束")
                if item["type"] in ("resizing", "source", "verified", "sent"):
                    print(item, flush=True)
                return item
            raise TimeoutError(f"46 秒内未完成窗口切换，当前尺寸 {win.window_geometry(hwnd,pid)}")

        for phase in range(3):
            if phase:
                window.switch(phase == 1)
                # Ignore any old cadence already in the queue at switch time.
                while next_event()["type"] != "resizing":
                    pass
            source, verified, timed = None, False, False
            while True:
                item = next_event()
                kind = item["type"]
                if kind == "resizing":
                    raise RuntimeError(f"阶段 {phase} 出现额外重连")
                if kind == "source":
                    source = item["width"], item["height"]
                if kind == "verified":
                    verified = True
                if kind == "rates" and item["fps"] and item["base"]:
                    timed = True
                if kind != "stats" or not (source and verified and timed and item["real"] and item["generated"]):
                    continue
                current = win.window_geometry(hwnd, pid)
                if not current or source != (current.frame_w, current.frame_h):
                    raise RuntimeError(f"WGC 与当前窗口不匹配 {source}, {current}")
                rect = visible_rect(hwnd)
                outputs = output_rects(children[-1].pid)
                print(f"目标窗口 {rect}  引擎输出窗口 {outputs}", flush=True)
                if len(children) != phase+1 or any(c.poll() is None for c in children[:-1]):
                    raise RuntimeError("未正确替换原有引擎")
                if rect is None or rect not in outputs:
                    raise RuntimeError(f"输出层与窗口四边位置不匹配 {rect}, {outputs}")
                if phase == 1:
                    if current.style or current.client_w <= initial.client_w or current.client_h <= initial.client_h:
                        raise RuntimeError(f"未进入较大无边框模式 {current}")
                elif current != initial:
                    raise RuntimeError(f"未恢复原始窗口尺寸 {current}")
                if item["multiplier"] != profile["multiplier"]:
                    raise RuntimeError(f"重连后倍数异常 {item}")
                print(f"阶段 {phase} OK  {current}  {item}", flush=True)
                break
            if phase == 0:
                # A pure move must not restart capture. Confirm a hot update
                # reaches the engine and survives both following restarts.
                window.move(window.x()+12, window.y()+8)
                profile = dict(profile, multiplier=3)
                job.changes.put(profile.copy())
                moved = time.monotonic()
                while True:
                    item = next_event()
                    if item["type"] == "resizing":
                        raise RuntimeError("仅移动窗口触发了重连")
                    if (item["type"] == "stats" and item["multiplier"] == 3 and
                            item["generated"] and item["real"] and time.monotonic()-moved >= .8):
                        print("仅移动保持连接，热调 3× 已确认", flush=True)
                        break
    finally:
        job.cancel.set()
        job.thread.join(timeout=12)
        probe.stop()
        window.close()
        if job.thread.is_alive():
            raise RuntimeError("外置引擎未在清理期限内退出")
    print("通过，同一 HWND 两次自动重连，WGC 尺寸、运行库和生成帧均已核对。")


if __name__ == "__main__":
    check()
