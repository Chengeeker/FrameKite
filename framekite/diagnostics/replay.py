"""Opt-in post-generation video. A bounded RAM buffer, scoped to one SM output."""
from collections import deque
from functools import lru_cache
import hashlib
import json
from pathlib import Path
import subprocess
import tempfile
import threading
import time

from framekite import LOCAL
from framekite import windows_api as win

_ROOT = LOCAL
_BIN = _ROOT / "ffmpeg-9.1-essentials_build" / "bin"
_HASH = {
    "ffmpeg": "ed8f66cb877087a96f5bbb40a2944f0e764f2ad8870d5cb647360d912e62bc07",
    "ffprobe": "df0199f606faa88e9ad192732a7c3987acfb647663534c297772e17730611a08",
}
BEFORE, AFTER = 5, 5
FPS = 100
QUALITY_FPS = 120
MAX_BUFFER = 48 * 1024**2
VIDEO_FLAGS = subprocess.CREATE_NO_WINDOW | subprocess.BELOW_NORMAL_PRIORITY_CLASS


@lru_cache(maxsize=4)
def _sha(path, size, mtime_ns):
    with path.open("rb") as src:
        return hashlib.file_digest(src, "sha256").hexdigest()


def verified_binary(name="ffmpeg"):
    if name not in _HASH:
        raise ValueError("不支持的工具")
    path = _BIN / (name + ".exe")
    stat = path.stat()
    if _sha(path, stat.st_size, stat.st_mtime_ns) != _HASH[name]:
        raise ValueError("视频工具校验失败")
    return path


def dimensions(w, h, *, quality=False):
    max_w, max_h = (1280, 720) if quality else (960, 540)
    scale = min(1, max_w/w, max_h/h)
    return tuple(max(2,round(side*scale/2)*2) for side in (w,h))


def capture_command(hwnd, width, height, *, quality=False):
    if not hwnd or hwnd < 1:
        raise ValueError("缺少输出窗口")
    # Keep a little margin above 90 to avoid phase-locking to a 60 Hz
    # source on a 180 Hz desktop. No output frame duplication or GPU readback.
    fps = QUALITY_FPS if quality else FPS
    preset, rate, peak, buf = ("p2", "14M", "20M", "10M") if quality else ("p1", "8M", "12M", "6M")
    return [str(verified_binary()), "-hide_banner", "-loglevel", "warning", "-nostdin",
            "-filter_complex", f"gfxcapture=hwnd={int(hwnd)}:capture_cursor=0:max_framerate={fps}:"
            f"width={width}:height={height}:resize_mode=scale_aspect:output_fmt=8bit[v]",
            "-map", "[v]", "-an", "-c:v", "h264_nvenc", "-preset", preset, "-tune", "ll",
            "-multipass", "disabled",
            "-bf", "0", "-rc-lookahead", "0", "-delay", "0", "-g", "30", "-forced-idr", "1",
            "-force_key_frames", "expr:gte(t,n_forced*0.25)", "-b:v", rate, "-maxrate", peak,
            "-bufsize", buf, "-fps_mode", "vfr", "-video_track_timescale", "90000",
            "-movflags", "+frag_keyframe+empty_moov+default_base_moof+skip_trailer",
            "-flush_packets", "1", "-f", "mp4", "pipe:1"]


def _output(hwnd, pid, *, lossless=False):
    name = win.c.create_unicode_buffer(128)
    return (win.owner(hwnd) == pid and win.user.GetClassNameW(hwnd, name, len(name))
            and name.value == ("LosslessScaling" if lossless else "SuperMotionOutput"))


def output_window(pid, *, lossless=False):
    """Never use the foreground window, desktop, or a title-only match."""
    matches = []

    @win.c.WINFUNCTYPE(win.w.BOOL, win.w.HWND, win.w.LPARAM)
    def visit(hwnd, _):
        if _output(hwnd, pid,lossless=lossless):
            geom = win.window_geometry(hwnd, pid)
            if geom:
                matches.append((hwnd, geom))
        return True

    if win.user.EnumWindows(visit, 0) and len(matches) == 1:
        return matches[0]


def _box(pipe, expected, prefix=b""):
    header = pipe.read(8)
    size = int.from_bytes(header[:4], "big")
    limit = 8*1024**2 if expected == b"mdat" else 65536
    if header[4:] != expected or not 8 < size <= limit:
        raise ValueError("无效的视频分段")
    # Read the mdat payload straight into its final buffer. Never resize or
    # reuse this allocation once ownership passes to the rolling buffer.
    data = bytearray(len(prefix)+size)
    data[:len(prefix)] = prefix
    data[len(prefix):len(prefix)+8] = header
    if pipe.readinto(memoryview(data)[len(prefix)+8:]) != size-8:
        raise ValueError("视频分段中断")
    return data


def _run_tool(args, data=None):
    return subprocess.run(args, input=data, check=True, stdout=subprocess.PIPE, timeout=12,
                          stderr=subprocess.DEVNULL, creationflags=VIDEO_FLAGS).stdout


class Clip:
    """References immutable fragments. All copying, muxing and probing run off Qt."""
    def __init__(self, init, parts, mark, *, quality=False, lossless=False):
        self.init, self.parts, self.mark = init, parts, mark
        self.quality = quality
        self.lossless = lossless

    def encode(self):
        # Each fragment starts with an IDR. Copy packets verbatim and rebase the
        # timestamps to the selected clip, preserving the variable frame rate.
        payload = b"".join([self.init]+[part for _,part in self.parts])
        with tempfile.TemporaryDirectory(dir=_ROOT, prefix="replay-") as tmp:
            out = Path(tmp)/"replay.mp4"
            # Reserve space for the index up front. A single video track with
            # up to 12 s × 120 packets/s fits easily in 64 KiB. This leaves
            # the MP4 pipe-readable without rewriting the entire file.
            _run_tool([verified_binary(), "-v", "error", "-nostdin", "-protocol_whitelist", "pipe",
                       "-threads", "1", "-f", "mp4", "-i", "pipe:0", "-map", "0:v:0", "-c:v", "copy",
                       "-moov_size", "65536", out], payload)
            del payload
            probe = json.loads(_run_tool([verified_binary("ffprobe"), "-v", "error", "-select_streams",
                    "v:0", "-threads", "1", "-show_entries", "stream=duration,width,height:packet=pts_time",
                    "-of", "json", out]))
            stream = probe["streams"][0]
            pts = [round(float(pkt["pts_time"])*1000) for pkt in probe["packets"]]
            duration = float(stream["duration"])
            if (not 0 < duration <= 12 or not pts or pts[0] != 0 or
                    any(a >= b for a,b in zip(pts,pts[1:]))):
                raise ValueError("视频时间轴异常")
            marker = min(duration,max(0, duration - (self.parts[-1][0]-self.mark)))
            meta = dict(file="replay.mp4", source="LosslessScaling" if self.lossless else "SuperMotionOutput",
                        encoder="h264_nvenc",
                        mode="quality" if self.quality else "performance",
                        max_fps=QUALITY_FPS if self.quality else FPS,
                        width=stream["width"], height=stream["height"], pts_ms=pts,
                        duration=round(duration,3), mark_sec=round(marker,3), fps=round(len(pts)/duration,2),
                        partial=marker < BEFORE-.25 or duration-marker < AFTER-.25)
            return out.read_bytes(), meta


class Ring:
    """Bound by both time and bytes. A mark needs five seconds on either side."""
    def __init__(self, *, quality=False, lossless=False):
        self.lock = threading.Lock()
        self.quality = quality
        self.lossless = lossless
        self.init = b""
        self.parts = deque()
        self.size = 0

    def add(self, end, fragment):
        with self.lock:
            self.parts.append((end, fragment))
            self.size += len(fragment)
            while self.parts and (self.size > MAX_BUFFER or self.parts[0][0] < end-BEFORE-AFTER-1):
                self.size -= len(self.parts.popleft()[1])

    def clear(self):
        with self.lock:
            self.parts.clear()
            self.size = 0

    def span(self, now):
        with self.lock:
            if self.parts and now-self.parts[-1][0] < 1:
                return self.parts[-1][0]-self.parts[0][0]
        return 0

    def through(self, target):
        with self.lock:
            return bool(self.parts and self.parts[-1][0] >= target)

    def snapshot(self, mark):
        # The timestamp of a complete GOP is when the next keyframe arrived.
        # Include the GOP straddling each edge, within ~250 ms in steady motion.
        with self.lock:
            parts = []
            for end,part in self.parts:
                if end < mark-BEFORE:
                    continue
                if end > mark+AFTER+1:
                    break
                parts.append((end,part))
                if end >= mark+AFTER:
                    break
            if self.init and parts:
                return Clip(self.init, parts, mark, quality=self.quality,lossless=self.lossless)


class ReplayCapture:
    """Own one hidden capture process and drain it without touching the engine."""
    def __init__(self, source_hwnd, source_pid, worker_pid, *, quality=False,lossless=False):
        self.lossless = lossless
        self.source_hwnd, self.source_pid, self.worker_pid = source_hwnd, source_pid, worker_pid
        self.ring = Ring(quality=quality,lossless=lossless)
        self.error = ""
        self.process = None
        self.cancel = threading.Event()
        self.reader = threading.Thread(target=self._capture, name="replay-capture", daemon=True)
        self.reader.start()

    def _matches(self, hwnd):
        return (self.source_pid != self.worker_pid and win.owner(self.source_hwnd) == self.source_pid
                and _output(hwnd,self.worker_pid,lossless=self.lossless))

    def _capture(self):
        try:
            verified_binary()
            verified_binary("ffprobe")
            while not self.cancel.is_set():
                found = output_window(self.worker_pid,lossless=self.lossless)
                if found:
                    break
                if win.owner(self.source_hwnd) != self.source_pid:
                    return
                self.cancel.wait(.4)
            else:
                return
            hwnd, geom = found
            size = dimensions(geom.client_w, geom.client_h, quality=self.ring.quality)
            cmd = capture_command(hwnd, *size, quality=self.ring.quality)
            if self.cancel.is_set() or not self._matches(hwnd):
                return
            with subprocess.Popen(cmd, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                                  stderr=subprocess.DEVNULL, creationflags=VIDEO_FLAGS) as proc:
                self.process = proc
                try:
                    if self.cancel.is_set() or not self._matches(hwnd):
                        return
                    self.ring.init = _box(proc.stdout, b"ftyp")+_box(proc.stdout, b"moov")
                    while not self.cancel.is_set():
                        moof = _box(proc.stdout, b"moof")
                        fragment = _box(proc.stdout, b"mdat", moof)
                        if self.cancel.is_set() or not self._matches(hwnd):
                            return
                        self.ring.add(time.monotonic(),fragment)
                finally:
                    if proc.poll() is None:
                        proc.kill()
                    self.process = None
        except (ValueError, OSError, subprocess.SubprocessError):
            if not self.cancel.is_set():
                self.error = "回放不可用，请检查视频组件、窗口捕获和 NVENC。性能记录仍可用。"
        finally:
            if self.cancel.is_set():
                self.ring.clear()

    def status(self):
        if self.error:
            return self.error
        duration = self.ring.span(time.monotonic())
        if duration >= BEFORE:
            return "回放已就绪，按快捷键可保存前后各约 5 秒。"
        if not duration:
            return "等待补帧输出窗口和视频数据…"
        return f"正在缓存补帧画面，已有约 {duration:.1f} 秒。"

    def ready(self):
        return self.ring.span(time.monotonic()) >= BEFORE

    def snapshot(self, mark):
        return self.ring.snapshot(mark)

    def close(self):
        self.cancel.set()
        proc = self.process
        if proc is not None:
            try:
                proc.kill()
            except OSError:
                pass
        self.ring.clear()

    def join(self):
        self.reader.join(3)
