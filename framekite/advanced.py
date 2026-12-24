"""Opt-in advanced features that touch the game process.

Everything here is off until the user explicitly enables it from the About
dialog. The settings live in their own small file so a normal profile export or
import never carries them to another machine.
"""
import json
from pathlib import Path
from tempfile import NamedTemporaryFile
import os

from framekite import LOCAL

ADVANCED_PATH = LOCAL / "advanced.json"
ADVANCED_TAPS = 7
# The frame limit the game ships with. Anything above it needs the helper.
VANILLA_LIMIT = 60
FPS_MIN, FPS_MAX, FPS_DEFAULT = 30, 480, 120


def _empty():
    return {"version": 1, "activated": False, "framecap": False,
            "fps_limit": FPS_DEFAULT, "direct_launch": False}


def _valid(data):
    """Accept only the exact shape this module writes."""
    if not isinstance(data, dict) or set(data) != {
            "version", "activated", "framecap", "fps_limit", "direct_launch"}:
        raise ValueError("高级设置格式不符。")
    if data["version"] != 1:
        raise ValueError("高级设置版本不受支持。")
    for key in ("activated", "framecap", "direct_launch"):
        if type(data[key]) is not bool:
            raise ValueError(f"{key} 必须是布尔值。")
    limit = data["fps_limit"]
    if type(limit) is not int or not FPS_MIN <= limit <= FPS_MAX:
        raise ValueError(f"帧率上限必须是 {FPS_MIN} 到 {FPS_MAX} 的整数。")
    if data["framecap"] and not data["activated"]:
        raise ValueError("高级功能未启用时不能设置帧率上限。")
    return data


_LEGACY_KEYS = {"version", "unlocked", "fps_unlock", "fps_limit", "direct_launch"}


def _read(data):
    """Return (settings, was_legacy) for the current or pre-rename layout."""
    if isinstance(data, dict) and set(data) == _LEGACY_KEYS:
        migrated = {("activated" if key == "unlocked" else
                     "framecap" if key == "fps_unlock" else key): value
                    for key, value in data.items()}
        return _valid(migrated), True
    return _valid(data), False


class Advanced:
    """Read and write .local/advanced.json.

    A corrupted or hand-edited file falls back to the locked defaults instead of
    failing the panel: an unreadable file must never grant the feature.
    """

    def __init__(self, path=ADVANCED_PATH):
        self.path = Path(path)
        self.data = _empty()
        self.warning = ""
        try:
            raw = self.path.read_bytes()
            self.data, legacy = _read(json.loads(raw.decode("utf-8-sig")))
        except FileNotFoundError:
            pass
        except (OSError, ValueError) as exc:
            self.warning = f"{exc} 高级设置已回到默认。"
            self.data = _empty()
        else:
            if legacy:
                # Keep the user's previous choices and save them under the
                # neutral names. A read-only file still works for this run.
                try:
                    self._commit()
                except OSError as exc:
                    self.warning = f"旧版高级设置已读取，但未能写回：{exc}"

    @property
    def activated(self):
        return self.data["activated"]

    @property
    def framecap(self):
        return self.data["framecap"]

    @property
    def fps_limit(self):
        return self.data["fps_limit"]

    @property
    def direct_launch(self):
        return self.data["direct_launch"]

    def _commit(self, **updates):
        merged = {**self.data, **updates}
        _valid(merged)
        raw = (json.dumps(merged, ensure_ascii=False, indent=2) + "\n").encode()
        self.path.parent.mkdir(parents=True, exist_ok=True)
        # Write and close before replacing: Windows refuses to move a file that
        # is still open by this process.
        temp = NamedTemporaryFile(dir=self.path.parent, prefix=".advanced-",
                                  suffix=".tmp", delete=False)
        name = temp.name
        try:
            with temp:
                temp.write(raw)
                temp.flush()
                os.fsync(temp.fileno())
            os.replace(name, self.path)
        except BaseException:
            Path(name).unlink(missing_ok=True)
            raise
        self.data = merged
        self.warning = ""

    def unlock(self):
        """Persist the unlock so the hidden page stays available afterwards."""
        if not self.data["activated"]:
            self._commit(activated=True)

    def set_framecap(self, enabled, limit=None):
        if not self.activated:
            raise ValueError("请先在「关于应用」中启用高级功能。")
        updates = {"framecap": bool(enabled)}
        if limit is not None:
            if type(limit) is not int or not FPS_MIN <= limit <= FPS_MAX:
                raise ValueError(f"帧率上限必须是 {FPS_MIN} 到 {FPS_MAX} 的整数。")
            updates["fps_limit"] = limit
        self._commit(**updates)

    def set_direct_launch(self, enabled):
        """Direct launch is safe on its own, so it needs no unlock."""
        self._commit(direct_launch=bool(enabled))
