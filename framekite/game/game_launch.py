"""Launch the official client with its saved display settings or at 1440p fullscreen."""
from contextlib import contextmanager
import ctypes as c
from ctypes import wintypes as w
import subprocess

from framekite.game.genshin_mfg import GAME
from framekite.windows_api import bounds, kernel, window_geometry


QHD = (2560, 1440)


def matches_fullscreen(target, size, geo=None):
    """Check physical pixels and placement, including on secondary monitors."""
    if geo is None:
        geo = window_geometry(*target)
    if not geo or geo.style or geo[:2] != size or geo[2:4] != size:
        return False
    return bounds(target[0], size, False) == bounds(target[0], None, True)


def require_fullscreen(size, fullscreen):
    """The only supported explicit display override is borderless 2560×1440."""
    if (fullscreen is not True or type(size) is not tuple or size != QHD
            or any(type(n) is not int for n in size)):
        raise ValueError("仅支持以 2560×1440 无边框全屏启动。")


class _Process(c.Structure):
    _fields_ = [
        ("dwSize", w.DWORD), ("cntUsage", w.DWORD), ("th32ProcessID", w.DWORD),
        ("th32DefaultHeapID", c.c_size_t), ("th32ModuleID", w.DWORD),
        ("cntThreads", w.DWORD), ("th32ParentProcessID", w.DWORD),
        ("pcPriClassBase", w.LONG), ("dwFlags", w.DWORD), ("szExeFile", w.WCHAR * 260),
    ]


kernel.CreateToolhelp32Snapshot.argtypes = (w.DWORD, w.DWORD)
kernel.CreateToolhelp32Snapshot.restype = w.HANDLE
kernel.Process32FirstW.argtypes = kernel.Process32NextW.argtypes = (w.HANDLE, c.POINTER(_Process))
kernel.CreateMutexW.argtypes = (c.c_void_p, w.BOOL, w.LPCWSTR)
kernel.CreateMutexW.restype = w.HANDLE


class GameRunning(RuntimeError):
    pass


class LaunchBusy(RuntimeError):
    pass


def _check_idle():
    # A client may still be starting or shutting down and have no top-level window.
    error = "无法确认原神是否已在运行，已取消启动。"
    snapshot = kernel.CreateToolhelp32Snapshot(2, 0)  # TH32CS_SNAPPROCESS
    if not snapshot or snapshot == w.HANDLE(-1).value:
        raise RuntimeError(error)
    try:
        item = _Process()
        item.dwSize = c.sizeof(item)
        if not kernel.Process32FirstW(snapshot, c.byref(item)):
            raise RuntimeError(error)
        while True:
            if item.szExeFile.casefold() == GAME.name.casefold():
                raise GameRunning("原神已在运行。请使用现有窗口，或正常退出游戏后再启动。")
            if not kernel.Process32NextW(snapshot, c.byref(item)):
                if c.get_last_error() != 18:  # ERROR_NO_MORE_FILES
                    raise RuntimeError(error)
                return
    finally:
        kernel.CloseHandle(snapshot)


def launch_game(size: tuple[int, int], *, fullscreen=False) -> int:
    require_fullscreen(size, fullscreen)
    return _launch(fullscreen=True).pid


def launch_game_directly():
    """Start YuanShen.exe on its own, without the miHoYo launcher.

    The game client is a standalone executable that shows its own login screen;
    the launcher only handles updates and the account SDK. Returns the process
    handle so a caller can watch for exit without ever closing the game.
    """
    return _launch(fullscreen=False)


def launch_driver_game(*, fullscreen=False, prepare):
    """Return a process handle to observe exit without ever closing the game."""
    if type(fullscreen) is not bool:
        raise ValueError("全屏参数无效。")
    return _launch(fullscreen=fullscreen, prepare=prepare)


@contextmanager
def launch_lock():
    # All launches share this per-session mutex.
    c.set_last_error(0)
    guard = kernel.CreateMutexW(None, False, r"Local\GenshinDLSS.WindowLaunch")
    if not guard:
        raise RuntimeError("无法确认启动状态，已取消启动。")
    try:
        if c.get_last_error() == 183:  # ERROR_ALREADY_EXISTS
            raise LaunchBusy("另一面板正在启动原神。")
        yield
    finally:
        kernel.CloseHandle(guard)


def _launch(*, fullscreen, prepare=None):
    args = ["-screen-fullscreen", "1", "-screen-width", str(QHD[0]),
            "-screen-height", str(QHD[1]), "-window-mode", "borderless"] if fullscreen else []
    try:
        if not GAME.is_file() or GAME.resolve(strict=True) != GAME:
            raise RuntimeError("未找到指定位置的原神客户端，请检查官方安装路径。")
        with launch_lock():
            try:
                _check_idle()
            except RuntimeError as exc:
                if prepare is not None:
                    raise RuntimeError("驱动 2× 需要原神完全退出。如需连接当前游戏，请改选外置 DLSS-G。") from exc
                raise
            if prepare is not None:
                prepare()
                _check_idle()  # The official launcher does not share our mutex.
            # CREATE_NO_WINDOW keeps a console from flashing over the game while
            # the client starts. The game draws its own window either way.
            return subprocess.Popen([str(GAME), *args], cwd=GAME.parent,
                                    creationflags=subprocess.CREATE_NO_WINDOW)
    except OSError as exc:
        raise RuntimeError(f"原神启动失败，系统错误 {exc.winerror or exc.errno}。") from exc
