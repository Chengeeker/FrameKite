"""One NVIDIA DRS DWORD on the existing YuanShen.exe application profile.

Structures and functions: NVIDIA/nvapi nvapi.h and nvapi_interface.h.
Use the extension signatures in Orbmu2k/nvidiaProfileInspector's
Native/NVAPI/NvapiDrsWrapper.cs and its CustomSettingNames.xml. The public
GetSetting can report NOT_FOUND even when this DWORD is explicitly set.
Do not mix the two ABIs. DRS readback cannot verify playback.
"""
from contextlib import contextmanager
import ctypes as c
from dataclasses import dataclass
import threading


SETTING_ID = 0xB0D384C0
_API_MASK = 0xB0CC0875  # Smooth Motion - Enabled APIs. Read only.
_DX11 = 0x2
_NOT_FOUND = -160  # NVAPI_SETTING_NOT_FOUND
_CURRENT = _DWORD = 0
_LOCK = threading.RLock()
_P, _U = c.c_void_p, c.c_uint32
_STRING = c.c_wchar * 2048


@dataclass(frozen=True)
class State:
    profile: str
    value: int | None
    local: bool  # Explicit user value on this application profile only.

    @property
    def enabled(self) -> bool:
        return self.value == 1


class _Application(c.Structure):
    _fields_ = [("version", _U), ("predefined", _U), ("name", _STRING),
                ("friendly", _STRING), ("launcher", _STRING)]


class _Profile(c.Structure):
    _fields_ = [("version", _U), ("name", _STRING), ("gpu", _U),
                ("predefined", _U), ("apps", _U), ("settings", _U)]


class _Value(c.Union):
    # NVDRS_BINARY_SETTING (length + 4096 bytes) is the largest member.
    _fields_ = [("dword", _U), ("binary", c.c_ubyte * 4100)]


class _Setting(c.Structure):
    _fields_ = [("version", _U), ("name", _STRING), ("id", _U), ("kind", _U),
                ("location", _U), ("predefined", _U), ("has_default", _U),
                ("default", _Value), ("current", _Value)]


def _v1(cls):
    return cls(version=(1 << 16) | c.sizeof(cls))


def _api():
    if (tuple(map(c.sizeof, (_P, _Application, _Profile, _Setting))) != (8, 12296, 4116, 12320)
            or _Setting.current.offset != 8220):
        raise RuntimeError("需要 Windows x64 的 NVIDIA 驱动配置接口。")
    nv = c.CDLL("nvapi64.dll", winmode=0x800)  # LOAD_LIBRARY_SEARCH_SYSTEM32
    query = nv.nvapi_QueryInterface
    query.restype, query.argtypes = _P, (_U,)

    def invoke(index, types, *args):
        address = query(index)
        if not address:
            raise RuntimeError("当前 NVIDIA 驱动缺少所需的配置接口。")
        return c.CFUNCTYPE(c.c_int32, *types)(address)(*args)

    return invoke


def _check(status, action):
    if status in (-137, -175):
        raise RuntimeError(f"{action}权限不足，NVIDIA 驱动拒绝访问（{status}）。")
    if status in (-163, -166):
        raise RuntimeError("NVIDIA 驱动没有现成的国服原神应用配置，无法操作。")
    if status:
        raise RuntimeError(f"{action}失败，NVAPI 返回 {status}。")


def _target(api, session):
    from framekite.game.genshin_mfg import GAME

    app, info, profile = _v1(_Application), _v1(_Profile), _P()
    # NVAPI recommends a full path to resolve executable-name ambiguities.
    _check(api(0xEEE566B2, (_P, c.c_wchar_p, _P, _P), session, str(GAME), c.byref(profile),
               c.byref(app)), "查找原神驱动配置")
    if (not profile or profile.value == _P(-1).value or
            app.name.casefold() != "yuanshen.exe" or not app.predefined):
        raise RuntimeError("无法核对国服原神的 NVIDIA 预置应用。")
    for endpoint in (0xDA8466A0, 0x617BFF9F):  # Base and current global profiles
        other = _P()
        _check(api(endpoint, (_P, _P), session, c.byref(other)), "核对 NVIDIA 全局配置")
        if not other or profile.value == other.value:
            raise RuntimeError("无法区分原神与全局驱动配置，已停止。")
    _check(api(0x61CD6FD6, (_P, _P, _P), session, profile, c.byref(info)), "读取原神驱动配置")
    if not info.name or not info.predefined or not info.apps:
        raise RuntimeError("未找到专用的 NVIDIA 预置原神配置。")
    return profile, info.name


@contextmanager
def _session():
    try:
        api = _api()
        session = _P()
        _check(api(0x0150E828, ()), "初始化 NVIDIA 驱动")
        try:
            _check(api(0x0694D52E, (_P,), c.byref(session)), "创建驱动配置会话")
            if not session:
                raise RuntimeError("NVIDIA 驱动配置会话无效。")
            try:
                _check(api(0x375DBD6B, (_P,), session), "加载驱动配置")
                profile, name = _target(api, session)
                yield api, session, profile, name
            finally:
                api(0xDAD9CFF8, (_P,), session)  # DestroySession discards unsaved edits.
        finally:
            api(0xD22BDD7E, ())  # Balance only this module's Initialize.
    except OSError as exc:
        if isinstance(exc, PermissionError):
            raise RuntimeError("访问 NVIDIA 驱动配置的权限不足。") from exc
        raise RuntimeError("无法访问系统 NVIDIA 驱动配置接口。") from exc


def _state(api, session, profile, name, *, setting_id=SETTING_ID):
    setting = _v1(_Setting)
    extra = _U()
    status = api(0xEA99498D, (_P, _P, _U, _P, _P), session, profile, setting_id,
                 c.byref(setting), c.byref(extra))
    if status == _NOT_FOUND:
        return State(name, None, False)
    _check(status, "查询 Smooth Motion")
    if setting.id != setting_id or setting.kind != _DWORD or setting.location > 3:
        raise RuntimeError("Smooth Motion 的驱动配置类型或来源异常。")
    local = setting.location == _CURRENT and not setting.predefined
    return State(name, setting.current.dword, local)


def read() -> State:
    """Return the effective application setting, including inherited values."""
    with _LOCK, _session() as args:
        return _state(*args)


def require_dx11() -> None:
    """An absent API mask permits all APIs. Never change an explicit mask."""
    with _LOCK, _session() as args:
        mask = _state(*args, setting_id=_API_MASK).value
        if mask is not None and not mask & _DX11:
            raise RuntimeError("当前 Smooth Motion 配置未允许 DX11。请在 NVIDIA App 中核对原神的图形设置。")


def set_local(expected: State, value: int | None) -> State:
    """Override one setting or remove just its user override. Never edit globals."""
    if (type(expected) is not State or type(expected.local) is not bool or
            (expected.value is not None and type(expected.value) is not int) or
            (value is not None and (type(value) is not int or value not in (0, 1)))):
        raise ValueError("Smooth Motion 仅支持开启、关闭或恢复应用默认值。")
    with _LOCK:
        with _session() as args:
            api, session, profile, name = args
            current = _state(*args)
            if current != expected:
                raise RuntimeError("原神驱动配置已变化，已取消写入。请刷新后重试。")
            if (value is None and not current.local) or (current.local and value == current.value):
                return current
            if current.local and current.value not in (0, 1):
                raise RuntimeError("已有未知的 Smooth Motion 覆盖值，无法可靠还原，已保留原设置。")
            if value is None:
                # DeleteProfileSetting reverts a predefined item, or removes
                # only that DWORD if the application had no predefined value.
                _check(api(0xD20D29DF, (_P, _P, _U), session, profile, SETTING_ID),
                       "恢复原神 Smooth Motion")
            else:
                setting = _v1(_Setting)
                setting.id, setting.kind, setting.current.dword = SETTING_ID, _DWORD, value
                _check(api(0x8A2CF5F5, (_P, _P, _P, _U, _U), session, profile, c.byref(setting), 0, 0),
                       "调整原神 Smooth Motion")
            staged = _state(*args)
            if staged.local != (value is not None) or (value is not None and staged.value != value):
                raise RuntimeError("驱动未接受目标值，已取消保存。")
            _check(api(0xFCBC7E14, (_P,), session), "保存原神驱动配置")
        actual = read()
        if actual != staged:
            raise RuntimeError("保存后读回的 Smooth Motion 状态不一致，请核对原神驱动配置。")
        return actual
