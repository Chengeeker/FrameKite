"""In-process MagpieFX v4 spatial scaling wrapper.

Loads `MagpieFxRuntime.dll` and executes vendored MagpieFX HLSL shaders from
`framekite/assets/magpiefx/` via D3D11 compute shaders. Never downloads or
launches an external `Magpie.exe` process.
"""
import ctypes
from dataclasses import dataclass
from pathlib import Path

from framekite import ASSETS

RUNTIME_DLL = ASSETS / "MagpieFxRuntime.dll"
EFFECTS_DIR = ASSETS / "magpiefx"


@dataclass(frozen=True)
class EffectSpec:
    id: str
    label: str
    group: str  # "quality" | "balanced" | "fast"
    path: str   # relative to EFFECTS_DIR
    summary: str
    fixed_scale: int = 0  # 2 for 2x CNN models, 0 for arbitrary ratio


EFFECTS: tuple[EffectSpec, ...] = (
    EffectSpec(
        "fsrcnnx", "FSRCNNX", "quality", "FSRCNNX/FSRCNNX.hlsl",
        "神经网络 2× 超分，适合二次元与锐利线条。", fixed_scale=2,
    ),
    EffectSpec(
        "cunny_fast", "CuNNy Fast", "quality", "CuNNy2/CuNNy-fast-NVL.hlsl",
        "轻量神经网络 2× 放大，文字与轮廓更干净。", fixed_scale=2,
    ),
    EffectSpec(
        "nis", "NIS", "balanced", "NIS/NIS.hlsl",
        "NVIDIA 空间缩放与锐化，任意分辨率比例。",
    ),
    EffectSpec(
        "lanczos", "Lanczos", "balanced", "Lanczos.hlsl",
        "分离双通道抗振铃插值，细节均衡自然。",
    ),
    EffectSpec(
        "sgsr", "SGSR", "fast", "SGSR.hlsl",
        "骁龙边缘导向锐化放大，低开销高清晰。",
    ),
    EffectSpec(
        "bicubic", "Bicubic", "fast", "Bicubic.hlsl",
        "双三次插值，开销极低且边缘柔和。",
    ),
    EffectSpec(
        "bilinear", "Bilinear", "fast", "Bilinear.hlsl",
        "基础双线性插值，最低 GPU 占用。",
    ),
)

EFFECT_MAP = {spec.id: spec for spec in EFFECTS}
MP_MODE_EFFECT = {1: "cunny_fast", 2: "fsrcnnx", 3: "nis"}


def effect_path(effect_id: str) -> Path:
    spec = EFFECT_MAP.get(effect_id)
    if spec is None:
        raise ValueError(f"未知的内置缩放效果：{effect_id}")
    return EFFECTS_DIR / Path(spec.path)


def available() -> bool:
    """Whether the native runtime DLL and all vendored effect shaders are present."""
    return RUNTIME_DLL.is_file() and all(effect_path(e.id).is_file() for e in EFFECTS)


def _bind(dll: ctypes.CDLL) -> ctypes.CDLL:
    dll.MagpieFxCreate.argtypes = (ctypes.c_void_p, ctypes.c_char_p)
    dll.MagpieFxCreate.restype = ctypes.c_void_p
    dll.MagpieFxError.argtypes = (ctypes.c_void_p,)
    dll.MagpieFxError.restype = ctypes.c_char_p
    dll.MagpieFxCompile.argtypes = (ctypes.c_void_p,)
    dll.MagpieFxCompile.restype = ctypes.c_int
    dll.MagpieFxSetParam.argtypes = (ctypes.c_void_p, ctypes.c_char_p, ctypes.c_float)
    dll.MagpieFxSetParam.restype = ctypes.c_int
    dll.MagpieFxResize.argtypes = (
        ctypes.c_void_p, ctypes.c_uint32, ctypes.c_uint32,
        ctypes.c_uint32, ctypes.c_uint32,
    )
    dll.MagpieFxResize.restype = ctypes.c_int
    dll.MagpieFxRun.argtypes = (ctypes.c_void_p, ctypes.c_void_p)
    dll.MagpieFxRun.restype = ctypes.c_int
    dll.MagpieFxReadback.argtypes = (ctypes.c_void_p, ctypes.c_void_p)
    dll.MagpieFxReadback.restype = ctypes.c_int
    dll.MagpieFxDestroy.argtypes = (ctypes.c_void_p,)
    dll.MagpieFxDestroy.restype = None
    dll.MagpieFxParamCount.argtypes = (ctypes.c_void_p,)
    dll.MagpieFxParamCount.restype = ctypes.c_uint32
    dll.MagpieFxParamName.argtypes = (ctypes.c_void_p, ctypes.c_uint32)
    dll.MagpieFxParamName.restype = ctypes.c_char_p
    dll.MagpieFxParamDefault.argtypes = (ctypes.c_void_p, ctypes.c_uint32)
    dll.MagpieFxParamDefault.restype = ctypes.c_float
    dll.MagpieFxLiveStart.argtypes = (
        ctypes.c_char_p, ctypes.c_uint64, ctypes.c_uint32, ctypes.c_uint32,
    )
    dll.MagpieFxLiveStart.restype = ctypes.c_void_p
    dll.MagpieFxLiveStop.argtypes = (ctypes.c_void_p,)
    dll.MagpieFxLiveStop.restype = None
    dll.MagpieFxLiveStatus.argtypes = (
        ctypes.c_void_p, ctypes.POINTER(ctypes.c_uint32),
        ctypes.POINTER(ctypes.c_uint32), ctypes.POINTER(ctypes.c_uint32),
    )
    dll.MagpieFxLiveStatus.restype = ctypes.c_int
    dll.MagpieFxLiveError.argtypes = (ctypes.c_void_p,)
    dll.MagpieFxLiveError.restype = ctypes.c_char_p
    return dll


class FxSession:
    """Thin owning handle around one compiled MagpieFX runtime instance."""

    def __init__(self, device_ptr: int, effect_id: str, dll: ctypes.CDLL | None = None):
        if not device_ptr:
            raise ValueError("D3D11 设备指针无效。")
        shader = effect_path(effect_id)
        if not shader.is_file():
            raise FileNotFoundError(f"缺少内置缩放着色器：{shader}")
        if dll is None:
            if not RUNTIME_DLL.is_file():
                raise FileNotFoundError(f"缺少内置缩放运行时：{RUNTIME_DLL}")
            dll = _bind(ctypes.CDLL(str(RUNTIME_DLL)))
        self._dll = dll
        self._handle = dll.MagpieFxCreate(device_ptr, str(shader).encode("utf-8"))
        if not self._handle:
            raise RuntimeError(f"无法创建缩放效果实例：{effect_id}")
        rc = dll.MagpieFxCompile(self._handle)
        if rc != 0:
            msg = self.error
            self.close()
            raise RuntimeError(f"编译缩放效果 {effect_id} 失败 (rc={rc})：{msg}")
        self.effect_id = effect_id

    @property
    def error(self) -> str:
        if not self._handle:
            return ""
        raw = self._dll.MagpieFxError(self._handle)
        return raw.decode("utf-8", "replace") if raw else ""

    def set_param(self, name: str, value: float) -> None:
        if not self._handle:
            raise RuntimeError("缩放效果实例已关闭。")
        rc = self._dll.MagpieFxSetParam(self._handle, name.encode("utf-8"), float(value))
        if rc != 0:
            raise ValueError(f"无法设置参数 {name} (rc={rc})")

    def resize(self, in_w: int, in_h: int, out_w: int, out_h: int) -> None:
        if not self._handle:
            raise RuntimeError("缩放效果实例已关闭。")
        if min(in_w, in_h, out_w, out_h) <= 0:
            raise ValueError("输入与输出尺寸必须为正整数。")
        rc = self._dll.MagpieFxResize(self._handle, in_w, in_h, out_w, out_h)
        if rc != 0:
            raise RuntimeError(f"调整缩放缓冲失败 (rc={rc})：{self.error}")

    def run(self, rgba_pixels: bytes | bytearray | memoryview) -> None:
        if not self._handle:
            raise RuntimeError("缩放效果实例已关闭。")
        buf = (ctypes.c_char * len(rgba_pixels)).from_buffer_copy(rgba_pixels)
        rc = self._dll.MagpieFxRun(self._handle, ctypes.byref(buf))
        if rc != 0:
            raise RuntimeError(f"执行缩放效果失败 (rc={rc})：{self.error}")

    def readback(self, out_size: int) -> bytes:
        if not self._handle:
            raise RuntimeError("缩放效果实例已关闭。")
        buf = (ctypes.c_char * out_size)()
        rc = self._dll.MagpieFxReadback(self._handle, ctypes.byref(buf))
        if rc != 0:
            raise RuntimeError(f"读取缩放结果失败 (rc={rc})：{self.error}")
        return bytes(buf)

    def params(self) -> list[tuple[str, float]]:
        if not self._handle:
            return []
        count = int(self._dll.MagpieFxParamCount(self._handle))
        out = []
        for i in range(count):
            name = self._dll.MagpieFxParamName(self._handle, i)
            if name:
                out.append((name.decode("utf-8", "replace"), float(self._dll.MagpieFxParamDefault(self._handle, i))))
        return out

    def close(self) -> None:
        if getattr(self, "_handle", None):
            self._dll.MagpieFxDestroy(self._handle)
            self._handle = None

    def __enter__(self):
        return self

    def __exit__(self, *_):
        self.close()


class LiveFx:
    """Owns an in-process live scaling overlay session (no external Magpie.exe)."""

    def __init__(self, effect_id: str, target_hwnd: int, out_w: int = 0, out_h: int = 0,
                 dll: ctypes.CDLL | None = None):
        if not target_hwnd:
            raise ValueError("目标窗口句柄无效。")
        shader = effect_path(effect_id)
        if not shader.is_file():
            raise FileNotFoundError(f"缺少内置缩放着色器：{shader}")
        if dll is None:
            if not RUNTIME_DLL.is_file():
                raise FileNotFoundError(f"缺少内置缩放运行时：{RUNTIME_DLL}")
            dll = _bind(ctypes.CDLL(str(RUNTIME_DLL)))
        self._dll = dll
        self._handle = dll.MagpieFxLiveStart(
            str(shader).encode("utf-8"), int(target_hwnd), int(out_w), int(out_h),
        )
        if not self._handle:
            raise RuntimeError(f"无法启动内置缩放会话：{effect_id}")
        self.effect_id = effect_id

    def status(self) -> tuple[bool, int, int, str]:
        if not self._handle:
            return False, 0, 0, ""
        active = ctypes.c_uint32(0)
        width = ctypes.c_uint32(0)
        height = ctypes.c_uint32(0)
        rc = self._dll.MagpieFxLiveStatus(
            self._handle, ctypes.byref(active), ctypes.byref(width), ctypes.byref(height),
        )
        err = ""
        if rc != 0:
            raw = self._dll.MagpieFxLiveError(self._handle)
            err = raw.decode("utf-8", "replace") if raw else "内置缩放运行失败"
        return bool(active.value), int(width.value), int(height.value), err

    def close(self) -> None:
        if getattr(self, "_handle", None):
            self._dll.MagpieFxLiveStop(self._handle)
            self._handle = None

    def __enter__(self):
        return self

    def __exit__(self, *_):
        self.close()
