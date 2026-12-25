"""Build the public Windows archive from git files and verified upstream inputs."""
import hashlib
import io
import json
import os
from pathlib import Path
import posixpath
import re
import shutil
import struct
import subprocess
import sys
import tarfile
import time
from urllib.request import Request, urlopen
from zipfile import ZipFile, ZIP_DEFLATED

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))
from framekite.components import (COMPONENTS, CORE_NAME, FILES, VIDEO_CORE, digest,
                                  extract_zip, obtain, unpack_video)
from framekite.version import BUILD, VERSION

WORK = ROOT / ".local/pack"
DOWNLOADS = WORK / "downloads"
STAGE = WORK / "FrameKite"
APP = STAGE / "app"
OUT = ROOT / "dist"
ARCHIVE = "FrameKite-Windows-x64.zip"
SOURCES = "FrameKite-Sources.zip"

# Each dependency is tied to one release and a digest, including its sources.
INPUTS = {
    "python.zip": (
        "https://www.python.org/ftp/python/3.14.10/python-3.14.10-embed-amd64.zip",
        "90905e64a840557d8c1bc4f5b74db3d7ee85e3ffb217611cac1c7813acea4159"),
    "pyside.whl": (
        "https://files.pythonhosted.org/packages/6f/f0/8db372b4730d9a847edd7c1007f23a468e5ee529a322a2e7d26fc788186f/pyside6_essentials-6.12.1-cp310-abi3-win_amd64.whl",
        "b5b31abbf2d5c64e8b756d81b198744ef62b0a3c47f0e33ca87523fdd369a9ea"),
    "shiboken.whl": (
        "https://files.pythonhosted.org/packages/d7/6e/afda9ab9c5a148af65ac154815b1a857407e35c3b9a629bf08bceb308ff2/shiboken6-6.12.1-cp310-abi3-win_amd64.whl",
        "2f1946526681a6b18c5cb9bc3dd40c30d1eb1e074d5ae092ab05ecdd9b50b8ff"),
    "qtbase-everywhere-src-6.12.1.tar.xz": (
        "https://download.qt.io/archive/qt/6.12/6.12.1/submodules/qtbase-everywhere-src-6.12.1.tar.xz",
        "cd837bb9fd631e20439a04eaa0c2f252f19ad92fdf5adf10229d0fbc2fab2d53"),
    "pyside-setup-everywhere-src-6.12.1.tar.xz": (
        "https://download.qt.io/official_releases/QtForPython/pyside6/PySide6-6.12.1-src/pyside-setup-everywhere-src-6.12.1.tar.xz",
        "0aa1cc6fccad1a3d326c01a793597d2c7cc9c81a9da2c2dd37e5d0bab04f2300"),
    "source-1.1.1.zip": (
        "https://codeload.github.com/Erik84/Interpolate-it/zip/refs/tags/v1.1.1",
        "b592229481b421ee006deb80ddfeaa69d6dd8657598cc2f102da0819e7e646c6"),
    "ref.nupkg": (
        "https://api.nuget.org/v3-flatcontainer/microsoft.netcore.app.ref/8.0.30/microsoft.netcore.app.ref.8.0.30.nupkg",
        "02fbce7941477e456d31000ca8056b2449af904cb1e06e8591e6592e3dba7012"),
}


def download(name, info):
    url, expected = info
    path = DOWNLOADS / name
    if path.is_file() and digest(path) == expected:
        return path
    for retry in range(3):
        try:
            print("Fetching", name, flush=True)
            with urlopen(Request(url, headers={"User-Agent": "FrameKite-build"}), timeout=100) as src, \
                    path.open("wb") as dst:
                if not src.url.startswith("https://"):
                    raise ValueError("Non-HTTPS mirror for " + name)
                while block := src.read(1024 * 1024):
                    dst.write(block)
                    if dst.tell() > 240 * 1024 * 1024:
                        raise ValueError("Unexpected archive size for " + name)
            if digest(path) != expected:
                raise ValueError("SHA-256 mismatch for " + name)
            return path
        except (OSError, ValueError):
            if retry == 2:
                raise
            time.sleep(2 ** retry)


def qt_files():
    # Only Qt Base plugins and bindings used by the client. Do not ship Qt
    # Designer, unrelated modules, command line tools or a global pip install.
    pyside = {"__init__.py", "_config.py", "_git_pyside_version.py", "pyside6.abi3.dll",
              "plugins/platforms/qwindows.dll", "plugins/platforms/qoffscreen.dll",
              "plugins/imageformats/qjpeg.dll", "plugins/imageformats/qico.dll"}
    for group in ("Core", "Gui", "Widgets"):
        pyside.update({"Qt" + group + ".pyd", "Qt6" + group + ".dll"})
    runtime = {"msvcp140.dll", "msvcp140_1.dll", "msvcp140_2.dll", "msvcp140_codecvt_ids.dll",
               "vcruntime140_1.dll", "concrt140.dll", "vcruntime140.dll"}
    shiboken = {"__init__.py", "_config.py", "_git_shiboken_module_version.py",
                "Shiboken.pyd", "shiboken6.abi3.dll"}
    return {"PySide6": pyside | runtime, "shiboken6": shiboken | runtime}


def prepare_qt():
    for group, names in qt_files().items():
        archive = "pyside.whl" if group == "PySide6" else "shiboken.whl"
        with ZipFile(DOWNLOADS / archive) as z:
            for name in sorted(names):
                z.extract(group + "/" + name, ROOT / ".local/qt")
    os.environ["QT_QPA_PLATFORM"] = "offscreen"
    from framekite.ui.qt_style import mark
    from PySide6.QtWidgets import QApplication
    from PySide6.QtCore import QBuffer, QIODevice
    app = QApplication([])
    images = []
    for size in (16, 24, 32, 48, 64, 128, 256):
        data = QBuffer()
        data.open(QIODevice.WriteOnly)
        assert mark(size).save(data, "PNG")
        images.append((size, bytes(data.data())))
    offset = 6 + len(images) * 16
    with (WORK / "FrameKite.ico").open("wb") as f:
        f.write(struct.pack("<HHH", 0, 1, len(images)))
        for size, png in images:
            f.write(struct.pack("<BBBBHHII", size % 256, size % 256, 0, 0, 1, 32, len(png), offset))
            offset += len(png)
        for size, png in images:
            f.write(png)
    app.quit()
    (WORK / "version.h").write_text(
        f'#define FK_VERSION_NUM {VERSION.replace(".", ",")},{BUILD}\n#define FK_VERSION "{VERSION}.{BUILD}"\n',
        encoding="ascii")


def prepare_video():
    parts = ROOT / ".local/video-rife-111"
    parts.mkdir()
    downloads = {}
    for name in COMPONENTS["video"].files:
        info = FILES[name]
        path = DOWNLOADS / info["file"]
        if not path.is_file():
            obtain(info, path, lambda n: None)
        assert digest(path) == info["sha256"]
        downloads[name] = path
    unpack_video(downloads, parts)
    shutil.copyfile(DOWNLOADS / "source-1.1.1.zip", parts / "source-1.1.1.zip")
    with ZipFile(DOWNLOADS / "ref.nupkg") as nupkg:
        for entry in nupkg.namelist():
            if entry.startswith("analyzers/dotnet/cs/Microsoft.Interop.") and entry.endswith(".dll"):
                nupkg.extract(entry, WORK / "ref")
    subprocess.run([parts / "host/pwsh.exe", "-NoLogo", "-NonInteractive", "-NoProfile",
                    "-File", ROOT / "scripts/build_video.ps1", "-VideoOnly",
                    "-InteropPath", WORK / "ref/analyzers/dotnet/cs"], check=True)
    if digest(parts / "directml" / CORE_NAME) != VIDEO_CORE.lower():
        raise ValueError("Unexpected video library hash")


def prepare():
    DOWNLOADS.mkdir(parents=True, exist_ok=True)
    for name, info in INPUTS.items():
        download(name, info)
    prepare_qt()
    prepare_video()


def archive_to(folder, target):
    with ZipFile(target, "x", ZIP_DEFLATED, compresslevel=7) as z:
        for entry in sorted(folder.rglob("*")):
            if entry.is_file():
                assert not entry.is_symlink() and entry.resolve() == entry
                z.write(entry, entry.relative_to(folder.parent).as_posix())


def include_notices():
    # Keep the original Qt module and third-party notices next to the binaries.
    # Complete upstream source archives are separate so users download them once.
    for src in DOWNLOADS.glob("*.tar.xz"):
        notices = STAGE / "docs/licenses" / src.name.partition("-")[0]
        with tarfile.open(src, "r|xz") as archive:
            for entry in archive:
                parts = Path(entry.name).parts[1:]
                if not entry.isfile() or not parts or ".." in parts:
                    continue
                name = parts[-1].lower()
                if not (parts[0] == "LICENSES" or name.startswith(("license", "copying", "copyright", "notice"))
                        or name in {"qt_attribution.json", "attribution.json", "credits.txt"}):
                    continue
                if entry.size > 2 * 1024 * 1024 or name.endswith((".cpp", ".py", ".h", ".cmake")):
                    continue
                dest = notices.joinpath(*parts)
                assert dest.resolve().is_relative_to(notices.resolve())
                dest.parent.mkdir(parents=True, exist_ok=True)
                dest.write_bytes(archive.extractfile(entry).read())
    licenses = STAGE / "docs/licenses/qtbase/LICENSES"
    assert (licenses / "LGPL-3.0-only.txt").is_file() or (licenses / "LGPL-3.0.txt").is_file()


def make_sources(revision):
    source = subprocess.check_output(["git", "archive", "--format=zip", revision], cwd=ROOT)
    with ZipFile(OUT / SOURCES, "x", ZIP_DEFLATED) as result, ZipFile(io.BytesIO(source)) as own:
        for name in own.namelist():
            if not name.endswith("/"):
                result.writestr("FrameKite/" + name, own.read(name))
        for name in INPUTS:
            if name.endswith(".tar.xz") or name == "source-1.1.1.zip":
                result.write(DOWNLOADS / name, "upstream/" + name)
        result.writestr("revision.txt", revision + "\n")


def portable_link(document, target, revision):
    """Keep samples and guides local. Link omitted developer files to this exact build."""
    if target.startswith(("https://", "http://", "#")):
        return target
    path, marker, anchor = target.partition("#")
    relative = posixpath.normpath(posixpath.join(posixpath.dirname(document), path))
    if relative.startswith("../") or relative.startswith("/"):
        raise ValueError(f"Unexpected path in {document}: {target}")
    local = "app/" + relative if relative.startswith("framekite/") else relative
    if (STAGE / local).exists():
        link = posixpath.relpath(local, posixpath.dirname(document) or ".")
        return link + marker + anchor
    if (ROOT / relative).is_dir():
        return f"https://github.com/Chengeeker/FrameKite/tree/{revision}/{relative}{marker}{anchor}"
    raise ValueError(f"Unresolved portable link in {document}: {target}")


def prepare_guides(revision):
    for guide in [STAGE / "README.md", *(STAGE / "docs").glob("*.md")]:
        document = guide.relative_to(STAGE).as_posix()
        text = guide.read_text("utf-8")
        text = re.sub(r"\]\(([^)\n]+)\)",
                      lambda m: "](" + portable_link(document, m.group(1), revision) + ")", text)
        guide.write_text(text, encoding="utf-8", newline="\n")


def package():
    OUT.mkdir()
    APP.mkdir(parents=True)
    revision = subprocess.check_output(["git", "rev-parse", "HEAD"], cwd=ROOT, text=True).strip()
    assert revision == os.environ["GITHUB_SHA"]
    # Never copy an existing working directory, local settings, caches or engines.
    tracked = subprocess.check_output(["git", "ls-files", "-z"], cwd=ROOT).decode("utf-8")
    for name in tracked.rstrip("\0").split("\0"):
        if name in {"LICENSE", "README.md"} or name.startswith("docs/"):
            dest = STAGE / name
        elif name == "FrameKite.pyw" or name.startswith("framekite/"):
            dest = APP / name
        else:
            continue
        assert Path(name).suffix.lower() not in {".exe", ".dll", ".key", ".pfx", ".bks", ".log", ".mp4"}
        dest.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(ROOT / name, dest)
    shutil.copyfile(ROOT / "scripts/portable/quickstart.txt", STAGE / "使用说明.txt")
    shutil.copyfile(WORK / "FrameKite.exe", STAGE / "FrameKite.exe")
    # Optional FPS-unlock stub. It is only loaded when the user unlocks the
    # advanced page and enables it, so a build without it stays functional.
    stub = WORK / "FrameCap.dll"
    if stub.is_file():
        (APP / "framekite" / "assets").mkdir(parents=True, exist_ok=True)
        shutil.copyfile(stub, APP / "framekite" / "assets" / "FrameCap.dll")
    # Optional in-game feature pack (FufuLauncher.UnlockerIsland, AGPL-3.0).
    # Like the frame-rate helper it only loads when the advanced page enables it.
    tools = WORK / "FrameKiteGameTools.dll"
    if tools.is_file():
        (APP / "framekite" / "assets").mkdir(parents=True, exist_ok=True)
        shutil.copyfile(tools, APP / "framekite" / "assets" / "FrameKiteGameTools.dll")
    magpiefx = WORK / "MagpieFxRuntime.dll"
    if magpiefx.is_file():
        (APP / "framekite" / "assets").mkdir(parents=True, exist_ok=True)
        shutil.copyfile(magpiefx, APP / "framekite" / "assets" / "MagpieFxRuntime.dll")
    extract_zip(DOWNLOADS / "python.zip", APP / "runtime")
    for group, names in qt_files().items():
        for name in names:
            dest = APP / "qt" / group / name
            dest.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(ROOT / ".local/qt" / group / name, dest)
    video = ROOT / ".local/video-rife-111/directml"
    (APP / "video").mkdir()
    for name in (CORE_NAME, "LICENSE.txt"):
        shutil.copyfile(video / name, APP / "video" / name)
    assert digest(APP / "video" / CORE_NAME) == VIDEO_CORE.lower()
    (APP / "portable.json").write_text(json.dumps({
        "version": VERSION, "build": BUILD, "commit": revision, "platform": "windows-x64",
    }, indent=2) + "\n", encoding="utf-8")
    prepare_guides(revision)
    include_notices()
    make_sources(revision)
    archive_to(STAGE, OUT / ARCHIVE)
    with ZipFile(OUT / ARCHIVE) as z:
        assert z.testzip() is None
        assert not any({".local", "__pycache__", ".git", "fsr_sm_lab"} & set(Path(p).parts)
                       for p in z.namelist())
        assert {p.lower().split("/")[-1] for p in z.namelist() if p.lower().endswith(".exe")} == {
            "framekite.exe", "python.exe", "pythonw.exe"}
        assert all(not p.endswith((".onnx", ".rar", ".mp4", ".log", ".bak", ".bks", ".pem", ".pfx"))
                   for p in z.namelist())
        print("Portable files:", len(z.namelist()))
    sums = "".join(f"{digest(OUT / name)}  {name}\n" for name in (ARCHIVE, SOURCES))
    (OUT / "SHA256SUMS.txt").write_text(sums, encoding="ascii", newline="\n")
    print(sums)


def verify():
    # Re-extract, move and test the exact archive shipped to users. Work outside
    # the checkout, with no developer PATH, user packages, GPU or engine folders.
    work = Path(os.environ["RUNNER_TEMP"]) / "FrameKite-verify"
    extract_zip(OUT / ARCHIVE, work)
    client = work / "便携 试用"
    from framekite.components import _publish
    _publish(work / "FrameKite", client, lambda: False)
    assert not (client / ".local").exists()
    exe = client / "FrameKite.exe"
    env = dict(os.environ)
    env.update(PATH=str(Path(os.environ["SystemRoot"]) / "System32"), PYTHONNOUSERSITE="1",
               PYTHONHOME="Z:/missing", PYTHONPATH="Z:/missing", QT_PLUGIN_PATH="Z:/missing",
               QT_QPA_PLATFORM="offscreen", QT_LOGGING_RULES="qt.qpa.*=false")
    subprocess.run([client / "app/runtime/python.exe", "-I", "-B", "-X", "utf8",
                    client / "app/FrameKite.pyw", "--self-test"],
                   env=env, cwd=work, check=True, timeout=60)
    subprocess.run([exe, "--self-test"], cwd=work, env=env, check=True, timeout=80)
    assert not (client / ".local/paths.ini").exists()
    print("Relocated native launcher and embedded Python smoke tests passed.")


if __name__ == "__main__":
    if os.environ.get("GITHUB_ACTIONS") != "true" or not __debug__:
        raise SystemExit("Use the Windows portable workflow with assertions enabled.")
    {"prepare": prepare, "package": package, "verify": verify}[sys.argv[1]]()
