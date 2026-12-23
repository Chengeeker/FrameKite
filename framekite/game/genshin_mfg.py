"""External Genshin DLSS-G controller. No game directory writes or DLL deployment."""
import argparse
import ctypes
import hashlib
import json
import os
from pathlib import Path
import queue
import re
import subprocess
import sys
import threading
import time

if __name__ == "__main__" and not __package__:
    sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from framekite import LOCAL, MANIFEST, ROOT
from framekite import windows_api as win
from framekite import nv_desktop
from framekite.game import capture_pacing
from framekite.game.profiles import (DEFAULTS, SHORT_BUFFER, SMART_BUFFER, LANCZOS, FSR1, ANIME4K,
                      TEXT_SMOOTH, validate, alternative, EXTRA_DEFAULTS)
from framekite.game.smart_pacing import SmartPacing
from framekite.game.turn_guard import TurnGuard
from framekite.install_paths import GAME

ENGINE = LOCAL / "portable" / "Engine"
WORKER = ENGINE / "nvngx.dll"
RUNTIME = ENGINE / "libraries" / "nvngx_dlssg.dll"
CADENCE = re.compile(r"\[dlssg\] cadence: source=(\d+) real=(\d+) generated=(\d+) seconds=([\d.]+) multiplier=(\d+)")
GENERATION_SIZE = re.compile(r"\[dlssg\] DLSS MFG [2-6]x enabled at (\d{1,5})x(\d{1,5}), format=\d{1,3}\b")
# Super Motion 1.1.5. Only the stable, numeric part of each trace is used.
LATENCY = re.compile(
    r"\[latency\] desktop -> screen: avg (\d{1,10}(?:\.\d+)?) ms, p95 (\d{1,10}(?:\.\d+)?) ms "
    r"over (\d{1,10}) frames; Present -> screen avg (\d{1,10}(?:\.\d+)?) ms\b")
PACING = re.compile(
    r"\[dlssg\] pacing: every frame (\d{1,10}(?:\.\d+)?) ms after its moment \(Queue target \d+\), "
    r"(\d{1,10}) of (\d{1,10}) pairs came late, (\d{1,10}) frames in between passed over, "
    r"(\d{1,10}) pairs dropped\b")
GUARD = re.compile(r"\[guard\] in (\d{1,10}) of (\d{1,10}) pairs\b")
CAP_COUNT = re.compile(r"\[capcount\] callbacks (\d{1,9}), frames (\d{1,9}), "
                       r"replaced in the callback (\d{1,9}), in the loop (\d{1,9}), taken (\d{1,9})\b")
OVERLAY = re.compile(r"\[overlay\] NVIDIA's overlay \(nvspcap64\.dll\) (IS|is not) in the engine\b")
SIGNED_SDK = "[dlssg] FG runtime from native\\libraries\\ (BYO, verified NVIDIA signature)"
HUD_UNAVAILABLE = "[hud] SMHUD is not available"
# Lowering our output under NVIDIA's desktop statistics layer is a one-shot
# race. Retrying it forever makes the overlay and the game title flicker.
DESKTOP_RETRY_LIMIT = 6
# Super Motion 1.1.5 reports the cropped client separately from the WGC frame
# (which may also contain a caption and borders).
PLACEMENT = re.compile(r"\[upscale\] (\d+)x(\d+) of the window -> (\d+)x(\d+) on the (\d+)x(\d+) screen\b")
PICTURE = "[screen] window shown with its first picture"
RETURNED = "[window] the window is back - output shown"
UPSCALE_ERRORS = (" failed", "compiler unavailable", "no descriptor heap", "cannot write format",
                  "the pointer thread did not start", "HDR is kept as HDR")


def desktop_next_delay(state, spent):
    """Return the short retry delay, or None to keep the normal cadence.

    Only a "pending" result means SetWindowPos was issued and the order still
    needs confirming. Repeating that call every tick reorders the whole topmost
    band, which is visible as the NVIDIA overlay and the game title flickering.
    Win the race a few times, then leave the composition alone.

    `spent` is the shared budget across rebinds: a window-mode change must not
    hand back a fresh allowance, or the flicker returns on every switch.
    """
    if state!="pending" or spent>=DESKTOP_RETRY_LIMIT:
        return None
    return .15


def overlay_target(source_pid, worker_pid):
    """Best-effort, on-demand diagnostic. Never assume a loaded module selects a PID."""
    root = os.environ.get("LOCALAPPDATA")
    if not root:
        return "unknown"
    path = Path(root) / "NVIDIA Corporation" / "NVIDIA Overlay" / "CxNative_NVIDIA Overlay.log"
    try:
        with path.open("rb") as log:
            end = log.seek(0, os.SEEK_END)
            log.seek(max(0, end - 512*1024))
            data = log.read(512*1024)
    except OSError:
        return "unknown"
    # A partial write at EOF makes the last selection indeterminate. Do not
    # fall back to an older PID in that case or expose unrelated process IDs.
    marker = b"FrameViewTasks.cpp:"
    records = [line for line in data.splitlines(keepends=True)
               if marker in line and b"SetProcessId processId" in line]
    if not records:
        return "unknown"
    match = re.search(rb"SetProcessId processId (\d{1,10})[ \t]*\r?\n$", records[-1])
    if not match:
        return "unknown"
    return {0: "none", source_pid: "source", worker_pid: "worker"}.get(int(match[1]), "other")


def verify_files():
    manifest = json.loads(MANIFEST.read_text("utf-8"))
    files = {p.relative_to(ENGINE).as_posix(): p for p in ENGINE.rglob("*") if p.is_file()}
    required = {WORKER.name, RUNTIME.relative_to(ENGINE).as_posix()}
    if set(files) != set(manifest) or not required <= files.keys():
        raise RuntimeError("引擎文件缺失或有额外文件，请查阅 README 恢复原始便携包。")
    for name, path in files.items():
        if path.resolve() != path:
            raise RuntimeError(f"引擎文件位置异常 {name}")
        with path.open("rb") as stream:
            if hashlib.file_digest(stream, "sha256").hexdigest() != manifest[name]:
                raise RuntimeError(f"引擎文件校验失败 {name}")


def check_device():
    if not GAME.is_file():
        raise RuntimeError(f"未找到 {GAME}")
    if sys.getwindowsversion().build < 22000 or ctypes.sizeof(ctypes.c_void_p) != 8:
        raise RuntimeError("此配置需要 64 位 Python 和 Windows 11 的单窗口捕获。")
    smi = Path(os.environ["SystemRoot"]) / "System32" / "nvidia-smi.exe"
    gpu = subprocess.check_output([str(smi), "--query-gpu=name,driver_version",
                                    "--format=csv,noheader"], text=True, timeout=12,
                                  creationflags=subprocess.CREATE_NO_WINDOW).strip()
    if len(gpu.splitlines()) != 1 or not re.search(r"\bRTX 50\d\d\b", gpu):
        raise RuntimeError(f"本配置仅用于单张 RTX 50 系显卡，当前检测结果为 {gpu}")
    return gpu


def preflight():
    gpu = check_device()
    verify_files()
    print(f"{gpu}  ·  外置 DLSS 多帧生成")
    win.check_profile()
    print("引擎文件校验通过，未发现已有的同名驱动配置。")
    return gpu


def ensure_engine_available():
    # Starting another copy of this engine would tell the existing one to stop.
    open_mutex = win.kernel.OpenMutexW
    open_mutex.argtypes = (ctypes.c_uint32, ctypes.c_int, ctypes.c_wchar_p)
    open_mutex.restype = ctypes.c_void_p
    handle = open_mutex(0x00100000, False, r"Local\SuperMotionEngine")  # SYNCHRONIZE
    if handle:
        win.kernel.CloseHandle(handle)
        raise RuntimeError("另一个 MFG SUPER MOTION 引擎正在运行，请先将它退出。")
    if ctypes.get_last_error() != 2:  # ERROR_FILE_NOT_FOUND
        raise RuntimeError("无法确认外置引擎是否已在运行。")


def effect_options(settings):
    values = validate(settings)
    if alternative(values):
        raise ValueError("当前配置使用独立引擎，不能转交给 DLSS-G。")
    for name in EXTRA_DEFAULTS:
        values.pop(name, None)
    values.pop("turn_only")  # Accepted only for old files.
    values.pop("first_pacing")  # Controller policy, never an engine argument.
    generating = values.pop("fg_enabled")
    scaling = values.pop("scale_enabled")
    mode = values.pop("scale_mode")
    values.pop("fg_backend")  # GUI routing only, never a native engine option.
    values.pop("nv_overlay")  # SM reads the environment before parsing any arguments.
    # The engine expects 0 (fixed), 1 (refresh) or a target FPS, not GUI flags.
    follow = values.pop("match_refresh")
    target = values.pop("target_fps")
    values["smooth"] = int(values["queue"] == SHORT_BUFFER)
    if values["queue"] in (SHORT_BUFFER, SMART_BUFFER):
        # Smooth already implies EvenOn inside SM. Leave the saved beat
        # switch intact so returning to another queue restores that choice.
        values.update(queue=0, fixed_beat=1)
    if values["adaptive"]:
        values.update(multiplier=6, screen_limit=0, adaptive=1 if follow else target)
    if scaling:
        # Scaled output uses edge-directed Lanczos-2 for kind 1, EASU for
        # kind 6. Kind 4 only dispatches the Anime4K passes above zero.
        kind = {LANCZOS: 1, FSR1: 6, ANIME4K: 4, TEXT_SMOOTH: 1}[mode]
        if mode == TEXT_SMOOTH:
            # SM 1.1.5 ScaleMain selects clamped Catmull-Rom before EASU
            # and Lanczos. Bypass the sharpening pass without editing the preset.
            values["sharpness"] = 0
        if kind == 4 and not values["sharpness"]:
            values["sharpness"] = 30
    else:
        kind = int(values["sharpness"] > 0)
    if not generating:
        values.update(counter=0, adaptive=0, guard=0, smooth=0, queue=0, screen_limit=0,
                      flow=100, hud_ai=0, msm_tri=0, still=0)
    return {**values, "upscaler": kind, "upscale_perf": int(scaling and mode == TEXT_SMOOTH),
            "window_mode": 1 if scaling else 2, "mfg": generating}


def options(hwnd, multiplier, counter, *, settings=None):
    if not hwnd:
        raise ValueError("无效的目标窗口。")
    if settings is None:
        settings = {"multiplier": multiplier, "counter": int(counter)}
    return {
        "hwnd": hwnd, "owner": os.getpid(), "capture_api": 1,
        "source": 0, "monitor": 0, "link": 0, "spout": 0, "aml": 0,
        "generator": 0, "dlssg_preset": 0, "game": 7, "motion": 2,
        "frame_limit": 0, "fit": 0, "sync": 1, "ratio": 0,
        "log": 0, "frame_log": 0, **effect_options(settings),
    }


_TIMING = ("multiplier","adaptive","screen_limit","flow","fixed_beat","queue",
           "low_latency","msm_tri","hud_ai","guard")
_LOCAL_TIMING = ("first_pacing","guard")


def send_latest(worker, changes, applied, emit, *, nv_overlay=0, panel_hud=False,
                smart=False, current=None):
    """Coalesce slider events. A sent event confirms the write, not a measured gain."""
    try:
        latest = changes.get_nowait()
    except queue.Empty:
        return
    while not changes.empty():
        latest = changes.get_nowait()
    latest = validate(latest)
    if not (latest["fg_enabled"] or latest["scale_enabled"]):
        raise RuntimeError("画面缩放和帧生成均已关闭。")
    if latest["nv_overlay"] != nv_overlay:
        raise _Rebind("NVIDIA 叠加层设置已更改。", settings=latest)
    values = effect_options(latest)
    if any(values[key] != applied[key] for key in ("mfg","window_mode")):
        raise _Rebind("运行模式已更改。", settings=latest)
    if panel_hud:
        values["counter"] = 0
    next_smart = bool(values["mfg"] and latest["queue"]==SMART_BUFFER)
    policy_changed = current is not None and any(current[k]!=latest[k] for k in _LOCAL_TIMING)
    if smart and next_smart and not policy_changed and all(values[k]==applied[k] for k in _TIMING):
        # A HUD or profile edit must not cancel an automatic reserve.
        values["smooth"] = applied["smooth"]
    lines = "".join(f"{k}={v}\n" for k, v in values.items() if applied[k] != v)
    if (lines or smart!=next_smart or policy_changed) and worker.poll() is None:
        if lines:
            worker.stdin.write(lines)
            worker.stdin.flush()
        applied.update(values)
        if emit is not None:
            emit({"type": "sent", "settings": latest})


class Meter:
    """Latency covers WGC desktop timestamps to DXGI refresh, not end-to-end input latency."""

    def __init__(self, hwnd, emit=None, *, settings=None):
        self.hwnd = hwnd
        self.emit = emit
        self.scaling = bool(settings and settings["scale_enabled"])
        self.generating = not settings or bool(settings["fg_enabled"])
        self.mfg_off = self.picture = self.scaled_frame = self.ready = False
        self.placement = None
        self.source = False
        self.signed_sdk = False
        self.mapped = False
        self.samples = 0
        self.generated = 0
        self.last_generated = None
        self.real = 0
        self.seconds = 0.0
        self.no_frames = False
        self.fast_source = 0
        self.latency = self.pacing = self.guard = None
        self.capture_count = None
        self.overlay_loaded = None
        self.generation_size = None

    def report(self, kind, **data):
        if self.emit is not None:
            self.emit({"type": kind, **data})

    def scale_details(self, geometry):
        """Requested mode alone is not proof. Verify client, aspect fit and first output."""
        if not (self.source and self.placement and self.picture and geometry):
            return None
        if not self.generating and not self.mfg_off:
            return None
        w, h, dw, dh, sw, sh = self.placement
        # A borderless source already covering the panel is copied directly,
        # so the engine has no first-resize trace to send in that case.
        if not self.scaled_frame and (w,h) != (sw,sh):
            return None
        if (w,h) != geometry[:2] or (sw,sh) != win.bounds(self.hwnd,None,True)[1]:
            raise _Rebind("画面缩放尺寸与游戏客户区或屏幕不符。")
        ratio = min(sw/w,sh/h)
        if min(dw,dh) < 1 or abs(dw-w*ratio) > 1 or abs(dh-h*ratio) > 1 or dw>sw or dh>sh:
            raise RuntimeError("缩放输出未按窗口比例适配显示器。")
        return dict(width=w, height=h, scaled_width=dw, scaled_height=dh,
                    screen_width=sw, screen_height=sh)

    def accept(self, line):
        if self.scaling and "[upscale]" in line:
            if any(tag in line for tag in UPSCALE_ERRORS):
                raise RuntimeError("引擎未能按请求缩放画面，请检查输出格式、HDR 和图形设备。")
            if match := PLACEMENT.search(line):
                placement = tuple(map(int,match.groups()))
                if self.ready and placement != self.placement:
                    raise _Rebind("缩放画面或目标显示器尺寸已更改。")
                self.placement = placement
            elif "[upscale] first scaled frame:" in line:
                self.scaled_frame = True
        elif self.scaling and (PICTURE in line or RETURNED in line):
            self.picture = True
        elif not self.generating and line == "@mfg off":
            self.mfg_off = True
        elif not self.generating and (SIGNED_SDK in line or line.startswith("@mfg ") or CADENCE.search(line)):
            raise RuntimeError("请求仅缩放，但引擎没有关闭帧生成。")
        elif SIGNED_SDK in line:
            self.signed_sdk = True
            self.mapped = False
            self.ready = False
            self.generation_size = None
            self.latency = self.pacing = self.guard = None
        elif match := GENERATION_SIZE.search(line):
            size = tuple(map(int,match.groups()))
            if self.generating and self.signed_sdk and 0 < min(size) and max(size) <= 16384:
                self.generation_size = size
                if self.ready and self.mapped:
                    self.report("generation_size", width=size[0],height=size[1])
        elif "[dlssg] BYO refused" in line:
            raise RuntimeError("引擎未通过官方运行库的签名检查。")
        elif match := OVERLAY.search(line):
            self.overlay_loaded = match[1] == "IS"
            if self.source and self.signed_sdk and self.mapped:
                self.report("overlay", loaded=self.overlay_loaded)
        elif HUD_UNAVAILABLE in line:
            self.report("warning", message="本次未能启用智能界面保护，其他帧生成设置仍可使用。")
        elif line.startswith("@source "):
            parts = line.split()
            expected = "scaled" if self.scaling else "window"
            if (len(parts) != 6 or int(parts[1], 16) != self.hwnd or
                    parts[4:] != ["wgc", expected] or min(map(int, parts[2:4])) < 1):
                raise RuntimeError("捕获来源与指定的单个窗口不符，已停止。")
            self.source = True
            self.report("source", width=int(parts[2]), height=int(parts[3]))
            print("已锁定 WGC 单窗口", f"{parts[2]} × {parts[3]}")
        elif line.startswith(("@error ", "@mfg unavailable", "@mfg off")):
            raise RuntimeError(line)
        elif line.startswith("@mfg "):
            print(f"引擎倍数上限  {line.split()[1]}×")
        elif match := CADENCE.search(line):
            captured, real, made, seconds, multiple = match.groups()
            captured, real, made, seconds = int(captured), int(real), int(made), float(seconds)
            if not self.source or seconds <= 0 or (self.scaling and not self.ready):
                return
            if self.mapped:
                if made and real:
                    self.samples += 1
                self.generated += made
                self.last_generated = made
                self.real += real
                self.seconds += seconds
                if self.signed_sdk:
                    self.report("stats", input_fps=captured / seconds, output_fps=(real + made) / seconds,
                                real=real, generated=made, multiplier=int(multiple))
            if captured == real == made == 0:
                if not self.no_frames:
                    print("暂时没有窗口帧。若已最小化，请还原游戏。")
                self.no_frames = True
                self.fast_source = 0
                return
            self.no_frames = False
            self.fast_source = self.fast_source + 1 if captured / seconds > 90 else 0
            if self.fast_source == 3:
                message = "检测到高帧率输入。已调整帧率上限时可继续使用，请勿叠加其他补帧。"
                self.report("warning", message=message)
                print(message)
            factor = f"{(real+made)/real:.2f}×" if real else "—"
            print(f"捕获 {captured / seconds:5.1f} FPS    提交 {(real+made) / seconds:5.1f} FPS"
                  f"    原始 {real} 帧  +  生成 {made} 帧    实际 {factor}    上限 {multiple}×", flush=True)
        elif not (self.source and self.signed_sdk and self.mapped):
            return
        elif match := LATENCY.search(line):
            avg, p95, frames, present = match.groups()
            frames = int(frames)
            if frames:
                self.latency = dict(avg_ms=float(avg), p95_ms=float(p95),
                                    frames=frames, present_ms=float(present))
                self.report("latency", **self.latency)
        elif match := PACING.search(line):
            late, pairs, skipped, dropped = map(int, match.groups()[1:])
            if pairs and late <= pairs:
                self.pacing = dict(delay_ms=float(match[1]), late=late, pairs=pairs,
                                   skipped=skipped, dropped=dropped)
                self.report("pacing", **self.pacing)
        elif match := GUARD.search(line):
            protected, pairs = map(int, match.groups())
            if 0 < protected <= pairs:
                self.guard = dict(protected=protected, pairs=pairs)
                self.report("guard", **self.guard)
        elif match := CAP_COUNT.search(line):
            callbacks,frames,callback,loop,taken=map(int,match.groups())
            self.capture_count=(frames,callback+loop)
            self.report("capture_counts",callbacks=callbacks,frames=frames,
                        callback=callback,loop=loop,taken=taken)

    def summary(self):
        if not self.generating:
            return "画面缩放已停止。" if self.ready else "尚未确认缩放输出。"
        if not self.samples:
            return "尚无同时确认了运行库和生成帧的有效采样。"
        return (f"已核实的 {self.seconds:.1f} 秒内，引擎提交原始帧 {self.real}，"
                f"生成帧 {self.generated}，平均 {(self.generated + self.real) / self.seconds:.1f} FPS。")


def read_events(pipe, events):
    # Do not persist engine logs, window titles, screenshots, or command lines.
    with pipe:
        for line in pipe:
            if "[upscale]" in line:
                if ("of the window ->" in line or "first scaled frame:" in line
                        or any(tag in line for tag in UPSCALE_ERRORS)):
                    events.put(line.strip())
                continue
            if line.startswith("@") or any(tag in line for tag in (
                    "[dlssg] cadence:", SIGNED_SDK, "[dlssg] BYO refused", HUD_UNAVAILABLE,
                    PICTURE, RETURNED)):
                events.put(line.strip())
                continue
            for pattern in (LATENCY, PACING, GUARD, OVERLAY, CAP_COUNT, GENERATION_SIZE):
                if match := pattern.search(line):
                    events.put(match[0])
                    break


def stop_worker(worker):
    try:
        if worker.poll() is None:
            worker.stdin.write("stop\n")
            worker.stdin.flush()
    except OSError:
        pass
    finally:
        try:
            worker.stdin.close()
        except OSError:
            pass
    try:
        worker.wait(timeout=6)
    except subprocess.TimeoutExpired:
        worker.terminate()  # Only our own external child, never the game.
        worker.wait(timeout=5)


class _Rebind(Exception):
    """Leave the current worker's try/finally before creating another swap chain."""

    def __init__(self, reason="", *, settings=None):
        super().__init__(reason)
        self.settings = settings


def _stable_target(target, cancel):
    hwnd, pid = target
    last = None
    hits = 0
    # Keep the original process. A mode switch can also replace its HWND.
    for attempt in range(150):
        if (cancel and cancel.is_set()) or win.stop_requested():
            return None
        if win.owner(hwnd) != pid:
            candidate = win.foreground_game(GAME)
            if candidate and candidate[1] == pid:
                hwnd = candidate[0]
            elif attempt >= 24:
                return None
        current = win.window_geometry(hwnd, pid)
        if current and (hwnd, current) == last:
            hits += 1
            if hits >= 4:
                return hwnd, pid
        else:
            last, hits = (hwnd, current), 0
        if cancel:
            cancel.wait(.1)
        else:
            time.sleep(.1)
    raise RuntimeError("等待窗口尺寸稳定超时，请还原原神后重新启动帧生成。")


def _matches_frame(size, geometry):
    # WGC includes the title bar; comparing only the client size is incorrect.
    return (abs(geometry.frame_w-size[0]) <= 3 and abs(geometry.frame_h-size[1]) <= 3)


def run(target, multiplier, counter, duration=0, tick=None, *, settings=None, changes=None,
        cancel=None, emit=None, tools=None, fullscreen=None):
    desired = validate(settings if settings is not None else
                       {"multiplier":multiplier, "counter":int(counter)})
    if tools is None and desired["fg_enabled"] and desired["queue"]==SMART_BUFFER:
        from framekite.diagnostics.live_metrics import LiveTools
        tools = LiveTools(native_counter=True)
    restarts = []
    # Shared across rebinds: a window-mode change must not re-arm the short
    # z-order retry, or the NVIDIA overlay flickers again on every switch.
    desktop_budget = [0]

    def forward(event):
        if fullscreen and event["type"] == "source" and (event["width"], event["height"]) != fullscreen:
            raise RuntimeError("捕获画面已离开指定全屏尺寸，已停止帧生成。")
        if event["type"] == "sent":
            desired.update(event["settings"])
        if emit:
            emit(event)

    while True:
        try:
            try:
                if fullscreen:
                    from framekite.game.game_launch import matches_fullscreen
                    if not matches_fullscreen(target, fullscreen):
                        raise RuntimeError("请保持原神 %d×%d 无边框全屏。" % fullscreen)
                return _run_once(target, desired, duration, tick, changes, cancel, forward, tools,
                                 fullscreen=fullscreen, desktop_budget=desktop_budget)
            finally:
                if tools:
                    tools.close()
        except _Rebind as changed:
            if duration:
                raise RuntimeError("限时采样期间窗口或启动设置变化，请稳定后重新采样。") from changed
            requested = changed.settings is not None
            if requested:
                desired.update(changed.settings)
            reason = str(changed)
            print("重新建立窗口捕获。"+reason)
            forward({"type":"resizing", "reason":reason, "requested":requested})
            stable = _stable_target(target, cancel)
            if not stable:
                return Meter(target[0], emit, settings=desired)
            target = stable
            now = time.monotonic()
            restarts = [t for t in restarts if now-t < 15]
            if not requested:
                if len(restarts) >= 3:
                    raise RuntimeError("窗口连续变化或捕获尺寸不匹配，已停止覆盖。请确认窗口模式后重试。")
                restarts.append(now)
            while changes is not None and not changes.empty():
                desired.update(validate(changes.get_nowait()))


def _run_once(target, settings, duration, tick, changes, cancel, emit, tools=None, *, fullscreen=None,
              desktop_budget=None):
    hwnd, pid = target
    if not (settings["fg_enabled"] or settings["scale_enabled"]):
        raise ValueError("画面缩放和帧生成均已关闭。")
    if desktop_budget is None:
        desktop_budget = [0]
    meter = Meter(hwnd, emit, settings=settings)
    if not meter.generating:
        tools = None  # Scaling has no LF_FG_TRACE or DLSS-G runtime.
    applied = options(hwnd, settings["multiplier"], settings["counter"], settings=settings)

    def stopping():
        if (cancel is not None and cancel.is_set()) or win.stop_requested():
            if duration:
                raise RuntimeError("测试提前结束。")
            return True
        return False

    if stopping():
        return meter
    verify_files()
    if stopping():
        return meter
    win.check_profile()
    ensure_engine_available()
    if stopping():
        return meter
    if win.owner(hwnd) != pid:
        raise RuntimeError("目标窗口已改变，请重试。")
    if meter.generating and pid != os.getpid():
        from framekite.game.smooth_motion import check_external
        check_external(pid)
    if fullscreen:
        from framekite.game.game_launch import matches_fullscreen
    geometry = win.window_geometry(hwnd, pid)
    captured_size = None
    panel_hud = bool(tools and not getattr(tools,"native_counter",False))
    if panel_hud:
        applied["counter"] = 0  # Qt draws the two independent rows instead.
    args = [str(WORKER), "--verbose"]
    args.extend(f"{k}={v}" for k, v in applied.items())
    env = os.environ.copy()
    # Read once per worker. Set even for a session entering short buffer
    # later via stdin. Only smooth=1 uses this value (SM clamps to >=6 ms).
    env["SM_SMOOTH_BUFFER"] = "10"
    if settings["nv_overlay"]:
        env["SM_NVOVERLAY"] = "1"
    else:
        env.pop("SM_NVOVERLAY", None)
    if tools:
        env["SM_CAP_COUNT"]="1"
        tools.game_pid = pid if panel_hud and pid != os.getpid() else None
        tools.configure(env)
        if stopping():
            return meter
    events = queue.SimpleQueue()
    worker = subprocess.Popen(args, cwd=ENGINE, env=env, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                              stderr=subprocess.STDOUT, text=True, encoding="utf-8",
                              errors="replace", creationflags=subprocess.CREATE_NO_WINDOW)
    if panel_hud:
        tools.worker_pid = worker.pid
    start = time.monotonic()
    next_check = start
    next_desktop = start
    desktop_state = None
    next_geometry = start
    last_made = start
    last_real = None
    turning = TurnGuard()
    capture = capture_pacing.CapturePacing(hwnd,pid,start)
    pacer = SmartPacing(start,first_pacing=settings["first_pacing"])
    in_front = win.user.GetForegroundWindow() == hwnd
    try:
        threading.Thread(target=read_events, args=(worker.stdout, events), daemon=True).start()
        while True:
            now = time.monotonic()
            if stopping():
                break
            if win.owner(hwnd) != pid:
                raise _Rebind("原窗口已关闭或更换。")
            if now >= next_geometry:
                current = win.window_geometry(hwnd, pid)
                next_geometry = now + .09
                if current is not None:
                    if fullscreen and not matches_fullscreen(target, fullscreen, current):
                        raise _Rebind("原神窗口已偏离全屏区域。")
                    if geometry and current != geometry:
                        raise _Rebind("窗口尺寸或边框已更改。")
                    geometry = current
                    if captured_size and not _matches_frame(captured_size, geometry):
                        raise _Rebind("捕获尺寸与窗口可见范围不符。")
            if tick:
                tick(now - start)
            # NGX can transiently load a different DLL during enumeration.
            # Only inspect the selection once the engine reports its signed runtime.
            if meter.signed_sdk and not meter.mapped and now >= next_check:
                loaded = win.worker_runtime(worker)
                if loaded:
                    if loaded.resolve() != RUNTIME.resolve():
                        raise RuntimeError("未加载 NVIDIA 官方 SDK 中指定的 DLSS-G，已停止。")
                    meter.mapped = True
                    print("已确认外置引擎加载了核验过的 NVIDIA DLSS-G 运行库。")
                next_check = now + 0.25
            before = meter.generated
            before_real = meter.real
            before_guard = meter.guard
            while not events.empty():
                line = events.get()
                if line.startswith("@error closed"):
                    raise _Rebind("窗口捕获已中断。")
                meter.accept(line)
                if line.startswith("@source "):
                    captured_size = tuple(map(int, line.split()[2:4]))
                    if geometry and not _matches_frame(captured_size, geometry):
                        raise _Rebind("捕获范围已改变。")
            if worker.poll() is not None:
                raise RuntimeError(f"外置引擎意外退出，退出码 {worker.returncode}。")
            if meter.source and not meter.ready and (meter.mapped or not meter.generating):
                info = meter.scale_details(geometry) if meter.scaling else {}
                if info is not None:
                    meter.ready = True
                    meter.report("verified" if meter.generating else "scaling",
                                 worker_pid=worker.pid, source_pid=pid, hwnd=hwnd,
                                 overlay_loaded=meter.overlay_loaded, settings=settings.copy(), **info)
                    if meter.generating and meter.generation_size:
                        w,h = meter.generation_size
                        meter.report("generation_size",width=w,height=h)
            if meter.scaling and not meter.ready and now-start > 35:
                raise RuntimeError("缩放输出未就绪，请确认游戏在前台且使用窗口或无边框模式。")
            if meter.ready and now >= next_desktop:
                next_desktop = now + .8
                state = nv_desktop.maintain((hwnd, pid), worker.pid)
                # The budget lives in the caller so a window-mode change cannot
                # reset it. Without that, every rebind re-arms the short retry
                # and the overlay flickers again each time the mode changes.
                retry = desktop_next_delay(state, desktop_budget[0])
                if retry is not None:
                    desktop_budget[0] += 1
                    next_desktop = now + retry
                if state and state != desktop_state:
                    desktop_state = state
                    meter.report("desktop_overlay", state=state)
            if not meter.generating:
                if duration and now - start >= duration:
                    break
                if changes is not None and meter.ready:
                    send_latest(worker, changes, applied, emit, nv_overlay=settings["nv_overlay"])
                time.sleep(.002 if tick else .1)
                continue
            foreground = win.user.GetForegroundWindow() == hwnd
            if tools and foreground and not in_front:
                tools.reset_rates()
                meter.report("rates_reset")
            in_front = foreground
            rows = tools.tick(meter,now) if tools else None
            if meter.generated > before or not foreground:
                last_made = now
            # Adaptive scheduling may deliberately spend long periods at 1x
            # when the source already fills the output budget.
            if meter.mapped and meter.real > before_real:
                last_real = now
                if applied["adaptive"]:
                    last_made = now
            # The guard reports only intervals with protected pairs (~5 s).
            # Allow sustained protection while real frames are still arriving.
            # A stale report or an occasional protected pair cannot mask a stall.
            if (meter.guard and meter.guard is not before_guard and applied["guard"] and not capture.relaxed and
                    last_real is not None and now - last_real <= 5 and
                    meter.guard["protected"] > 1 and 2 * meter.guard["protected"] > meter.guard["pairs"]):
                last_made = now
            if now - last_made > 35:
                raise RuntimeError("前台窗口持续没有生成帧，已退出。请检查游戏帧率、窗口模式及其他补帧工具。")
            if now - start > 35 and not (meter.source and meter.mapped):
                raise RuntimeError("单窗口捕获或 DLSS-G 运行库未就绪，请使用窗口或无边框模式后重试。")
            if duration and now - start >= duration:
                break
            if changes is not None and meter.ready and not changes.empty():
                previous = tuple(applied[k] for k in _TIMING)
                old_policy = tuple(settings[k] for k in _LOCAL_TIMING)
                smart = settings["queue"]==SMART_BUFFER
                send_latest(worker, changes, applied, emit, nv_overlay=settings["nv_overlay"],
                            panel_hud=panel_hud, smart=smart, current=settings)
                # forward() updates settings even when both presets initially
                # translate to the same native queue and smoothing state.
                if tools and (smart != (settings["queue"]==SMART_BUFFER) or
                              old_policy != tuple(settings[k] for k in _LOCAL_TIMING) or
                              previous != tuple(applied[k] for k in _TIMING)):
                    capture.reset(now,worker,meter,applied,"settings")
                    pacer = SmartPacing(now,first_pacing=settings["first_pacing"])
                    rows = None
                    tools.reset_rates()
                    meter.report("rates_reset")
            if meter.ready:
                smart_active = settings["queue"]==SMART_BUFFER and tools is not None
                turning.update(now,applied,foreground,meter,monitor=smart_active)
                if smart_active:
                    if capture_pacing.enabled(settings):
                        capture.update(now,rows,worker,meter,applied,turning,foreground)
                    pacer.capture_hz = capture.hint or capture.reserve_hz
                    # Both input and observed motion can release a waiting
                    # request. Neither changes the user's generation multiplier.
                    pacer.update(now,rows,worker,applied,foreground,
                                 turning.active or capture.motion==2,meter)
            wait = .002 if tick else .004 if capture.relaxed else .009 if turning.sensor.hwnd else .1
            time.sleep(pacer.wait(time.monotonic(),wait) if pacer.until else wait)
    finally:
        turning.close()
        capture.close()
        stop_worker(worker)
        print(meter.summary())
    return meter


def wait_for_game(timeout):
    print("请用官方启动器或 FufuLauncher 运行原神，使用窗口或无边框模式并切回游戏。")
    print("可保留原生帧率上限。请勿同时开启驱动平滑动作或其他补帧。")
    print("等待指定路径的原神主窗口，按 Ctrl + Alt + F10 随时退出。")
    end = time.monotonic() + timeout
    last = None
    while time.monotonic() < end:
        if win.stop_requested():
            return None
        target = win.foreground_game(GAME)
        if target and target == last:
            return target
        last = target
        time.sleep(0.5)
    raise RuntimeError("等待超时，未捕获任何窗口。请将原神切到前台后重试。")


def main():
    parser = argparse.ArgumentParser(description="原神外置 DLSS-G，默认请求 6×，不按刷新率限帧")
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--multiplier", type=int, choices=range(2, 7), default=DEFAULTS["multiplier"])
    mode.add_argument("--adaptive", nargs="?", const=str(DEFAULTS["target_fps"]), metavar="FPS",
                      help="引擎自适应，目标 30–1000 FPS，省略值用 240，auto 跟随刷新率")
    parser.add_argument("--screen-limit", action="store_true", help="按显示器刷新率限制外置帧生成")
    parser.add_argument("--guard", action="store_true", help="画面变化过大时允许跳过个别帧对的补帧，不改变所选倍数")
    pacing = parser.add_mutually_exclusive_group()
    pacing.add_argument("--short-buffer", action="store_true", help="使用短缓冲稳定帧间隔，会增加少量等待")
    pacing.add_argument("--smart-buffer", action="store_true", help="根据逐帧节奏按需启用短缓冲")
    parser.add_argument("--mesh-motion", action="store_true", help="尝试使用网格估算局部运动")
    parser.add_argument("--no-counter", action="store_true")
    parser.add_argument("--nv-overlay", action="store_true", help="允许 NVIDIA 叠加层加载到外置引擎")
    parser.add_argument("--counter-pos", type=int, choices=range(4), default=0,
                        help="帧率位置 0 左上，1 右上，2 左下，3 右下")
    parser.add_argument("--check", action="store_true", help="只检查环境")
    parser.add_argument("--wait", type=int, default=600, help="等待游戏的秒数")
    parser.add_argument("--seconds", type=int, default=0, help="到时停止外置引擎，0 表示不限时")
    args = parser.parse_args()
    if args.seconds < 0 or args.wait < 1:
        parser.error("时长参数无效")
    settings = validate({"multiplier": args.multiplier, "counter": int(not args.no_counter),
                         "queue": SMART_BUFFER if args.smart_buffer else SHORT_BUFFER if args.short_buffer else 0,
                         "msm_tri": int(args.mesh_motion),
                         "screen_limit": int(args.screen_limit), "guard": int(args.guard),
                         "nv_overlay": int(args.nv_overlay), "counter_pos": args.counter_pos})
    if args.adaptive is not None:
        if args.screen_limit:
            parser.error("自适应模式请使用 --adaptive auto 跟随刷新率，或直接指定目标。")
        if args.adaptive == "auto":
            settings.update(adaptive=1, match_refresh=1)
        elif args.adaptive.isascii() and args.adaptive.isdecimal() and len(args.adaptive) <= 4 and 30 <= int(args.adaptive) <= 1000:
            settings.update(adaptive=1, target_fps=int(args.adaptive))
        else:
            parser.error("自适应目标须为 auto 或 30–1000 之间的整数。")
    preflight()
    if args.check:
        return
    if not win.user.RegisterHotKey(None, 1, 0x4003, 0x79):  # Ctrl + Alt + F10, no repeat
        raise RuntimeError("退出热键已被占用，请检查是否已启动本工具。")
    try:
        target = wait_for_game(args.wait)
        if not target and args.seconds:
            raise RuntimeError("已取消限时测试。")
        if target:
            if settings["adaptive"]:
                goal = "跟随刷新率" if settings["match_refresh"] else f"{settings['target_fps']} FPS"
                print(f"已识别国服原神，外置自适应目标 {goal}，最高 6×。")
            else:
                print(f"已识别国服原神，目标 {args.multiplier}×。请勿叠加平滑动作或其他补帧。")
            meter = run(target, args.multiplier, not args.no_counter, args.seconds,
                        settings=settings)
            if args.seconds and not meter.samples:
                raise RuntimeError("限时测试未确认有效生成帧。")
    finally:
        win.user.UnregisterHotKey(None, 1)


if __name__ == "__main__":
    try:
        main()
    except KeyboardInterrupt:
        sys.exit("已取消。")
    except (RuntimeError, OSError, ValueError, subprocess.SubprocessError) as exc:
        sys.exit(f"未能运行帧生成。{exc}")
