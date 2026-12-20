"""Interpret video counters in memory. A lifetime frame count is not a live rate."""
from collections import deque
from dataclasses import dataclass
import math


def number(value):
    return (value if type(value) in (int, float) and 0 < value < 10000
            and math.isfinite(value) else 0)


def model_name(data):
    return {"rife-v4.6":"RIFE 4.6", "rife-v4.25":"RIFE 4.25"}.get(data.get("model"), "RIFE")


def _counter(data, key):
    value = data.get(key)
    return value if type(value) in (int, float) and 0 <= value < 2**63 else None


def _interpolated(data):
    # Older workers only know how many frames were generated. Zero submitted
    # frames on a newer worker must never fall back to the inference count.
    return _counter(data, "inserted" if "inserted" in data else "generated") or 0


def _rates(data):
    baseline = number(data.get("_estimatedFps")) or number(data.get("_inputFps", data.get("source")))
    return baseline, number(data.get("_shownFps", data.get("fps")))


def _values(data, source, fps):
    if data.get("_estimatedFps"):
        return f"输入约 {source:.1f} · 采纳 {data['_inputFps']:.1f} · 提交 {fps:.1f} FPS"
    return f"{source:.1f} → {fps:.1f} FPS"


def video_rates(data):
    """Last usable reading, also used by the offline browser test."""
    if not data.get("shown"):
        return ""
    if data.get("enhanceOnly") and data.get("enhancing"):
        ms = number(data.get("enhanceMs"))
        return "RTX 已生效" + (f"  ·  每帧处理约 {ms:.1f} 毫秒" if ms else "")
    source, fps = _rates(data)
    if not (_interpolated(data) and data.get("_added", 1) and source and fps):
        return ""
    extra = ("  ·  RTX 已生效" if data.get("enhancing") else
             "  ·  外置 RTX 未生效" if data.get("vsrUnavailable") else "")
    return f"{model_name(data)}  ·  {_values(data, source, fps)}"+extra


@dataclass(frozen=True)
class Reading:
    title: str
    detail: str
    compact: str
    warn: bool = False
    measured: bool = False


class VideoProgress:
    """The worker reports about every 360 ms. Tolerate short gaps and clock jitter."""
    def __init__(self):
        self.data = {}
        self.received = self.presented = self.generated = None
        self.capture = None
        self.slow_since = None
        self._samples = deque(maxlen=24)

    def _sample(self, data):
        # The UI may drain several reports in one tick. Only compare counters
        # over the same interval of the worker's monotonic clock.
        ms, accepted, shown = (_counter(data, k) for k in ("elapsedMs", "accepted", "shown"))
        if None in (ms, accepted, shown):
            self._samples.clear()
            return data
        inserted = _interpolated(data)
        locked = number(data.get("source")) if data.get("locked") is True else 0
        self._samples.append((ms, accepted, shown, inserted, locked))
        while ms - self._samples[0][0] > 2000:
            self._samples.popleft()
        start, inputs, outputs, generated, _ = self._samples[0]
        span = ms - start
        if len(self._samples) < 3 or span < 1500:
            return data
        if inserted == generated:
            self.generated = None
        if shown == outputs:
            self.presented = None
        if self.generated is None or self.presented is None:
            self._samples.clear()
        # Accepted frames can fall behind the locked cadence. Show both when
        # every report agrees, without treating browser repaints as video frames.
        adopted = (accepted-inputs)*1000/span
        cadence = [sample[4] for sample in self._samples]
        estimate = 0
        if len(cadence) >= 3 and min(cadence) > 0 and max(cadence) <= min(cadence)*1.03:
            mean = sum(cadence)/len(cadence)
            if 0 < adopted <= mean*.90 and (mean-adopted)*span >= 2000:
                estimate = mean
        # Preserve the original gauges for diagnostics and carry the effective
        # rates into the panel's last reading without changing the worker event.
        return dict(data, _periodMs=span, _added=inserted-generated, _estimatedFps=estimate,
                    _inputFps=adopted, _shownFps=(shown-outputs)*1000/span)

    def update(self, data, now):
        prior = self.data
        switched_counter = ("inserted" in data) != ("inserted" in prior)
        reset = any(_counter(data, k) is not None and _counter(prior, k) is not None
                    and data[k] < prior[k] for k in ("elapsedMs", "accepted", "shown"))
        if reset or (not switched_counter and _interpolated(data) < _interpolated(prior)):
            self.capture = None
            prior = {}
        ms, last = _counter(data, "elapsedMs"), _counter(prior, "elapsedMs")
        if (not prior or switched_counter or
                (self.received is not None and now - self.received > 2) or
                (ms is not None and last is not None and ms - last > 2000)):
            self._samples.clear()
            self.presented = self.generated = self.slow_since = None
        if self.capture is None or data.get("arrived") != prior.get("arrived"):
            self.capture = now
        if (_counter(data, "shown") or 0) > (_counter(prior, "shown") or 0):
            self.presented = now
        if _interpolated(data) > (0 if switched_counter else _interpolated(prior)):
            self.generated = now
        self.received = now
        paused = data.get("state") in ("Waiting", "Bypass", "Starting")
        if paused or data.get("enhanceOnly"):
            self._samples.clear()
            self.generated = None
        else:
            data = self._sample(data)
        self.data = data
        source, fps = _rates(data)
        if (source and fps and fps / source < 1.10 and not paused
                and self.generated is not None and self.presented is not None):
            if self.slow_since is None:
                self.slow_since = now
        else:
            self.slow_since = None

    def confirming(self, cfg, now):
        """Require fresh counters on first use and after the overlay is hidden."""
        if self.presented is None or now - self.presented > 1.5:
            return False
        if cfg.vsr and not (self.data.get("enhancing") or
                            (cfg.rife and self.data.get("vsrUnavailable"))):
            return False
        if not cfg.generate:
            return bool(self.data.get("enhanceOnly"))
        return self.generated is not None and now - self.generated <= 1.5

    def pending(self, cfg, now):
        # Passthrough is the native presenter's name for successful RTX-only output.
        state = self.data.get("state")
        if self.received is not None and now - self.received > 2:
            return Reading("未收到新数据", "引擎暂未回报，无法确认当前效果。", "输出待确认", True)
        if state == "Starting":
            return Reading("正在准备模型", "正在适配视频帧率，请保持播放。", "正在准备模型")
        if cfg.generate and state == "Bypass":
            return Reading("补帧已暂缓", "输入接近显示器刷新率，当前直通原画。", "当前未补帧", True)
        if ("arrived" in self.data and self.capture is not None and now - self.capture > 2
                and (self.presented is None or now - self.presented > 1.5)):
            return Reading("暂未收到新画面", "请继续播放。若一直没有恢复，可改用独立小窗重试。", "等待浏览器画面", True)
        if state == "Waiting" or self.presented is None or now - self.presented > 1.5:
            return Reading("等待画面变化", "请播放有运动的视频，画面恢复后会自动继续。", "暂无新输出", True)
        return None

    def reading(self, cfg, now):
        data = self.data
        if self.received is None:
            return Reading("等待视频输出", "请保持播放，首次加载需要几秒。", "等待输出")
        if pending := self.pending(cfg, now):
            return pending
        extra = ""
        if cfg.vsr:
            extra = ("  ·  RTX 已生效" if data.get("enhancing") else
                     "  ·  外置 RTX 未生效" if data.get("vsrUnavailable") else "  ·  RTX 待确认")
        vsr_failed = cfg.vsr and not data.get("enhancing")
        if not cfg.generate:
            if vsr_failed:
                return Reading("RTX 未生效", "请检查 NVIDIA App 视频设置。", "外置 RTX 未生效", True)
            return Reading("RTX 已生效", video_rates(data), "RTX 已生效  ·  原帧率", measured=True)
        if self.generated is None or now - self.generated > 1.5:
            return Reading("暂无新补帧", "请继续播放有运动的画面。"+extra, "暂无补帧"+extra, True)
        source, fps = _rates(data)
        if not (source and fps):
            return Reading("正在测量帧率", model_name(data)+extra, "正在测量"+extra)
        span = data.get("_periodMs")
        limited = self.slow_since is not None and (span is not None or now - self.slow_since >= 1.5)
        estimated = bool(data.get("_estimatedFps"))
        label = "采纳偏低" if estimated else "补帧"
        if limited:
            label = "提升有限"
            if fps < source:
                label = "低于预估" if estimated else "提交低于输入"
        title = label if limited or estimated else "补帧中"
        values = _values(data, source, fps)
        if estimated:
            detail = f"{model_name(data)} · 近 {span/1000:.1f} 秒"+extra+"\n"+values
        else:
            detail = f"{model_name(data)}  ·  {values}"+extra
            if span and "inserted" in data:
                detail += f"\n近 {span/1000:.1f} 秒 · 其中插值帧 {data['_added']*1000/span:.1f} FPS"
            elif span:
                detail += f"\n近 {span/1000:.1f} 秒 · 窗口输入 → 输出提交"
        if limited:
            detail += "\n可尝试全屏播放或减少滚动弹幕。"
        return Reading(title, detail, label+"  ·  "+values+extra,
                       bool(limited or estimated or vsr_failed), measured=True)
