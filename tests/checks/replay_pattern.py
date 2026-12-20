"""Silent 30 Hz source and position check for a 3x output-window replay.

The source only paints integer steps. A coherent position between two steps
is evidence of interpolation, not a count of generated Presents. Sampling
can miss intermediate frames, particularly when recording at exactly 30 Hz.
"""
import random
import re
from statistics import median
import subprocess

from framekite.ui.panel import QWidget, Qt, QTimer, win
from PySide6.QtGui import QColor, QImage, QPainter


class ReplayPattern(QWidget):
    def __init__(self):
        super().__init__()
        self.setWindowTitle("DLSS-G · 无声回放验证 · 30 Hz")
        self.setAttribute(Qt.WA_NativeWindow)
        self.setAttribute(Qt.WA_OpaquePaintEvent)
        screen = self.screen().availableGeometry()
        width = round(min(1920 / self.devicePixelRatioF(), screen.width() * .92,
                          screen.height() * .88 * 16/9))
        self.setFixedSize(width, round(width * 9/16))
        self.move(screen.center() - self.rect().center())
        self.bounds = None
        self.step = max(1, round(width / 64))
        self.steps = 40
        block = self.step * 11
        self.start_x = (width - block - self.steps * self.step) // 2
        self.reference = round(width * .035)
        self.rail = round(self.step * .7)
        right = round(self.step * .9)
        self.bars = ((0, self.rail), (self.step * 4, round(self.step * 1.5)),
                     (block - right, right))

        # Non-repeating textured surroundings move by the same amount as the
        # three vertical bars. Only the white bars cross the analysis threshold.
        rng = random.Random(115)
        tile = QImage(240, 80, QImage.Format_RGB32)
        for y in range(tile.height()):
            for x in range(tile.width()):
                v = rng.randrange(20, 106)
                tile.setPixelColor(x, y, QColor(v//2, v+22, v+25))
        span = self.steps * self.step
        self.strip = tile.scaled(width + span, round(self.height() * .52),
                                 Qt.IgnoreAspectRatio, Qt.SmoothTransformation)
        self.tick = 0
        self.clock = QTimer(self, singleShot=True, timerType=Qt.PreciseTimer)
        self.clock.timeout.connect(self.advance)
        self.clock.start(33)

    def advance(self):
        self.tick += 1
        self.update()
        self.clock.start(34 if self.tick % 3 == 2 else 33)

    def _remember_bounds(self):
        # WGC includes the visible frame and title bar, not the invisible
        # resize border. Sample our own window while it is still on screen.
        hwnd = int(self.winId())
        r, pt = win.w.RECT(), win.w.POINT()
        client_origin = win.user.ClientToScreen
        client_origin.argtypes = (win.w.HWND, win.c.POINTER(win.w.POINT))
        if (win.dwm.DwmGetWindowAttribute(hwnd, win.DWMWA_EXTENDED_FRAME_BOUNDS,
                                          win.c.byref(r), win.c.sizeof(r)) == 0
                and client_origin(hwnd, win.c.byref(pt)) and r.right > r.left and r.bottom > r.top):
            self.bounds = (r.right-r.left, r.bottom-r.top, pt.x-r.left, pt.y-r.top,
                           self.devicePixelRatioF())

    def paintEvent(self, event):
        if self.bounds is None:
            self._remember_bounds()
        w, h = self.width(), self.height()
        # A triangular wave of strictly discrete source positions. Repaints
        # between timer ticks always show exactly the same position.
        index = self.steps - abs(self.tick % (2*self.steps) - self.steps)
        x = self.start_x + index * self.step
        with QPainter(self) as p:
            p.fillRect(self.rect(), QColor("#10212d"))
            p.drawImage((index-self.steps)*self.step, (h-self.strip.height())//2, self.strip)
            top = h // 3
            for offset, size in self.bars:
                p.fillRect(x+offset, top, size, h-2*top, Qt.white)
            for edge in (top, h-top-self.rail):
                p.fillRect(x, edge, self.step*11, self.rail, Qt.white)
            # Fixed rulers on either side of the moving region.
            for left in (self.reference, w-self.reference-self.rail):
                p.fillRect(left, h//4, self.rail, h//2, Qt.white)


_WHITE = re.compile(rb"[\xc8-\xff]{3,}")
_ROWS = 4


def _position(row, pattern, left, right, scale):
    """Recover the lattice coordinate from two fixed rulers and three bars."""
    runs = [match.span() for match in _WHITE.finditer(row)]
    if len(runs) != 5:
        return None
    centers = [(a+b)/2 for a, b in runs]
    if max(abs(centers[0]-left), abs(centers[-1]-right)) > max(3, len(row)*.005):
        return None
    sizes = [pattern.rail, *(size for _, size in pattern.bars), pattern.rail]
    # Blended double edges, missing bars and broad smears are inconclusive.
    if any(abs(b-a-size*scale) > max(2.5, size*scale*.23)
           for (a, b), size in zip(runs, sizes)):
        return None
    ref = pattern.reference + pattern.rail/2
    ratio = (pattern.width() - 2*ref) / (centers[-1] - centers[0])
    positions = [(ref + (center-centers[0])*ratio - offset - size/2 - pattern.start_x) / pattern.step
                 for center, (offset, size) in zip(centers[1:-1], pattern.bars)]
    if max(positions) - min(positions) > .16:
        return None
    return median(positions)


def analyse(video: bytes, width: int, height: int, pattern: ReplayPattern) -> dict:
    """Measure a fixed-size, uncropped replay without synthesizing any frames."""
    from framekite.diagnostics.replay import verified_binary

    if not pattern.bounds or not video or not (480 <= width <= 1920 and 270 <= height <= 1200):
        raise ValueError("缺少测试窗口边界、录像或有效的视频尺寸")
    frame_w, frame_h, dx, dy, dpr = pattern.bounds
    sx, sy = width/frame_w, height/frame_h
    if abs(sx/sy-1) > .015 or pattern.step*dpr*sx < 8:
        raise ValueError("录像与 DWM 窗口比例不一致或位移分辨率过低")
    ref = pattern.reference + pattern.rail/2
    left = (dx+ref*dpr)*sx
    right = (dx+(pattern.width()-ref)*dpr)*sx
    center = (dy+pattern.height()*dpr/2)*sy
    half = int(height*.075)
    top = round((center-half)/2)*2
    # Decode only a central band, averaged vertically into four independent
    # scan lines. Keep native horizontal resolution and original frame count.
    command = [str(verified_binary("ffmpeg")), "-hide_banner", "-loglevel", "error",
               "-nostdin", "-protocol_whitelist", "pipe", "-f", "mp4", "-i", "pipe:0",
               "-map", "0:v:0", "-an", "-sn", "-dn",
               "-vf", f"crop={width}:{2*half}:0:{top},scale={width}:{_ROWS}:flags=area,format=gray",
               "-fps_mode", "passthrough", "-pix_fmt", "gray", "-f", "rawvideo", "pipe:1"]
    result = subprocess.run(command, input=video, capture_output=True, timeout=40,
                            creationflags=subprocess.CREATE_NO_WINDOW)
    stride = width * _ROWS
    data = result.stdout
    if result.returncode or not data or len(data) % stride:
        error = result.stderr[:360].decode("utf-8", "replace")
        raise RuntimeError(f"无法解码测试录像 {error}")

    frames = len(data) // stride
    original = intermediate = changed = 0
    unique_real, unique_between = set(), set()
    samples = []
    last = None
    for i in range(frames):
        base = i * stride
        rows = [_position(data[j:j+width], pattern, left, right, sx*dpr)
                for j in range(base, base+stride, width)]
        positions = [x for x in rows if x is not None]
        if len(positions) < 3 or max(positions)-min(positions) > .14:
            continue
        pos = median(positions)
        if not -.1 <= pos <= pattern.steps+.1:
            continue
        distance = abs(pos-round(pos))
        if distance <= .10:
            original += 1
            unique_real.add(round(pos))
            kind = "original"
        elif abs(distance-1/3) <= .11:
            intermediate += 1
            unique_between.add(round(pos*3))
            kind = "intermediate"
        else:
            continue
        if last is None or abs(pos-last) > .16:
            if last is not None:
                changed += 1
            if len(samples) < 16 or (kind == "intermediate" and intermediate == 1):
                samples.append({"frame": i, "step": round(pos, 3), "kind": kind})
            last = pos
    valid = original + intermediate
    return dict(frames=frames, valid=valid, original=original, intermediate=intermediate,
                ambiguous=frames-valid, changed=changed, original_positions=len(unique_real),
                intermediate_positions=len(unique_between), samples=samples,
                verified=valid >= 6 and changed >= 4 and len(unique_between) >= 4)
