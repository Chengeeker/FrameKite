"""Silent in-panel playback. The only FFmpeg input and output are anonymous pipes."""
from bisect import bisect_right
import math
import queue
import subprocess
import threading
import time

from PySide6.QtCore import QObject, QSignalBlocker, QSize, Qt, QTimer
from PySide6.QtGui import QColor, QImage, QPainter, QPen
from PySide6.QtWidgets import (QApplication, QHBoxLayout, QLabel, QPushButton, QSizePolicy,
                               QVBoxLayout, QWidget)

from framekite.ui.qt_style import ACCENT, SUB, WARM, Slider


_WIDTH, _HEIGHT = 768, 432
_FRAME = _WIDTH * _HEIGHT * 3


def _feed(pipe, video):
    try:
        with pipe:
            pipe.write(video)
    except (OSError, ValueError):
        pass  # Seek, early EOF or closing the viewer can close the other end.


class _Decoder:
    """A bounded queue backpressures stdout, including while the player is paused."""

    def __init__(self, video, first, limit):
        self.frames = queue.Queue(maxsize=3)
        self.cancelled = threading.Event()
        self.process = None
        self.done = False
        self.error = ""
        threading.Thread(target=self._run, args=(video, first, limit),
                         name="replay-decode", daemon=True).start()

    def cancel(self):
        self.cancelled.set()
        process = self.process
        if process is not None:
            try:
                process.kill()
            except OSError:
                pass

    def _run(self, video, first, limit):
        try:
            from framekite.diagnostics.replay import verified_binary
            binary = verified_binary("ffmpeg")
            if self.cancelled.is_set():
                return
            # Trim by frame index: rounding a millisecond seek to the MP4 timebase
            # can otherwise drop the exact VFR frame chosen in the timeline.
            filters = (f"trim=start_frame={first},setpts=PTS-STARTPTS,"
                       f"scale={_WIDTH}:{_HEIGHT}:force_original_aspect_ratio=decrease:flags=fast_bilinear,"
                       f"pad={_WIDTH}:{_HEIGHT}:(ow-iw)/2:(oh-ih)/2")
            args = [str(binary), "-nostdin", "-loglevel", "error", "-threads", "2",
                    "-filter_threads", "1", "-protocol_whitelist", "pipe", "-f", "mov",
                    "-i", "pipe:0", "-map", "0:v:0", "-an", "-sn", "-dn", "-vf", filters,
                    "-frames:v", str(limit), "-fps_mode", "passthrough", "-threads:v", "1", "-pix_fmt", "rgb24",
                    "-f", "rawvideo", "pipe:1"]
            with subprocess.Popen(args, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                  stderr=subprocess.DEVNULL, creationflags=subprocess.CREATE_NO_WINDOW) as proc:
                self.process = proc
                try:
                    if self.cancelled.is_set():
                        return
                    threading.Thread(target=_feed, args=(proc.stdin, video), name="replay-input",
                                     daemon=True).start()
                    while not self.cancelled.is_set():
                        frame = proc.stdout.read(_FRAME)
                        if not frame:
                            if proc.wait(timeout=3):
                                self.error = "视频解码失败"
                            break
                        if len(frame) != _FRAME:
                            self.error = "回放画面不完整"
                            break
                        while not self.cancelled.is_set():
                            try:
                                self.frames.put(frame, timeout=.05)
                                break
                            except queue.Full:
                                pass
                finally:
                    if proc.poll() is None:
                        proc.kill()
                    self.process = None
        except (ImportError, OSError, RuntimeError, ValueError, subprocess.SubprocessError):
            self.error = "无法启动或完成回放，请检查本地解码器和视频文件"
        finally:
            self.done = True


class _Canvas(QWidget):
    def __init__(self):
        super().__init__()
        self.setMinimumSize(432, 160)
        self.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Expanding)
        self.image = QImage()
        self.message = "正在准备回放…"

    def sizeHint(self):
        return QSize(672, 378)

    def paintEvent(self, event):
        with QPainter(self) as painter:
            painter.fillRect(self.rect(), QColor("#0b1013"))
            if self.message:
                painter.setPen(QColor(SUB))
                painter.drawText(self.rect(), Qt.AlignCenter, self.message)
            else:
                size = self.image.size().scaled(self.size(), Qt.KeepAspectRatio)
                target = self.rect()
                target.setSize(size)
                target.moveCenter(self.rect().center())
                painter.drawImage(target, self.image)


class _Timeline(Slider):
    def __init__(self, duration, marker):
        super().__init__(0, "回放进度")
        self.setMaximum(round(duration*1000))
        self.setTracking(False)
        self.marker = marker / duration

    def paintEvent(self, event):
        super().paintEvent(event)
        with QPainter(self) as painter:
            painter.setPen(QPen(QColor(WARM), 2))
            x = round(9 + self.marker*(self.width()-18))
            painter.drawLine(x, 2, x, self.height()-3)


def _number(data, key, fallback, low, high):
    value = data.get(key)
    return float(value) if type(value) in (float, int) and low <= value <= high else fallback


def _timestamps(data, duration):
    values = data.get("pts_ms")
    if not isinstance(values, list) or not values or values[0] != 0:
        return ()
    previous = 0
    for value in values:
        if type(value) is not int or not previous <= value <= duration*1000 + 1:
            return ()
        previous = value
    return tuple(value / 1000 for value in values)


class ReplayPlayer(QWidget):
    def __init__(self, metadata, video, parent=None):
        super().__init__(parent)
        self.setObjectName("replayPlayer")
        self.video = video
        self.duration = _number(metadata, "duration", 0, .001, 3600)
        self.fps = _number(metadata, "fps", 60, 1, 240)
        self.mark_sec = _number(metadata, "mark_sec", 0, 0, self.duration)
        self.pts = _timestamps(metadata, self.duration)
        self.current_frame = -1
        self.frame_count = 0
        self.speed = 1.0
        self.position = 0.
        self.paused = self.ended = False
        self.error = ""
        self.decoder = None
        self.timer = QTimer(self, singleShot=True)
        self.timer.setTimerType(Qt.PreciseTimer)
        self.timer.timeout.connect(self._tick)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(5)
        width = _number(metadata, "width", 0, 1, 65535)
        height = _number(metadata, "height", 0, 1, 65535)
        resolution = f"{width:g} × {height:g}   ·   " if width and height else ""
        partial = "   ·   标记前后画面不全" if metadata.get("partial") else ""
        info = QLabel(f"视频回放    {resolution}平均 {self.fps:.1f} FPS   ·   {self.duration:.2f} 秒{partial}")
        info.setObjectName("hint")
        layout.addWidget(info)
        self.canvas = _Canvas()
        layout.addWidget(self.canvas, 1)
        self.timeline = _Timeline(self.duration or 1, self.mark_sec)
        self.timeline.valueChanged.connect(lambda ms: self._seek(ms/1000))
        layout.addWidget(self.timeline)
        controls = QHBoxLayout()
        layout.addLayout(controls)
        self.play_button = QPushButton("暂停")
        self.play_button.clicked.connect(self._toggle)
        self.slow_button = QPushButton("0.25× 慢放")
        self.slow_button.setCheckable(True)
        self.slow_button.setStyleSheet(f"QPushButton:checked {{background: #255543; color: {ACCENT};}}")
        self.slow_button.toggled.connect(self._speed)
        self.mark_button = QPushButton(f"定位标记   {self.mark_sec:.2f} 秒")
        self.mark_button.setStyleSheet(f"color: {WARM}")
        self.mark_button.clicked.connect(lambda: self._seek(self.mark_sec))
        for button in (self.play_button, self.slow_button, self.mark_button):
            button.setAutoDefault(False)
            button.setCursor(Qt.PointingHandCursor)
            controls.addWidget(button)
        controls.addStretch(1)
        self.clock = QLabel()
        self.clock.setObjectName("hint")
        controls.addWidget(self.clock)
        QApplication.instance().aboutToQuit.connect(self.shutdown)
        if self.video and self.duration:
            self._seek(0)
        else:
            self._fail("此记录的视频缺失或时长无效")

    def _seek(self, seconds):
        if not self.video:
            return
        if self.decoder:
            QObject.disconnect(self._cleanup)
            self.decoder.cancel()
        self.ended = False
        self.current_frame = -1
        self._remaining = 0.
        if self.pts:
            self.first = bisect_right(self.pts, seconds)-1 if seconds > 0 else 0
            limit = len(self.pts)-self.first
        else:
            # Older reports only contain a mean rate. Keep every decoded frame.
            self.first = min(int(seconds*self.fps), math.ceil(self.duration*self.fps)-1)
            limit = math.ceil(self.duration*240)
        self.position = self._time_at(self.first)
        self.canvas.message = "正在准备回放…"
        self.canvas.update()
        self.decoder = _Decoder(self.video, self.first, limit)
        self._cleanup = self.destroyed.connect(self.decoder.cancel)
        self._due = time.monotonic()
        self._update_controls()
        self.timer.start(8)

    def _time_at(self, index):
        if not self.pts:
            return min(self.duration, index/self.fps)
        return self.pts[index] if index < len(self.pts) else self.duration

    def _arm(self):
        self._due = time.monotonic() + self._remaining/self.speed
        self.timer.start(max(1, math.ceil(self._remaining/self.speed*1000)))

    def _toggle(self):
        self.paused = not self.paused
        if self.ended:
            self._seek(0)
            return
        if self.paused and self.current_frame >= 0:
            self._remaining = max(0., self._due-time.monotonic())*self.speed
            self.timer.stop()
        elif not self.paused:
            self._arm()
        self._update_controls()

    def _speed(self, slow):
        speed = .25 if slow else 1.
        if not self.paused and self.current_frame >= 0:
            self._remaining = max(0., self._due-time.monotonic())*self.speed
            self.speed = speed
            self._arm()
        else:
            self.speed = speed

    def pause_when_hidden(self, index):
        if index and not self.paused and not self.error:
            self._toggle()

    def _update_controls(self):
        self.play_button.setText("重播" if self.ended else "播放" if self.paused else "暂停")
        self.clock.setText(f"{self.position:.2f} / {self.duration:.2f} 秒")
        if not self.timeline.isSliderDown():
            with QSignalBlocker(self.timeline):
                self.timeline.setValue(round(self.position*1000))

    def _tick(self):
        if self.paused and self.current_frame >= 0:
            return
        try:
            frame = self.decoder.frames.get_nowait()
        except queue.Empty:
            if self.decoder.done and self.decoder.frames.empty():
                if self.decoder.error or self.current_frame < 0:
                    self._fail(self.decoder.error or "未能解码回放画面")
                    return
                self.ended = self.paused = True
                self.position = self.duration
                self._update_controls()
            elif time.monotonic() - self._due > 15:
                self._fail("回放解码超时")
            else:
                self.timer.start(6)
            return
        now = time.monotonic()
        if self.current_frame < 0:
            self.current_frame = self.first
            self._due = now
        else:
            self.current_frame += 1
            # Only normal speed may discard an already expired display interval.
            # At 0.25x every original decoded frame is presented in order.
            if self.speed == 1:
                for _ in range(2):
                    delta = self._time_at(self.current_frame+1) - self._time_at(self.current_frame)
                    if self._due + delta > now:
                        break
                    try:
                        frame = self.decoder.frames.get_nowait()
                    except queue.Empty:
                        break
                    self.current_frame += 1
                    self._due += delta
        self.canvas.message = ""
        self.canvas.image = QImage(frame, _WIDTH, _HEIGHT, _WIDTH*3, QImage.Format_RGB888)
        self.canvas.frame = frame  # QImage wraps the RGB buffer without copying.
        self.canvas.update()
        self.frame_count += 1
        self.position = self._time_at(self.current_frame)
        self._update_controls()
        self._remaining = max(.001, self._time_at(self.current_frame+1) - self.position)
        if not self.paused:
            self._due = max(now, self._due + self._remaining/self.speed)
            self.timer.start(max(1, math.ceil((self._due-time.monotonic())*1000)))

    def _fail(self, message):
        self.error = self.canvas.message = message
        self.canvas.update()
        self.shutdown()
        self.setEnabled(False)

    def shutdown(self):
        self.timer.stop()
        self.paused = True
        if self.decoder:
            self.decoder.cancel()
        self.video = None
