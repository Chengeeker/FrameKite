"""Lifecycle of a temporary Smooth Motion preference on the official game profile.

The panel owns Ctrl+Alt+F10 for the whole operation, including crash recovery.
A readback confirms only a driver preference. There is no SM Present trace here.
"""
from dataclasses import asdict

from framekite import LOCAL
from framekite.game import driver_drs as drs
from framekite.game.profiles import _read, _write, _decode

JOURNAL = LOCAL / "smooth-motion.json"
RECOVER = "请退出原神，选择「管理配置 → 恢复驱动设置」。"


def _load():
    try:
        data = _decode(_read(JOURNAL), {"before","applied","pid","pending"})
        before = drs.State(**data["before"])
        applied, pid = data["applied"], data["pid"]
        if (not isinstance(before.profile,str) or not before.profile or type(before.local) is not bool
                or (before.value is not None and type(before.value) is not int)
                or before.value not in (0,1,None) or (before.value is None and before.local)
                or type(applied) is not int or applied not in (0,1) or type(pid) is not int or pid<0
                or type(data["pending"]) is not bool):
            raise ValueError
        return data
    except FileNotFoundError:
        return None
    except (ValueError, KeyError, TypeError, OSError) as exc:
        raise RuntimeError("驱动备份无法核验，未更改驱动。请检查 .local/smooth-motion.json。") from exc


def _read_known():
    state = drs.read()
    if state.value not in (0,1,None):
        raise RuntimeError("驱动返回了未知的 Smooth Motion 值，请在 NVIDIA App 核对原神配置。")
    return state


class SmoothMotionOn(RuntimeError):
    """Driver interpolation is already on; the caller may continue without FG."""


def check_external(pid):
    """Called again on rebind. Stopping a driver session cannot unload it in a live game."""
    data = _load()
    if data and data["applied"] and (data["pid"]==pid or data["pending"]):
        raise RuntimeError("本次游戏可能仍有驱动补帧。"+RECOVER if data["pending"] else
                           "本次游戏以驱动补帧启动。请重启原神后连接外置 DLSS-G。")
    state = _read_known()
    if state.enabled:
        # Name the exact switch and where it lives: the setting is easy to turn
        # on in NVIDIA App without realising it also interpolates this game.
        raise SmoothMotionOn(
            "NVIDIA App 里原神的「平滑动作」当前是开启的，它和外置补帧会叠加。"
            "请在 NVIDIA App → 图形 → 原神 中关闭「平滑动作」后重试，"
            "或在 FrameKite 里只开画面缩放。")


def _restore(data):
    if not data or not data["pending"]:
        return
    before = drs.State(**data["before"])
    current = _read_known()
    if current != before:
        if current != drs.State(before.profile,data["applied"],True):
            raise RuntimeError("驱动配置已由其他程序更改。保留当前值和本地备份，请核对 NVIDIA App。")
        actual = drs.set_local(current,before.value if before.local else None)
        if actual.local != before.local or (before.local and actual != before):
            raise RuntimeError("恢复后未通过读回核对。"+RECOVER)
    # Keep the PID until a fresh launch. Exiting the panel while playing
    # restores the disk setting, but the old game may still be interpolating.
    _write(JOURNAL, {**data,"pending":False})


def recover():
    from framekite.game.game_launch import _check_idle
    data = _load()
    if not data or not data["pending"]:
        return "没有待恢复的驱动设置。"
    _check_idle()
    _restore(data)
    return "已恢复原神启动前的驱动设置。"


class Preference:
    """Prepare from the launch thread, then roll back on every exit path."""
    def __init__(self, enable):
        self.enable = enable
        self.data = None
        self.before = None

    def prepare(self):
        from framekite.game.game_launch import _check_idle
        if (old:=_load()) and old["pending"]:
            raise RuntimeError("上次驱动设置尚未恢复。"+RECOVER)
        before = self.before = _read_known()
        if self.enable:
            drs.require_dx11()
        if before.enabled == self.enable:
            return
        _check_idle()
        written = dict(before=asdict(before),applied=int(self.enable),pid=0,pending=True)
        _write(JOURNAL,written)
        self.data = written
        actual = drs.set_local(before,int(self.enable))
        if actual != drs.State(before.profile,int(self.enable),True):
            raise RuntimeError("未确认原神驱动设置生效，已取消启动。")

    def started(self,pid):
        if self.data:
            self.data["pid"] = pid
            _write(JOURNAL,self.data)
        elif self.enable and self.before and self.before.enabled:
            _write(JOURNAL,dict(before=asdict(self.before),applied=1,pid=pid,pending=False))

    def close(self):
        if self.data:
            _restore(self.data)
            self.data=None
