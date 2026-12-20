"""Small, separate browser preferences. Nothing here is sent to the game engine."""
from dataclasses import dataclass, replace, asdict
import math
from pathlib import Path

from framekite.video.browser_target import INSTALLS
from framekite.game.profiles import _read, _decode, _write
from framekite.video.video_sites import checked_rules


@dataclass(frozen=True)
class Choice:
    label: str
    use: str
    note: str


GENERATION = {
    "ls": Choice("LSFG 4", "直播、体育和小窗放大", "启动快，支持目标帧率和 2～6 倍。网页动画会影响节奏。使用本机小黄鸭，若它在托盘运行请先退出。"),
    "rife": Choice("RIFE 4.6", "日常、动画和低帧率片源", "辨认重复画面和切镜。适合网页弹幕，开销低于 4.25。需要等待下一帧，声音可能稍早。"),
    "quality": Choice("RIFE 4.25 优先", "电影和慢速横移", "显卡开销较大。无法均匀分配中间帧时会用 4.6，例如在 180 Hz 下看 24 帧电影。"),
}
SCALING = {
    "ls1": Choice("LS1", "真人、综艺和一般视频", "把小窗放大至屏幕，轮廓清晰。低码率视频的噪点也可能更明显。"),
    "anime": Choice("Anime4K M", "动画、漫画和线稿", "强化线条和色块边界。真人皮肤、头发等细节可能变平。"),
    "nis": Choice("NIS", "低开销放大", "处理轻，边缘更锐。白色字幕周围有亮边时可降低锐化。"),
    "cunny": Choice("CuNNy", "小字、字幕与图标", "Magpie 的神经网络放大。小字较平滑，细线可能变软。仅单独超分。"),
    "fsrcnnx": Choice("FSRCNNX", "细线、远景与纹理", "Magpie 的神经网络放大。轮廓更分明，噪点也会被放大。仅单独超分。"),
    "vsr": Choice("RTX 视频增强", "压缩噪点和块状模糊", "需在 NVIDIA App 开启视频超分。与 RIFE 联用可能增加口型延迟。浏览器可能已调用驱动，外置增强无效时会提示并保留已开启的补帧。"),
}
LS_FILTERS = {"ls1": 1, "anime": 6, "nis": 3}
MAGPIE = {"cunny": "CuNNy", "fsrcnnx": "FSRCNNX"}
TARGETS = (60, 90, 120, 144, 165, 180, 240)


@dataclass(frozen=True)
class Video:
    browser: str = "any"
    generator: str = "ls"
    scaler: str = "ls1"
    generate: bool = True
    scale: bool = False
    multiple: int = 2
    adaptive: bool = False
    target: int = 120
    sharpness: int = 1
    protection: str = "none"

    @property
    def rife(self):
        return self.generate and self.generator in ("rife","quality")

    @property
    def vsr(self):
        return self.scale and self.scaler=="vsr"

    @property
    def video_core(self):
        return self.rife or self.vsr

    @property
    def magpie(self):
        return self.scale and self.scaler in MAGPIE

    @property
    def enlarge(self):
        return self.scale and self.scaler != "vsr"

    @property
    def active(self):
        return self.generate or self.scale

    @property
    def bands(self):
        if not self.generate or self.enlarge:
            return "none"
        # Native engines only understand none/bottom/both. This is also the
        # safe daily preview until a concrete browser is selected.
        return "bottom" if self.protection=="auto" else self.protection

    @property
    def follow_site(self):
        return self.protection=="auto" and self.bands!="none"

    @property
    def rate_text(self):
        if not self.generate:
            return "原帧率"
        if self.adaptive:
            return f"目标 {self.target} FPS"
        return f"{self.multiple}×"

    def rate_hint(self,refresh):
        if not self.generate:
            return ""
        if self.rife:
            if refresh<=0:
                return "按显示器刷新率对齐，实际帧率取决于片源。首次加载需要几秒。"
            # Match Interpolate-it PacingPolicy.RefreshesPerFrame, including the
            # 0.02 tie margin. These are targets for perfect input, never counters.
            def aligned(source):
                ticks=max(1,math.floor(refresh/(source*self.multiple)+.48))
                return f"{source}→{refresh/ticks:.0f}"
            rates="、".join(aligned(source) for source in (24,30,60))
            return f"按 {refresh:.0f} Hz 对齐，目标 {rates} FPS。实际输出可能更低。"
        if self.adaptive:
            return "按输入帧率调节生成数量。网页动画会影响实际补帧节奏。"
        return f"30 FPS 视频按 {self.multiple} 倍估算约 {30*self.multiple} FPS。网页弹幕可能让补帧变少。"

    def validate(self):
        for key, value in asdict(self).items():
            if type(value) is not type(getattr(Video(),key)):
                raise ValueError("视频设置类型不符。")
        if (self.browser not in ("any", *INSTALLS) or self.generator not in GENERATION
                or self.scaler not in SCALING or self.target not in TARGETS
                or not 2 <= self.multiple <= 6 or not 0 <= self.sharpness <= 10
                or self.protection not in ("none","bottom","both","auto")):
            raise ValueError("视频设置超出支持范围。")
        if self.rife and (self.adaptive or self.multiple>4):
            raise ValueError("RIFE 支持固定 2～4 倍，实际节奏由显示器刷新率决定。")
        if self.scale:
            if self.vsr and self.generate and not self.rife:
                raise ValueError("RTX 视频增强可单独使用或配合 RIFE。")
            if self.rife and self.scaler!="vsr":
                raise ValueError("RIFE 只能与 RTX 视频增强配合。")
            if self.magpie and self.generate:
                raise ValueError("Magpie 只支持单独放大。")
        return self

    def changed(self, **updates):
        """One surface owns the output. The UI explains any effect being disengaged."""
        cfg = replace(self, **updates)
        if cfg.rife:
            cfg = replace(cfg, multiple=min(4,cfg.multiple), adaptive=False)
        if cfg.scale and cfg.generate:
            if cfg.scaler in MAGPIE:
                if "scaler" in updates:
                    cfg = replace(cfg, generate=False)
                else:
                    cfg = replace(cfg, scale=False)
            elif cfg.rife != (cfg.scaler=="vsr"):
                cfg = replace(cfg, scale=False)
        return cfg.validate()

    def lossless_options(self):
        from framekite.engines.lossless_core import Options
        if not self.active or self.magpie or self.video_core:
            raise ValueError("未选择小黄鸭引擎。")
        self.validate()
        scaler = LS_FILTERS[self.scaler] if self.scale else 0
        return Options(scaler=scaler, subtype=int(scaler==6),
                       sharpness=self.sharpness if scaler in (1,3) else 0,
                       fg=int(self.generate), adaptive=int(self.adaptive), multiplier=self.multiple,
                       target=self.target, flow=100, queue=1, sync=0)


DEFAULT_VIDEO = Video(generator="rife",protection="bottom")
AUTO_VIDEO = replace(DEFAULT_VIDEO,protection="auto")


def _check_path(path):
    if path.resolve()!=path.absolute() or (path.exists() and path.stat().st_nlink!=1):
        raise ValueError("视频配置不能使用链接。")


class SiteStore:
    """User-written exceptions only. Never populate this from browser activity."""
    def __init__(self,path):
        self.path=Path(path)
        self.rules={}
        self.warning=""
        self._raw=None
        try:
            _check_path(self.path)
            self._raw=_read(self.path)
            self.rules=checked_rules(_decode(self._raw,{"rules"})["rules"])
        except FileNotFoundError:
            pass
        except (ValueError,OSError,TypeError,RuntimeError):
            self.warning="无法读取自定规则，已保留原文件。本次仅用内置规则。"

    def save(self,rules):
        if self.warning:
            raise ValueError(self.warning)
        rules=checked_rules(rules)
        _check_path(self.path)
        if (_read(self.path) if self.path.exists() else None)!=self._raw:
            raise ValueError("另一窗口更改了网站规则，请重新打开网站规则。")
        if rules!=self.rules:
            self._raw=_write(self.path,dict(rules=rules))
            self.rules=rules


class VideoStore:
    def __init__(self, path):
        self.path = Path(path)
        self.mode = "game"
        self.current = AUTO_VIDEO
        self.warning = ""
        self._raw = None
        try:
            _check_path(self.path)
            self._raw = _read(self.path)
            data = _decode(self._raw, {"mode","video"})
            values = data["video"]
            if (not isinstance(values,dict) or values.keys()!=asdict(Video()).keys()
                    or data["mode"] not in ("game","video")):
                raise ValueError("视频配置格式不符。")
            self.current = Video(**values).validate()
            self.mode = data["mode"]
        except FileNotFoundError:
            pass
        except (ValueError, OSError, TypeError, RuntimeError):
            self.warning = "视频配置无法读取，已保留原文件。本次只临时应用。"

    def save(self, mode, config):
        config.validate()
        if mode not in ("game","video") or self.warning:
            raise ValueError(self.warning or "无效模式。")
        _check_path(self.path)
        if (_read(self.path) if self.path.exists() else None)!=self._raw:
            raise ValueError("另一窗口更改了视频设置，请重新打开面板。")
        if (self.mode,self.current)==(mode,config):
            return
        self._raw = _write(self.path,dict(mode=mode,video=asdict(config)))
        self.mode,self.current = mode,config


class HudPreference:
    """Separate display preference so earlier clients can still load video.json."""
    def __init__(self, path):
        self.path = Path(path)
        self.enabled = True
        self.warning = ""
        self._raw = None
        try:
            _check_path(self.path)
            self._raw = _read(self.path)
            enabled = _decode(self._raw, {"enabled"})["enabled"]
            if type(enabled) is not bool:
                raise ValueError()
            self.enabled = enabled
        except FileNotFoundError:
            pass
        except (ValueError, OSError, RuntimeError):
            self.warning = "无法读取浮窗选项，已保留原文件。"

    def save(self, enabled):
        if self.warning or type(enabled) is not bool:
            raise ValueError(self.warning or "浮窗选项无效。")
        _check_path(self.path)
        if (_read(self.path) if self.path.exists() else None) != self._raw:
            raise ValueError("浮窗选项已在其他窗口更改，请重新打开面板。")
        if enabled != self.enabled:
            self._raw = _write(self.path, dict(enabled=enabled))
            self.enabled = enabled
