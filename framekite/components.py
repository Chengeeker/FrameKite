"""Opt-in, hash-pinned downloads into new folders in this copy of FrameKite."""
from dataclasses import dataclass
import hashlib
import json
import os
from pathlib import Path, PureWindowsPath
import shutil
import subprocess
import tempfile
import time
from urllib.error import URLError
from urllib.parse import urlsplit
from urllib.request import HTTPRedirectHandler, Request, build_opener
from zipfile import ZipFile, BadZipFile

from framekite import ASSETS, LOCAL, MANIFEST, PACKAGE, PORTABLE

FILES = json.loads((ASSETS / "components.json").read_text("utf-8"))
VIDEO_TREE = "8ad8a00f7699243736f7be81fdf078def99c2f2f229008515d5dedb86d8dcf8a"
SHELL_TREE = "0652ab69dcf09e63e15c9bc77db44c988cc51ee76a6916f715f3eb02806bb7cf"
VIDEO_CORE = "33E73E6A26728230CDB25492B48ADD354649155E6303B0A743B5EF9677ABBCBC"
CORE_NAME = f"Video.DirectML.{VIDEO_CORE[:12]}.dll"


@dataclass(frozen=True)
class Component:
    title: str
    purpose: str
    directory: str
    files: tuple[str, ...]
    terms: tuple[tuple[str, str], ...]

    @property
    def size(self):
        return sum(FILES[name]["size"] for name in self.files)


COMPONENTS = {
    "video": Component("视频增强", "浏览器补帧、字幕保护与 RTX 视频超分", "video-rife-111",
                       ("interpolate", "innounp", "pwsh"),
                       (("Interpolate-it 1.1.1", "https://github.com/Erik84/Interpolate-it/releases/tag/v1.1.1"),
                        ("InnoUnp", "https://www.rathlev-home.de/tools/prog-e.html"),
                        ("PowerShell 7.6.11", "https://github.com/PowerShell/PowerShell/releases/tag/v7.6.11"))),
    "game": Component("外置 DLSS-G", "原神 2–6 倍补帧与内置缩放，限符合上游条款的用途", "portable",
                      ("mfg", "nvidia"),
                      (("MFG 非商业使用限制", "https://github.com/NODIX-TECH/MFG-SUPER-MOTION/blob/1.1.5/LICENSE"),
                       ("NVIDIA DLSS 许可", "https://github.com/NVIDIA/DLSS/tree/v310.9.16"))),
    "scale": Component("独立缩放", "用 Magpie Experimental 放大窗口，含实验性时序重建，无需补帧", "magpie-0.7.1-experimental",
                       ("magpie",), (("Magpie Experimental 0.7.1", "https://github.com/SAOG0721/Magpie/releases/tag/v0.7.1-experimental"),)),
    "replay": Component("游戏回放", "标记前后各 5 秒的画面，需要 NVENC", "ffmpeg-9.1-essentials_build",
                        ("ffmpeg",), (("FFmpeg 9.1", "https://github.com/GyanD/codexffmpeg/releases/tag/9.1"),)),
}


def digest(path):
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def check_path(path):
    if path.resolve() != path or path.is_junction() or path.is_symlink():
        raise ValueError("组件目录不能使用符号链接或目录联接。")


def check_tree(root, expected):
    check_path(root)
    checksum = hashlib.sha256()
    for path in sorted(root.rglob("*")):
        check_path(path)
        if path.is_file():
            checksum.update(path.relative_to(root).as_posix().encode() + b"\0")
            checksum.update(bytes.fromhex(digest(path)))
    if checksum.hexdigest() != expected:
        raise ValueError(f"{root.name} 组件不完整或版本有变。")


class Cancelled(Exception):
    pass


class _Redirects(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        target = urlsplit(newurl)
        if (target.scheme != "https" or target.port not in (None, 443)
                or target.username is not None or target.password is not None
                or target.hostname not in {urlsplit(req.full_url).hostname, "release-assets.githubusercontent.com"}):
            raise ValueError("下载地址发生变化，请从官方发布页核对。")
        return super().redirect_request(req, fp, code, msg, headers, newurl)


def obtain(info, target, report, offline=None):
    """Copy an explicitly selected offline file, or stream directly from its publisher."""
    if offline is not None:
        stream = (offline / info["file"]).open("rb")
    else:
        request = Request(info["url"], headers={"User-Agent": "FrameKite-Components"})
        stream = build_opener(_Redirects()).open(request, timeout=25)
    with stream, target.open("xb") as output:
        size = 0
        checksum = hashlib.sha256()
        while chunk := stream.read(512 * 1024):
            size += len(chunk)
            if size > info["size"]:
                raise ValueError("文件大小不符，请核对上游版本。")
            checksum.update(chunk)
            output.write(chunk)
            report(size)
    if size != info["size"] or checksum.hexdigest() != info["sha256"]:
        raise ValueError(f'{info["file"]} 校验未通过，未启用。')


def extract_zip(archive, directory, *, max_bytes=600 * 1024**2, root=None):
    # An archive must already match the pinned size and SHA-256.
    directory.mkdir()
    with ZipFile(archive) as bundle:
        members = bundle.infolist()
        if len(members) > 5000 or sum(m.file_size for m in members) > max_bytes:
            raise ValueError("解压体积超出预期。")
        for member in members:
            relative = PureWindowsPath(member.filename)
            if root is not None:
                if not relative.parts or relative.parts[0] != root:
                    raise ValueError("压缩包包含异常路径。")
                if len(relative.parts) == 1:
                    if member.is_dir():
                        continue
                    raise ValueError("压缩包包含异常路径。")
                relative = PureWindowsPath(*relative.parts[1:])
            if (relative.anchor or not relative.parts or ".." in relative.parts
                    or any(os.path.isreserved(p) for p in relative.parts)
                    or (member.external_attr >> 16) & 0o170000 == 0o120000):
                raise ValueError("压缩包包含异常路径。")
            destination = directory / relative
            if member.is_dir():
                destination.mkdir(exist_ok=True, parents=True)
            else:
                destination.parent.mkdir(exist_ok=True, parents=True)
                with bundle.open(member) as src, destination.open("xb") as dst:
                    shutil.copyfileobj(src, dst)


def _run(args, cwd):
    subprocess.run(args, cwd=cwd, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                   stderr=subprocess.DEVNULL, creationflags=subprocess.CREATE_NO_WINDOW,
                   check=True, timeout=180)


def unpack_video(files, directory):
    """Unpack the verified upstream installer as data. Never run the installer."""
    tools = directory / "tools"
    extract_zip(files["innounp"], tools)
    app = directory / "portable"
    app.mkdir()
    _run([tools / "innounp.exe", "-x", "-q", "-b", "-d" + str(app),
          files["interpolate"], r"{app}\*"], tools)
    check_tree(app / "{app}", VIDEO_TREE)
    extract_zip(files["pwsh"], directory / "host")
    check_tree(directory / "host", SHELL_TREE)


def _publish(source, destination, cancelled):
    # Defender and the Windows indexer may briefly hold a freshly unpacked DLL.
    # On Windows rename never replaces an existing destination.
    for delay in (0.0, 0.1, 0.25, 0.5, 1.0, 1.5):
        if delay:
            time.sleep(delay)
        if cancelled():
            raise Cancelled()
        check_path(destination.parent)
        check_path(destination)
        if destination.exists():
            raise FileExistsError("目标目录已经存在，保留原文件。")
        try:
            source.rename(destination)
            return
        except PermissionError:
            if delay == 1.5:
                raise


def _expand(key, files, work, cancelled):
    result = work / "ready"
    result.mkdir()
    if key == "video":
        parts = work / "parts"
        parts.mkdir()
        unpack_video(files, parts)
        for name in ("portable", "host"):
            _publish(parts / name, result / name, cancelled)
    elif key == "scale":
        # The experimental release ships a top-level folder and native
        # runtimes (about 809 MiB expanded). Keep the pinned-archive check;
        # only the declared expanded-size limit and folder prefix differ.
        extract_zip(files["magpie"], result / "portable", max_bytes=900 * 1024**2,
                    root="Magpie-Experimental-x64")
        files["magpie"].rename(result / FILES["magpie"]["file"])
    else:
        archive = files["mfg" if key == "game" else "ffmpeg"]
        tar = Path(os.environ["SystemRoot"]) / "System32" / "tar.exe"
        try:
            _run([tar, "-xf", archive, "-C", result], work)
        except (OSError, subprocess.SubprocessError) as error:
            raise ValueError("系统解压工具无法处理此版本，请更新 Windows 11 或按安装指南手动解压。") from error
        if key == "game":
            engine = result / "Engine"
            library = engine / "libraries"
            library.mkdir(exist_ok=True)
            files["nvidia"].rename(library / "nvngx_dlssg.dll")
            actual = {p.relative_to(engine).as_posix(): digest(p) for p in engine.rglob("*") if p.is_file()}
            if actual != json.loads(MANIFEST.read_text("utf-8")):
                raise ValueError("引擎文件与预期不符，未启用。")
        else:
            result /= COMPONENTS[key].directory
            from framekite.diagnostics.replay import _HASH
            if any(digest(result / "bin" / (name + ".exe")) != value for name, value in _HASH.items()):
                raise ValueError("回放组件校验失败。")
    check_path(result)
    for item in result.rglob("*"):
        check_path(item)
    return result


def install(key, report, cancelled, *, offline=None, local=LOCAL):
    """Stage in the same volume. Windows rename refuses an existing destination."""
    component = COMPONENTS[key]
    destination = local / component.directory
    check_path(local)
    local.mkdir(exist_ok=True)
    check_path(destination)
    if destination.exists():
        raise FileExistsError("已有同名组件目录，已保留。请先退出程序并将旧目录移到别处。")
    if key == "video" and local == LOCAL:
        if not PORTABLE or digest(PACKAGE.parent / "video" / CORE_NAME) != VIDEO_CORE.lower():
            raise ValueError("请使用完整的便携版，源码用户请先按安装指南构建视频组件。")

    def progress(label, size):
        if cancelled():
            raise Cancelled()
        report(label, size, component.size)

    with tempfile.TemporaryDirectory(dir=local, prefix="prepare-") as temp:
        work = Path(temp)
        files = {}
        completed = 0
        for name in component.files:
            info = FILES[name]
            target = work / info["file"]
            label = ("正在读取 " if offline else "正在下载 ") + info["file"]
            progress(label, completed)
            try:
                obtain(info, target, lambda n: progress(label, completed + n), offline)
            except (URLError, TimeoutError, ConnectionError) as error:
                raise ValueError(f'{info["file"]} 下载失败，请检查网络或选择本地文件夹。') from error
            files[name] = target
            completed += info["size"]
        progress("正在解压并校验文件…", completed)
        try:
            ready = _expand(key, files, work, cancelled)
        except (BadZipFile, subprocess.SubprocessError) as error:
            raise ValueError("解压失败，请检查目录是否可写、路径长度和剩余空间。") from error
        progress("正在完成…", completed)
        _publish(ready, destination, cancelled)
