"""Check fast-pan protection on an owned, silent Qt window with the real DLSS-G worker."""
import os
import queue
import random
import time

from framekite.ui.panel import QApplication, QWidget, Qt, QTimer, Session, DEFAULTS, win
from PySide6.QtGui import QColor, QImage, QPainter


class PanWindow(QWidget):
    def __init__(self):
        super().__init__()
        self.setWindowTitle("DLSS-G · 无声横移测试")
        self.setAttribute(Qt.WA_NativeWindow)
        self.setAttribute(Qt.WA_OpaquePaintEvent)
        screen = self.screen().availableGeometry()
        scale = min(1280 / self.devicePixelRatioF(), .85 * screen.width(), .85 * screen.height() * 16/9)
        self.setFixedSize(round(scale), round(scale * 9/16))
        self.move(screen.center() - self.rect().center())

        # Unique features in each of the guard's 24 search blocks. At 320-wide
        # luma, a 5% step is 16 pixels, above both thresholds and within reach.
        rng = random.Random(115)
        image = QImage(80, 45, QImage.Format_RGB32)
        for y in range(image.height()):
            for x in range(image.width()):
                v = rng.randrange(38, 146)
                image.setPixelColor(x, y, QColor(v, v+15, v+24))
        self.texture = image.scaled(self.size(), Qt.IgnoreAspectRatio, Qt.SmoothTransformation)
        self.offset = 0
        self.step = round(self.width() / 20)
        self.clock = QTimer(self, interval=16, timerType=Qt.PreciseTimer)
        self.clock.timeout.connect(self.advance)
        self.clock.start()

    def advance(self):
        self.offset = (self.offset + self.step) % self.width()
        self.update()

    def paintEvent(self, event):
        with QPainter(self) as painter:
            painter.drawImage(-self.offset, 0, self.texture)
            painter.drawImage(self.width() - self.offset, 0, self.texture)


def check():
    app = QApplication([])
    window = PanWindow()
    window.show()
    app.processEvents()
    hwnd, pid = int(window.winId()), os.getpid()
    profile = dict(DEFAULTS, multiplier=6, counter=0, guard=0, adaptive=0, screen_limit=0, flow=100)
    job = Session(profile, (hwnd, pid))
    deadline = time.monotonic() + 30
    protected = 0
    enabled = False

    def wait_for(kind):
        nonlocal protected
        while time.monotonic() < deadline:
            app.processEvents()
            if not window.isVisible() or int(window.winId()) != hwnd or win.owner(hwnd) != pid:
                raise RuntimeError("测试窗口已关闭或句柄已改变")
            try:
                event = job.events.get(timeout=.003)
            except queue.Empty:
                continue
            if event["type"] == "done":
                raise RuntimeError(event["error"] or "测试提前结束")
            if event["type"] == "resizing":
                raise RuntimeError("测试期间发生了捕获重连")
            if event["type"] == "guard":
                if not enabled:
                    raise RuntimeError(f"关闭保护时意外触发 {event}")
                # Guard reports only non-empty ~5 s windows. Their boundaries
                # do not coincide with those of the one-second cadence samples.
                protected += event["protected"]
                print(f"引擎独立统计区间内保护 {event['protected']} / {event['pairs']} 对", flush=True)
            if event["type"] == kind:
                return event
        raise TimeoutError(f"30 秒测试超时，正在等待 {kind}")

    def sample(label, count):
        print(label, flush=True)
        wait_for("stats")  # Discard startup or the interval spanning a change.
        real = generated = 0
        for _ in range(count):
            item = wait_for("stats")
            if item["multiplier"] != 6 or not item["real"]:
                raise RuntimeError(f"采样无效 {item}")
            real += item["real"]
            generated += item["generated"]
        print(f"{label}  原始 {real} 帧，生成 {generated} 帧，提交倍数 {1+generated/real:.2f}×", flush=True)
        return generated / real

    job.thread.start()
    try:
        wait_for("verified")
        off = sample("快速横移 · guard=0", 6)
        if not off:
            raise RuntimeError("关闭保护时也没有生成帧，缺少对照")
        job.changes.put(dict(profile, guard=1))
        enabled = wait_for("sent")["settings"]["guard"] == 1
        if not enabled:
            raise RuntimeError("保护开关未下发")
        on = sample("快速横移 · guard=1", 6)
        window.step = max(1, round(window.width() / 160))
        slow = sample("减速恢复 · guard=1", 2)
        print(f"关闭时无保护报告，开启后引擎累计报告保护 {protected} 对", flush=True)
        if not protected or on >= off or slow <= on:
            raise RuntimeError("未同时确认保护触发、快速横移减少生成帧、减速后恢复")
    finally:
        window.clock.stop()
        job.cancel.set()
        job.thread.join(timeout=12)
        window.close()
        if job.thread.is_alive():
            raise RuntimeError("外置引擎未在清理期限内退出")
    while not job.events.empty():
        item = job.events.get_nowait()
        if item["type"] == "done" and item["error"]:
            raise RuntimeError(item["error"])
    print("通过，同一测试窗口已验证 6× 快速横移保护与减速恢复。")


if __name__ == "__main__":
    check()
