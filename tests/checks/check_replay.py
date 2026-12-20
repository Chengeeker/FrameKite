"""Check a local replay on a silent Qt source, or compare recording off/on/off."""
import argparse
from concurrent.futures import ThreadPoolExecutor
from itertools import cycle
import os
import queue
import time

from framekite import LOCAL
from tests.checks.check_resize import QApplication, DEFAULTS, LiveTools, Pattern, Session, win
from framekite.game.genshin_mfg import ensure_engine_available
from framekite.diagnostics.live_metrics import FrameRates
from framekite.diagnostics.replay import ReplayCapture
from tests.checks.replay_pattern import ReplayPattern, analyse


def _qpc():
    """Use the presenter's absolute QPC seconds for each measurement boundary."""
    ticks, frequency = win.c.c_longlong(), win.c.c_longlong()
    if not (win.kernel.QueryPerformanceFrequency(win.c.byref(frequency))
            and win.kernel.QueryPerformanceCounter(win.c.byref(ticks))):
        raise win.c.WinError()
    return ticks.value / frequency.value


def _measure(frames, latency, start, stop):
    # Filter raw frame timestamps, not receipt times or the panel's rolling low.
    rates = FrameRates()
    rates.add(row for row in frames if start <= row[0] < stop)
    result = {}
    for label, stream in (("output", rates.output), ("base", rates.real)):
        if len(stream) < 101 or stream[-1] - stream[0] < 10:
            raise RuntimeError(f"{label} 阶段逐帧记录不足，收到 {len(stream)} 帧")
        result[label + "_frames"] = len(stream)
        result[label + "_fps"] = round((len(stream)-1)/(stream[-1]-stream[0]), 2)
        result[label + "_1pct_low"] = rates.measure(stream, stream[-1])[1]
    # The engine emits aggregated ~2 s latency reports, without per-frame
    # timestamps. Only use groups received in this phase after warm-up.
    groups = [(avg, n) for stamp, avg, n in latency if start <= stamp < stop]
    count = sum(n for _, n in groups)
    result["latency_frames"] = count
    result["desktop_to_screen_ms"] = round(sum(avg*n for avg,n in groups)/count, 2) if count else None
    return result


def _compare(phases, frames, latency):
    results = {}
    for name, start, stop in phases:
        results[name] = _measure(frames, latency, start, stop)
        print(name, results[name], flush=True)
    changes = {}
    for key in ("output_fps", "base_fps", "output_1pct_low", "base_1pct_low", "desktop_to_screen_ms"):
        a, b, c = (results[name][key] for name in ("off_before", "recording", "off_after"))
        if None not in (a, b, c):
            baseline = (a+c)/2
            if key.endswith("_ms"):
                changes[key] = round(b-baseline, 2)
            elif baseline:
                changes[key + "_percent"] = round(100*(b/baseline-1), 2)
    print("录制相对两段关闭均值的变化，帧率按百分比，桌面到屏幕延迟按毫秒", changes)


def check(benchmark=False, sample=False, multiplier=3, borderless=False, quality=False):
    # Do this before showing a window. The worker checks again before launch.
    ensure_engine_available()
    app = QApplication([])
    window = Pattern() if benchmark else ReplayPattern()
    if benchmark:
        if borderless:
            from tests.checks.check_resize import Qt
            window.setWindowFlag(Qt.FramelessWindowHint)
            window.setGeometry(window.rects[1])
        # Keep the existing moving pattern, with 50 ms per three source ticks.
        intervals = cycle((17, 17, 16))
        window.clock.timeout.connect(lambda: window.clock.setInterval(next(intervals)))
    window.show()
    window.raise_()
    window.activateWindow()
    app.processEvents()
    hwnd, pid = int(window.winId()), os.getpid()
    if win.user.GetForegroundWindow() != hwnd:
        print("等待测试窗口前台",flush=True)
        until = time.monotonic()+35
        while time.monotonic() < until and win.user.GetForegroundWindow() != hwnd:
            app.processEvents()
            time.sleep(.01)
        if win.user.GetForegroundWindow() != hwnd:
            raise RuntimeError("测试窗口未在前台，外置引擎输出不可见")
    initial = win.window_geometry(hwnd, pid)
    settings = dict(DEFAULTS, multiplier=multiplier, counter=0, guard=0, adaptive=0, screen_limit=0)
    job = Session(settings, (hwnd, pid))
    job.tools = LiveTools()
    worker_pid = None
    generated = False
    frames, latency, phases = [], [], []
    deadline = time.monotonic() + (90 if benchmark else 55)

    def pump(until, ready=None):
        nonlocal worker_pid, generated
        while time.monotonic() < until:
            app.processEvents()
            if time.monotonic() >= deadline:
                raise TimeoutError("回放验证超过总时限")
            if not window.isVisible() or window.isMinimized() or int(window.winId()) != hwnd:
                raise RuntimeError("自建测试窗口已被关闭、最小化或替换")
            if ready and ready():
                return True
            try:
                item = job.events.get(timeout=.002)
            except queue.Empty:
                continue
            kind = item["type"]
            if kind == "done":
                raise RuntimeError(item["error"] or "测试提前结束")
            if kind == "resizing":
                raise RuntimeError("测试中捕获发生重连")
            if kind == "verified":
                if ((item["hwnd"], item["source_pid"]) != (hwnd, pid)
                        or item["worker_pid"] <= 0 or worker_pid not in (None, item["worker_pid"])):
                    raise RuntimeError("外置引擎或测试窗口已改变")
                worker_pid = item["worker_pid"]
            if kind == "stats" and worker_pid and item["real"] and item["generated"]:
                if item["multiplier"] != multiplier:
                    raise RuntimeError("测试倍数异常")
                generated = True
            if kind == "rates":
                frames.extend(item.get("frames", ()))
            if kind == "latency":
                latency.append((_qpc(), item["avg_ms"], item["frames"]))
        return False

    job.thread.start()
    try:
        if not pump(time.monotonic()+20, lambda: generated):
            raise TimeoutError("未确认测试窗口的 DLSS-G 运行库和生成帧")
        names = ("off_before", "recording", "off_after") if benchmark else ("recording",)
        with ThreadPoolExecutor(max_workers=1) as pool:
            for name in names:
                if not initial or win.window_geometry(hwnd, pid) != initial:
                    raise RuntimeError("测试窗口所有者或几何尺寸变化")
                print("开始", name, initial, flush=True)
                rec = ReplayCapture(hwnd, pid, worker_pid,quality=quality) if name == "recording" else None
                try:
                    pump(time.monotonic()+2)
                    begin, start = time.monotonic(), _qpc()
                    if rec:
                        pump(begin+5)
                        if not rec.ready() and (benchmark or not pump(begin+10, rec.ready)):
                            raise RuntimeError(f"未缓存完整前段录像，{rec.status()}")
                        mark = time.monotonic()
                        print("标记", rec.status(), flush=True)
                        pump(mark+5.35)
                        clip = rec.snapshot(mark)
                        if clip is None:
                            raise RuntimeError(f"未取得标记录像，{rec.status()}")
                        # Encoding must not block the Qt source during this run.
                        saved = pool.submit(clip.encode)
                    if benchmark:
                        pump(begin+11)
                        phases.append((name, start, start+11))
                finally:
                    if rec:
                        rec.close()
                        rec.join()
                        if rec.reader.is_alive():
                            raise RuntimeError("录制线程未按时释放")
                if rec:
                    if not pump(time.monotonic()+25, saved.done):
                        raise TimeoutError("录像封装超时")
                    video, meta = saved.result()
                    summary = {k:v for k,v in meta.items() if k != "pts_ms"}
                    print("录像", summary, "bytes", len(video), flush=True)
            if benchmark:
                # Include the last buffered trace batch, filtered by QPC above.
                pump(time.monotonic()+.8)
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
    if meta.get("source") != "SuperMotionOutput":
        raise RuntimeError("录像来源未经确认")
    if sample:
        path = LOCAL / "synthetic-replay.mp4"
        if path.is_symlink():
            raise RuntimeError("留样路径不可为链接")
        path.write_bytes(video)
        print("留样", path)
    before, after = meta["mark_sec"], meta["duration"] - meta["mark_sec"]
    # Allow the video endpoints to be rounded to the nearest captured frame.
    if not video or meta["fps"] <= 0 or min(before, after) < 5 - 1/meta["fps"] - .005:
        raise RuntimeError(f"标记前后未包含完整录像，前 {before:.3f} 秒，后 {after:.3f} 秒")
    if benchmark:
        _compare(phases, frames, latency)
    else:
        result = analyse(video, meta["width"], meta["height"], window)
        print("录像位置分析", result, flush=True)
        if "pts_ms" in meta and result["frames"] != len(meta["pts_ms"]):
            raise RuntimeError("录像解码帧数与时间戳数量不符")
        if not result["verified"]:
            raise RuntimeError("录像中没有辨识到足够多的中间位置")
    print("通过，已停止测试窗口、录像与外置引擎。")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--benchmark", action="store_true", help="60 Hz 录制关、开、关分段对照")
    parser.add_argument("--sample", action="store_true", help="留样到 .local/synthetic-replay.mp4")
    parser.add_argument("--quality", action="store_true", help="验证 720p 高清回放，默认使用 540p 低负载模式")
    parser.add_argument("--multiplier", type=int, choices=(3,6), default=3)
    parser.add_argument("--borderless", action="store_true", help="使用 2160×1440 无边框测试窗口")
    args = parser.parse_args()
    if not args.benchmark and (args.multiplier != 3 or args.borderless):
        parser.error("倍数和无边框选项仅用于性能对照")
    check(**vars(args))
