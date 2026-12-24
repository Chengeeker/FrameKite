"""Versioned, local-only scaling and frame generation settings."""
import json
import os
from pathlib import Path
from tempfile import NamedTemporaryFile
import unicodedata

from framekite import LOCAL

PROFILE_PATH = LOCAL / "profiles.json"
# Local preset ID. The native engine accepts queue targets 0..2 only.
SHORT_BUFFER = 3
SMART_BUFFER = 4
ORIGINAL_PACING, RESPONSIVE_PACING, STEADY_PACING = range(3)
PACING_NAMES = {STEADY_PACING:"稳帧优先", RESPONSIVE_PACING:"响应优先", ORIGINAL_PACING:"原版"}
EXTERNAL, AUTO, DRIVER, LOSSLESS = range(4)
LANCZOS, FSR1, ANIME4K, TEXT_SMOOTH = 1, 2, 3, 4
SCALERS = {LANCZOS:"Lanczos", FSR1:"FSR 1.0", ANIME4K:"Anime4K", TEXT_SMOOTH:"文字平滑"}
MAGPIE_SCALERS = {1:"CuNNy", 2:"FSRCNNX", 3:"NIS", 4:"DLSS SR", 5:"FSR 4", 6:"FSR 3", 7:"FSR 2", 8:"XeSS SR"}
LS_SCALERS = {1:"LS1", 6:"Anime4K M", 3:"NIS"}
# Optional fields are absent from legacy presets and their exports until used.
EXTRA_DEFAULTS = {"mp_mode":0, "ls_scaler":0, "ls_flow":100, "ls_queue":1, "ls_sharpness":1}
DEFAULTS = {
    "scale_enabled": 0, "scale_mode": LANCZOS,
    "fg_enabled": 1, "fg_backend": AUTO,
    "multiplier": 6, "screen_limit": 0, "flow": 100, "queue": 0,
    "low_latency": 1, "fixed_beat": 1, "still": 1, "hud_ai": 0,
    "sharpness": 0, "counter": 1, "adaptive": 0, "target_fps": 240, "match_refresh": 0,
    "guard": 0, "turn_only": 0, "nv_overlay": 0, "counter_pos": 0, "msm_tri": 0,
    "first_pacing": STEADY_PACING,
}
_LIMITS = {"scale_mode": (LANCZOS, TEXT_SMOOTH), "fg_backend": (EXTERNAL, LOSSLESS), "multiplier": (2, 6), "flow": (10, 100), "queue": (0, SMART_BUFFER), "sharpness": (0, 100),
           "mp_mode": (0,max(MAGPIE_SCALERS)), "ls_scaler": (0,6), "ls_flow": (25,100), "ls_queue": (0,2), "ls_sharpness": (0,10),
           "target_fps": (30, 1000), "counter_pos": (0, 3), "first_pacing": (0, STEADY_PACING)}
_VERSION = 1
_MAX_BYTES = 2 * 1024 * 1024


def validate(settings):
    """Return a fresh frame generation profile, including for legacy v1 files."""
    if not isinstance(settings, dict) or settings.keys() - DEFAULTS.keys() - EXTRA_DEFAULTS.keys() - {"sr_mode"}:
        raise ValueError("配置包含不支持的选项。")
    result = {**DEFAULTS, **settings}
    legacy = result.pop("sr_mode", -1)
    if type(legacy) is not int or legacy not in (-1, 0, 1, 2, 3, 4, 6):
        raise ValueError("旧版配置的 sr_mode 无效。")
    for key, value in result.items():
        lo, hi = _LIMITS.get(key, (0, 1))
        if type(value) is not int or not lo <= value <= hi:
            raise ValueError(f"{key} 的值必须是 {lo} 到 {hi} 的整数。")
    # Older "mouse only" profiles explicitly opted out of the image veto.
    # Preserve that choice on import. No current mode can limit the mouse ratio.
    if turn_only(result):
        result["guard"] = 0
    result["turn_only"] = 0
    if result.get("mp_mode") and result.get("ls_scaler"):
        raise ValueError("仅缩放时只能选用一种引擎。")
    if result.get("ls_scaler") and result["ls_scaler"] not in LS_SCALERS:
        raise ValueError("未启用这种小黄鸭缩放算法。")
    if result["fg_enabled"] and result["fg_backend"]==LOSSLESS and result["scale_enabled"]:
        if result.get("mp_mode"):
            raise ValueError("Magpie 仅支持单独缩放，不能叠加小黄鸭。")
        if not result.get("ls_scaler"):
            result["ls_scaler"]=1
    if result["fg_enabled"] and result["fg_backend"] == DRIVER:
        if result["scale_enabled"]:
            raise ValueError("联用画面缩放时请选择外置 DLSS-G，或关闭面板的帧生成。")
        if legacy != -1 or not driver_mode(result):
            raise ValueError("NVIDIA 驱动仅支持固定 2×，请检查配置。")
    elif legacy != -1 and driver_mode(result):
        # Legacy Auto + fixed 2x used the external engine when SR was enabled.
        # Removing the old key must not turn on a driver change at launch.
        result["fg_backend"] = EXTERNAL
    return result


def turn_only(settings):
    """Interpret the deprecated mouse-only flag in old profiles and recordings."""
    return bool(settings.get("guard") and settings.get("turn_only")
                and not settings.get("adaptive") and type(settings.get("multiplier")) is int
                and settings["multiplier"]>2)


def driver_mode(settings):
    """Resolve the backend strictly from the requested profile."""
    return bool(settings["fg_enabled"] and not settings.get("scale_enabled")
                and settings.get("fg_backend", AUTO) in (AUTO, DRIVER)
                and settings.get("sr_mode", -1) == -1 and not settings["adaptive"]
                and settings["multiplier"] == 2)


def magpie_mode(settings):
    """Remember the solo scaler while FG is using its own renderer."""
    return bool(settings.get("scale_enabled") and not settings.get("fg_enabled")
                and settings.get("mp_mode"))


def lossless_mode(settings):
    if settings.get("fg_enabled"):
        return settings.get("fg_backend") == LOSSLESS
    return bool(settings.get("scale_enabled") and settings.get("ls_scaler"))


def alternative(settings):
    return magpie_mode(settings) or lossless_mode(settings)


def _name(value):
    if (not isinstance(value, str) or not 1 <= len(value.strip()) <= 32 or
            any(unicodedata.category(ch).startswith("C") or ch in '<>:"/\\|?*' for ch in value)):
        raise ValueError("请输入 1 至 32 个字符的配置名称，不含换行或文件名特殊符号。")
    return value.strip()


def _unique_keys(pairs):
    data = dict(pairs)
    if len(data) != len(pairs):
        raise ValueError("配置文件中有重复字段。")
    return data


def _read(path):
    with path.open("rb") as file:
        raw = file.read(_MAX_BYTES + 1)
    if len(raw) > _MAX_BYTES:
        raise ValueError("配置文件过大。")
    return raw


def _decode(raw, keys):
    try:
        data = json.loads(raw.decode("utf-8-sig"), object_pairs_hook=_unique_keys)
    except (ValueError, RecursionError) as exc:
        raise ValueError("无法解析配置文件。") from exc
    if not isinstance(data, dict) or type(data.get("version")) is not int or data["version"] != _VERSION:
        raise ValueError("配置文件缺少版本或版本不受支持。")
    if data.keys() != {"version", *keys}:
        raise ValueError("配置文件格式不符。")
    return data


def _stage(path, raw, *, prefix=".profiles-", suffix=""):
    temp = NamedTemporaryFile(dir=path.parent, prefix=prefix, suffix=suffix, delete=False)
    try:
        with temp:
            temp.write(raw)
            temp.flush()
            os.fsync(temp.fileno())
        return Path(temp.name)
    except BaseException:
        Path(temp.name).unlink(missing_ok=True)
        raise


def _write(path, payload):
    raw = (json.dumps({"version": _VERSION, **payload}, ensure_ascii=False, indent=2) + "\n").encode()
    if len(raw) > _MAX_BYTES:
        raise ValueError("配置文件过大。")
    path.parent.mkdir(parents=True, exist_ok=True)
    temp = _stage(path, raw)
    try:
        os.replace(temp, path)
    except BaseException:
        temp.unlink(missing_ok=True)
        raise
    return raw


class ProfileStore:
    def __init__(self, path=PROFILE_PATH):
        self.path = Path(path)
        self.active = "默认配置"
        self.profiles = {self.active: DEFAULTS.copy()}
        self.warning = ""
        self._raw = None
        try:
            self._raw = _read(self.path)
            data = _decode(self._raw, {"active", "profiles"})
            entries = data["profiles"]
            if not isinstance(entries, dict) or not entries:
                raise ValueError("配置列表为空或无效。")
            if (any(_name(key) != key for key in entries) or
                    len({k.casefold() for k in entries}) != len(entries)):
                raise ValueError("配置名称首尾有空格或名称重复。")
            if not isinstance(data["active"], str) or data["active"] not in entries:
                raise ValueError("找不到上次选中的配置。")
            self.profiles = {key: validate(settings) for key, settings in entries.items()}
            self.active = data["active"]
        except FileNotFoundError:
            pass  # First use. Opening the controller need not write anything.
        except (OSError, ValueError) as exc:
            self.warning = f"{exc} 已保留原文件，暂用默认配置。"
            if self.can_recover:
                self.warning += "可在“管理配置”中备份并重建。"

    @property
    def can_recover(self):
        return bool(self.warning) and self._raw is not None

    def recover(self):
        """Explicit recovery only. Keep a byte-for-byte copy before replacing bad JSON."""
        if not self.can_recover:
            raise ValueError("当前配置库无需重建或无法安全备份。")
        self._check_revision()
        backup = _stage(self.path, self._raw, prefix="profiles-", suffix=".bak")
        self._check_revision()
        self._raw = _write(self.path, {"active": self.active, "profiles": self.profiles})
        self.warning = ""
        return backup

    @property
    def current(self):
        return self.profiles[self.active].copy()

    def _check_revision(self):
        try:
            latest = _read(self.path)
        except FileNotFoundError:
            latest = None
        if latest != self._raw:
            raise ValueError("配置已在其他窗口中变更，请在“管理配置”中重新读取。")

    def _commit(self, active, profiles):
        if self.warning:
            raise ValueError(self.warning)
        self._check_revision()
        self._raw = _write(self.path, {"active": active, "profiles": profiles})
        self.active, self.profiles = active, profiles

    def select(self, name):
        if _name(name) != name or name not in self.profiles:
            raise ValueError("找不到所选配置。")
        if name != self.active:
            self._commit(name, self.profiles)

    def save(self, settings):
        self._commit(self.active, {**self.profiles, self.active: validate(settings)})

    def create(self, name, settings):
        name = _name(name)
        if name.casefold() in {k.casefold() for k in self.profiles}:
            raise ValueError("已有同名配置，请使用其他名称。")
        self._commit(name, {**self.profiles, name: validate(settings)})

    def rename(self, new_name):
        new_name = _name(new_name)
        if any(k != self.active and k.casefold() == new_name.casefold() for k in self.profiles):
            raise ValueError("已有同名配置，请使用其他名称。")
        self._commit(new_name, {new_name if k == self.active else k: v for k, v in self.profiles.items()})

    def delete(self):
        if len(self.profiles) == 1:
            raise ValueError("至少保留一个配置。")
        remaining = {k: v for k, v in self.profiles.items() if k != self.active}
        self._commit(next(iter(remaining)), remaining)

    def export_file(self, path):
        path = Path(path)
        if path.resolve() == self.path.resolve():
            raise ValueError("请选择其他位置，不能覆盖配置库。")
        _write(path, {"name": self.active, "settings": self.current})

    def import_file(self, path):
        data = _decode(_read(Path(path)), {"name", "settings"})
        base = name = _name(data["name"])
        names = {k.casefold() for k in self.profiles}
        number = 2
        while name.casefold() in names:
            suffix = f" ({number})"
            name = base[:32 - len(suffix)].rstrip() + suffix
            number += 1
        self.create(name, data["settings"])
