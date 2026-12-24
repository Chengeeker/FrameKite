"""Private, hash-pinned Magpie Experimental portable scaling. Never start a game."""
import ctypes as c
from ctypes import wintypes as w
import hashlib
import json
import os
from pathlib import Path, PureWindowsPath
import subprocess
import sys
import zipfile

from framekite.game import genshin_mfg as engine
from framekite import windows_api as win

DIR = engine.ROOT/".local"/"magpie-0.7.1-experimental"
PROGRAM = DIR/"portable"
CONFIG = PROGRAM/"config"/"config.json"
CONFIG_V4E = PROGRAM/"config"/"v4e"/"config.json"
ARCHIVE = "Magpie-Experimental-x64.zip"
SHA = "a043ab5af2629f0f87e7dcf69492789b2af63a4f4881b70f1ea5ad634e6a306c"
CLASS = "Window_Magpie_967EB565-6F73-4E94-AE53-00CC42592A22"
EFFECTS = {
    "CuNNy": r"CuNNy2\CuNNy-fast-NVL",
    "FSRCNNX": r"FSRCNNX\FSRCNNX",
    "NIS": r"NIS\NIS",
    "Lanczos": "Lanczos",
    "DLSS SR": r"DLSS\DLSS_SR",
    "FSR 4": r"FSR4\FSR4_SR",
    "FSR 3": r"FSR3\FSR3_SR",
    "FSR 2": r"FSR2\FSR2_SR",
    "XeSS SR": r"XeSS\XeSS_SR",
}
# Temporal upscalers take the captured frame as their input and write the
# monitor-sized output directly. The spatial networks above instead need a
# final Lanczos pass to reach the monitor size.
TEMPORAL = ("DLSS SR", "FSR 4", "FSR 3", "FSR 2", "XeSS SR")
# The experimental build registers nine global hotkeys by default. A private
# controller must not steal any of them from the user's desktop.
SHORTCUTS = ("scale", "windowedModeScale", "toolbar", "profiler", "effectParameters",
             "screenshot", "toolbarPin", "comparison", "regionScale")


def check():
    """Reject version drift or another app's configuration tree before starting."""
    archive = DIR/ARCHIVE
    if not archive.is_file() or archive.resolve()!=archive or _digest(archive)!=SHA:
        raise RuntimeError("Magpie Experimental 便携包缺失或校验失败，请改用内置缩放。")
    expected = set()
    with zipfile.ZipFile(archive) as z:
        for item in z.infolist():
            relative = PureWindowsPath(item.filename)
            if not relative.parts or relative.parts[0] != "Magpie-Experimental-x64":
                raise RuntimeError("Magpie 目录路径异常。")
            relative = PureWindowsPath(*relative.parts[1:])
            if not relative.parts:
                continue
            path = PROGRAM/relative
            if path.resolve()!=path or not path.is_relative_to(PROGRAM):
                raise RuntimeError("Magpie 目录路径异常。")
            if not item.is_dir():
                expected.add(path)
                if not path.is_file() or not _same_file(path,z,item):
                    raise RuntimeError(f"Magpie 文件与发布包不符 · {path.name}")
    for path in PROGRAM.rglob("*"):
        if path.resolve()!=path or path.is_junction() or path.is_symlink():
            raise RuntimeError("Magpie 目录不能包含路径链接。")
        if path.is_file() and path not in expected:
            if (path.relative_to(PROGRAM).parts[0] not in ("config","cache","logs")
                    or path.suffix.lower() in (".exe",".dll",".hlsl",".cso",".asi")):
                raise RuntimeError(f"Magpie 目录存在额外组件 · {path.name}")
    if (Path(os.environ["SystemRoot"])/"System32/Magpie/TouchHelper.exe").exists():
        raise RuntimeError("为避免启动系统触摸助手，请改用内置缩放。")


def _digest(path):
    value = hashlib.sha256()
    with path.open("rb") as stream:
        for chunk in iter(lambda:stream.read(1024*1024),b""):
            value.update(chunk)
    return value.hexdigest()


def _same_file(path,archive,item):
    if path.stat().st_size != item.file_size:
        return False
    with path.open("rb") as local, archive.open(item) as packed:
        while True:
            left = local.read(1024*1024)
            right = packed.read(len(left)) if left else b""
            if left != right:
                return False
            if not left:
                return True


def idle():
    win.kernel.OpenMutexW.argtypes = (w.DWORD,w.BOOL,w.LPCWSTR)
    win.kernel.OpenMutexW.restype = w.HANDLE
    key = win.kernel.OpenMutexW(0x100000,False,"{4C416227-4A30-4A2F-8F23-8701544DD7D6}")
    if key:
        win.kernel.CloseHandle(key)
        raise RuntimeError("Magpie 已在运行，请先退出它以避免重复缩放。")
    if c.get_last_error()!=2:
        raise RuntimeError("无法检查 Magpie 状态。")


def configuration(name, executable=None, cls=None, *, demo=False, effects_table=None):
    effects = [dict(name=(effects_table or EFFECTS)[name])]
    if name in TEMPORAL:
        parameters = dict(opticalFlowMethod=0,amdOpticalFlowMode=1,nvidiaOpticalFlowQuality=2)
        if name=="DLSS SR":
            parameters["renderPreset"] = 11
        effects[0]["parameters"] = parameters
    elif name not in ("Lanczos","SGSR","NIS"):
        # Both networks have a fixed 2x stage. Resample to the actual monitor.
        effects.append(dict(name="Lanczos"))
    if name=="NIS":
        effects[0]["parameters"] = dict(sharpness=.1)
    effects[-1].update(scalingType=1,scale={"x":1.,"y":1.})
    profile = dict(scalingMode=0,captureMethod=0,captureTitleBar=False,multiMonitorUsage=0,
                   adjustCursorSpeed=False,fullscreenInitialToolbarState=0,
                   disableDirectFlip=True,frameRateLimiterEnabled=False)
    profile["3DGameMode"] = not demo
    profiles = [profile]
    if executable and cls:
        profiles.append(dict(profile,name="FrameKite",packaged=False,
                             pathRule=str(executable),classNameRule=cls,autoScale=1))
    return dict(autoCheckForUpdates=False,alwaysRunAsAdmin=False,showNotifyIcon=True,
                adminStartupDefaultsVersion=1,adminAutoStartDefaultsVersion=1,
                keepScreenOn=False,simulateExclusiveFullscreen=False,allowScalingMaximized=True,
                shortcuts={key:0 for key in SHORTCUTS},
                scalingModes=[dict(name=name,effects=effects)],profiles=profiles)


def write_config(settings):
    # This is the controller's private portable copy, never %LOCALAPPDATA%/Magpie.
    _write(CONFIG,settings)
    # Experimental reads v4e once it exists; the legacy file is migration input
    # only. Patch the full v4e document so new defaults and per-profile fields
    # survive instead of being dropped by a minimal replacement.
    if CONFIG_V4E.exists():
        try:
            current = json.loads(CONFIG_V4E.read_text(encoding="utf-8-sig"))
        except (OSError, ValueError):
            current = {}
        if not isinstance(current,dict):
            current = {}
        merged = dict(current)
        for key in ("autoCheckForUpdates","alwaysRunAsAdmin","showNotifyIcon",
                    "adminStartupDefaultsVersion","adminAutoStartDefaultsVersion",
                    "keepScreenOn","simulateExclusiveFullscreen","allowScalingMaximized"):
            if key in settings:
                merged[key] = settings[key]
        old_shortcuts = current.get("shortcuts") if isinstance(current.get("shortcuts"),dict) else {}
        merged["shortcuts"] = {key:0 for key in set(SHORTCUTS)|set(old_shortcuts)}
        merged["scalingModes"] = settings["scalingModes"]
        old_profiles = current.get("profiles") if isinstance(current.get("profiles"),list) else []
        profiles = []
        for index,profile in enumerate(settings["profiles"]):
            base = old_profiles[index] if index<len(old_profiles) and isinstance(old_profiles[index],dict) else {}
            profiles.append({**base,**profile})
        merged["profiles"] = profiles
        _write(CONFIG_V4E,merged)


def _write(path,data):
    if path.resolve()!=path or (path.exists() and (path.is_symlink() or path.stat().st_nlink!=1)):
        raise RuntimeError("Magpie 配置路径异常。")
    path.parent.mkdir(parents=True,exist_ok=True)
    with path.open("w",encoding="utf-8") as stream:
        json.dump(data,stream,indent=2)


def output_window(pid, source):
    """Accept only Magpie's own visible output for this exact source HWND."""
    user = win.user
    user.FindWindowW.argtypes = (w.LPCWSTR,w.LPCWSTR)
    user.FindWindowW.restype = w.HWND
    user.GetPropW.argtypes = (w.HWND,w.LPCWSTR)
    user.GetPropW.restype = w.HANDLE
    hwnd = user.FindWindowW(CLASS,None)
    if not hwnd or win.owner(hwnd)!=pid:
        return None
    actual = user.GetPropW(hwnd,"Magpie.SrcHWND")
    if actual and actual!=source:
        raise RuntimeError("Magpie 返回的窗口与请求不符，已停止。")
    if actual and win.window_geometry(hwnd,pid):
        return hwnd
    return None


def stop(proc):
    if proc.poll() is None:
        win.user.FindWindowW.argtypes = (w.LPCWSTR,w.LPCWSTR)
        win.user.FindWindowW.restype = w.HWND
        win.user.PostMessageW.argtypes = (w.HWND,w.UINT,w.WPARAM,w.LPARAM)
        msg=win.user.RegisterWindowMessageW("WM_MAGPIE_QUIT")
        for cls in ("Magpie_NotifyIcon","Magpie_Hotkey","Magpie_Main"):
            hwnd = win.user.FindWindowW(cls,None)
            if hwnd and msg and win.owner(hwnd)==proc.pid:
                win.user.PostMessageW(hwnd,msg,0,0)
                break
    try:
        proc.wait(timeout=2)
    except subprocess.TimeoutExpired:
        proc.terminate()
        proc.wait(timeout=3)


def child_job(proc):
    """Close the private UI child if the controller crashes (Windows x64)."""
    # JOBOBJECT_EXTENDED_LIMIT_INFORMATION begins with BASIC_LIMIT_INFORMATION.
    # Use explicit types so offsets remain correct for the Python Win64 ABI.
    class Limits(c.Structure):
        _fields_ = [("user", c.c_int64), ("job", c.c_int64), ("flags", w.DWORD),
                    ("minimum",c.c_size_t), ("maximum",c.c_size_t), ("limit",w.DWORD),
                    ("affinity",c.c_size_t), ("priority",w.DWORD), ("sched",w.DWORD),
                    ("io", c.c_uint64*6), ("memory", c.c_size_t*4)]
    api = win.kernel
    api.CreateJobObjectW.restype = w.HANDLE
    api.SetInformationJobObject.argtypes = (w.HANDLE,c.c_int,c.c_void_p,w.DWORD)
    api.AssignProcessToJobObject.argtypes = (w.HANDLE,w.HANDLE)
    job = api.CreateJobObjectW(None,None)
    if not job:
        raise c.WinError(c.get_last_error())
    limits = Limits()
    limits.flags = 0x2000  # JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE
    if not (api.SetInformationJobObject(job,9,c.byref(limits),c.sizeof(limits))
            and api.AssignProcessToJobObject(job,int(proc._handle))):
        error = c.get_last_error()
        api.CloseHandle(job)
        raise c.WinError(error)
    return job


class Worker:
    """Own the portable child, including on exceptional panel exit."""
    def __init__(self, target, name, *, test_effects=None, video=False):
        hwnd,pid = target
        demo = pid==os.getpid()
        if name not in EFFECTS and not (demo and test_effects and name in test_effects):
            raise ValueError("无效的 Magpie 缩放算法。")
        check()
        idle()
        engine.ensure_engine_available()
        cls = c.create_unicode_buffer(256)
        executable=Path(sys.executable) if demo else engine.GAME
        if video:
            from framekite.video.browser_target import foreground
            selected=foreground()
            if demo or not selected or selected.target!=target or test_effects is not None:
                raise RuntimeError("请选择要放大的浏览器窗口。")
            executable=selected.path
        if not (win.window_geometry(hwnd,pid) and win.user.GetForegroundWindow()==hwnd
                and (video or demo or win.foreground_game(engine.GAME)==target)
                and win.user.GetClassNameW(hwnd,cls,len(cls))):
            raise RuntimeError("目标不在前台，未启动 Magpie。")
        settings = configuration(name,executable,cls.value,
                                 demo=demo or video,effects_table=test_effects if demo else None)
        self.process = None
        self.job = None
        self.source = hwnd
        try:
            write_config(settings)
            info = subprocess.STARTUPINFO()
            info.dwFlags |= subprocess.STARTF_USESHOWWINDOW
            info.wShowWindow = 0
            if video and not selected.still_selected():
                raise RuntimeError("浏览器已切换，已取消。")
            self.process = subprocess.Popen([str(PROGRAM/"Magpie.exe"),"-t"],startupinfo=info,
                                creationflags=subprocess.CREATE_NO_WINDOW,cwd=PROGRAM)
            self.pid = self.process.pid
            self.job = child_job(self.process)
        except BaseException:
            self.close()
            raise

    def output(self):
        if self.process.poll() is not None:
            raise RuntimeError(f"Magpie 提前退出，退出码 {self.process.returncode}。")
        return output_window(self.pid,self.source)

    def close(self):
        try:
            if self.process is not None:
                stop(self.process)
        finally:
            if self.job:
                win.kernel.CloseHandle(self.job)
                self.job = None
        # No auto-activation after this session, even on a manual relaunch.
        write_config(configuration("Lanczos",demo=True))

    def __enter__(self):
        return self

    def __exit__(self,*_):
        self.close()
