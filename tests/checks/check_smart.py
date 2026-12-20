"""比较真实 SM 低延迟、智能稳帧、短缓冲。仅捕获本进程的 Qt 测试窗口。"""
import argparse
import math
import os
import queue
import time

from tests.checks.check_replay import _measure, _qpc
from tests.checks.check_resize import QApplication, DEFAULTS, LiveTools, Pattern, Session, win
from framekite.game.genshin_mfg import ensure_engine_available
from framekite.game.profiles import SHORT_BUFFER, SMART_BUFFER


def _drive(window, steady):
    # Target absolute deadlines, so timer rounding does not accumulate into a
    # different base FPS. Delay one tick every 20 and recover on the next.
    ticks = []
    start = _qpc()
    window.clock.stop()
    window.clock.setSingleShot(True)

    def schedule(now):
        nonlocal start
        index = len(ticks) + 1
        offset = .008 if not steady and index % 20 == 19 else 0.
        due = start + index / 60 + offset
        if due <= now:  # Don't burst through missed ticks after an OS stall.
            start = now - (index - 1) / 60
            due = now + 1 / 60 + offset
        window.clock.start(max(1, round((due - now) * 1000)))

    def advance():
        ticks.append(_qpc())
        schedule(ticks[-1])

    window.clock.timeout.connect(advance)  # Pattern already connects update().
    schedule(start)
    return ticks


def _result(frames, latency, ticks, start, stop):
    result = _measure(frames, latency, start, stop)
    rows = [r for r in frames if start <= r[0] < stop]
    if not any(r[1] for r in rows):
        raise RuntimeError("本段没有生成帧，无法比较")
    gaps = sorted((b[0] - a[0]) * 1000 for a, b in zip(rows, rows[1:]))
    result.update(p99_ms=round(gaps[math.ceil(.99 * len(gaps)) - 1], 3),
                  max_ms=round(gaps[-1], 3),
                  first_over_7ms=sum(not a[1] and b[1] and b[0]-a[0] > .007
                                     for a, b in zip(rows, rows[1:])))
    # Report the actual Qt and captured source cadence separately. DWM may
    # quantize or coalesce updates even when the QTimer kept perfect time.
    for key, stamps in (("qt", [t for t in ticks if start <= t < stop]),
                        ("source", [t for _, made, t in rows if not made and t > 0])):
        result[key + "_ticks"] = len(stamps)
        result[key + "_over_21ms"] = sum(b-a > .021 for a, b in zip(stamps, stamps[1:]))
    return result


def _run(app, window, ticks, multiplier, reverse):
    hwnd, pid = int(window.winId()), os.getpid()

    def check_focus():
        front = win.user.GetForegroundWindow()
        if front != hwnd:
            raise RuntimeError(f"测试窗口未在前台，目标 HWND {hwnd}，前台 HWND {front}。"
                               "请从当前交互桌面启动，测试时保持窗口在前台。")

    until = time.monotonic() + 30
    while win.user.GetForegroundWindow() != hwnd and time.monotonic() < until:
        app.processEvents()
        time.sleep(.005)
    check_focus()
    initial = win.window_geometry(hwnd, pid)
    if not initial:
        raise RuntimeError("测试窗口的尺寸或所有者无效")
    print(f"测试窗口 {initial}，固定 {multiplier}×，每档预热 4 秒、测量 12 秒", flush=True)
    settings = dict(DEFAULTS, queue=0, multiplier=multiplier, fixed_beat=1, guard=0,
                    adaptive=0, screen_limit=0, counter=0, nv_overlay=0)
    job = Session(settings, (hwnd, pid))
    job.tools = LiveTools()
    worker = None
    generated = False
    sent = 0
    frames, latency = [], []
    switches = []
    deadline = time.monotonic() + 85

    def pump(seconds, ready=None):
        nonlocal worker, generated, sent
        end = time.monotonic() + seconds
        while time.monotonic() < end:
            app.processEvents()
            if time.monotonic() >= deadline:
                raise TimeoutError("稳帧对照超过总时限")
            if not window.isVisible() or window.isMinimized() or int(window.winId()) != hwnd:
                raise RuntimeError("测试窗口已关闭、最小化或被替换")
            # Startup may briefly transfer focus. Require an uninterrupted
            # foreground window throughout warmup and measurement.
            if ready is None:
                check_focus()
            if ready and ready() and win.user.GetForegroundWindow() == hwnd:
                return
            try:
                item = job.events.get(timeout=.002)
            except queue.Empty:
                continue
            kind = item["type"]
            if kind == "done":
                raise RuntimeError(item["error"] or "测试提前结束")
            if kind == "resizing":
                raise RuntimeError("测试期间发生捕获重连")
            if kind == "verified":
                if ((item["hwnd"], item["source_pid"]) != (hwnd, pid)
                        or item["worker_pid"] <= 0 or worker not in (None, item["worker_pid"])):
                    raise RuntimeError("外置引擎或捕获目标改变")
                worker = item["worker_pid"]
            elif kind == "stats" and worker and item["real"] and item["generated"]:
                if item["multiplier"] != multiplier:
                    raise RuntimeError("外置引擎倍数不符")
                generated = True
            elif kind == "sent":
                sent = item["settings"]["queue"]
            elif kind == "stabilizer":
                switches.append((_qpc(),item["active"]))
                print(f"stabilizer active={item['active']} reason={item['reason']}", flush=True)
            elif kind == "rates":
                frames.extend(item.get("frames", ()))
            elif kind == "latency":
                latency.append((_qpc(), item["avg_ms"], item["frames"]))
            elif kind == "unavailable" and item["feature"] == "trace":
                raise RuntimeError("逐帧跟踪不可用")
            elif kind == "warning":
                print(item, flush=True)
        if ready:
            raise TimeoutError(f"未确认引擎或队列切换，worker={worker}，generated={generated}，queue={sent}")

    job.thread.start()
    try:
        pump(30, lambda: generated and frames)
        modes = [("低延迟", 0), ("智能稳帧", SMART_BUFFER), ("短缓冲", SHORT_BUFFER)]
        if reverse:
            modes.reverse()
        for label, mode in modes:
            print(f"开始 {label} queue={mode}", flush=True)
            if sent != mode:
                job.changes.put(dict(settings, queue=mode))
                pump(3, lambda: sent == mode)
            pump(4)
            start = _qpc()
            pump(12.8)  # Drain buffered Present batches beyond the QPC cutoff.
            if win.window_geometry(hwnd, pid) != initial:
                raise RuntimeError("测试窗口尺寸或所有者改变")
            result = _result(frames, latency, ticks, start, start + 12)
            if mode == SMART_BUFFER:
                # Time between controller commands, not a GPU acknowledgement.
                edges = switches+[(start+12,False)]
                result["requested_smooth_s"] = round(sum(
                    max(0., min(b,start+12)-max(a,start))
                    for (a,on),(b,_) in zip(edges,edges[1:]) if on), 2)
            print(label, result, flush=True)
    finally:
        window.clock.stop()
        job.cancel.set()
        job.thread.join(timeout=12)
        if job.thread.is_alive():
            raise RuntimeError("外置引擎未在清理期限内退出")
    while not job.events.empty():
        item = job.events.get_nowait()
        if item["type"] == "done" and item["error"]:
            raise RuntimeError(item["error"])


def check(multiplier=6, steady=False, reverse=False):
    ensure_engine_available()
    app = QApplication([])
    window = Pattern()
    try:
        mode = "平稳 60 Hz" if steady else "60 Hz，每 20 帧一次 +8/-8 ms"
        print(mode, flush=True)
        window.setWindowTitle(f"DLSS-G · 稳帧对照 · {mode}")
        ticks = _drive(window, steady)
        window.show()
        window.raise_()
        window.activateWindow()
        app.processEvents()
        _run(app, window, ticks, multiplier, reverse)
    finally:
        window.clock.stop()
        window.close()


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--multiplier", type=int, choices=(4, 6), default=6)
    parser.add_argument("--steady", action="store_true", help="不主动加入帧间隔抖动")
    parser.add_argument("--reverse", action="store_true", help="按相反顺序测试，检查预热和负载变化")
    check(**vars(parser.parse_args()))
