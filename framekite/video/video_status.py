"""Interpret video counters in memory. A lifetime frame count is not a live rate."""
from dataclasses import dataclass
import math


def number(value):
    return (value if type(value) in (int, float) and 0 < value < 10000
            and math.isfinite(value) else 0)


def model_name(data):
    return {"rife-v4.6":"RIFE 4.6", "rife-v4.25":"RIFE 4.25"}.get(data.get("model"), "RIFE")


def video_rates(data):
    """Last usable reading, also used by the offline browser test."""
    if not data.get("shown"):
        return ""
    if data.get("enhanceOnly") and data.get("enhancing"):
        ms = number(data.get("enhanceMs"))
        return "RTX 已生效" + (f"  ·  每帧处理约 {ms:.1f} 毫秒" if ms else "")
    source, fps = number(data.get("source")), number(data.get("fps"))
    if not (data.get("generated") and source and fps):
        return ""
    extra = ("  ·  RTX 已生效" if data.get("enhancing") else
             "  ·  外置 RTX 未生效" if data.get("vsrUnavailable") else "")
    return f"{model_name(data)}  ·  {source:.1f} → {fps:.1f} FPS"+extra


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

    def update(self, data, now):
        if any(data.get(k, 0) < self.data.get(k, 0) for k in ("shown", "generated")):
            self.presented = self.generated = self.slow_since = None
            self.data = {}
            self.capture = None
        if self.capture is None or data.get("arrived") != self.data.get("arrived"):
            self.capture = now
        if data.get("shown", 0) > self.data.get("shown", 0):
            self.presented = now
        if data.get("generated", 0) > self.data.get("generated", 0):
            self.generated = now
        self.received = now
        self.data = data
        source, fps = number(data.get("source")), number(data.get("fps"))
        if (source and fps and fps < source * 1.10 and
                data.get("state") not in ("Waiting", "Bypass", "Starting")):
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
        source, fps = number(data.get("source")), number(data.get("fps"))
        if not (source and fps):
            return Reading("正在测量帧率", model_name(data)+extra, "正在测量"+extra)
        limited = self.slow_since is not None and now - self.slow_since >= 1.5
        title = "帧率提升有限" if limited else "补帧中"
        values = f"{source:.1f} → {fps:.1f} FPS"
        detail = f"{model_name(data)}  ·  {values}"+extra
        if limited:
            detail += "\n可尝试全屏播放，减少滚动弹幕或关闭外置 RTX。"
        return Reading(title, detail, ("提升有限  ·  " if limited else "补帧  ")+values+extra,
                       bool(limited or vsr_failed), measured=True)
