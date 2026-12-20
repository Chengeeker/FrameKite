"""Install a windowed shortcut using pip's prebuilt Windows GUI launcher."""
from pathlib import Path
import sys
import tempfile
from zipfile import BadZipFile, ZipFile

from pip._vendor.distlib.scripts import ScriptMaker

ROOT = Path(__file__).resolve().parents[1]


def install():
    destination = ROOT / "FrameKite.exe"
    if not (ROOT / "FrameKite.pyw").is_file():
        raise SystemExit("缺少 FrameKite.pyw，请先恢复完整源码。")
    if not Path(sys.executable).with_name("pythonw.exe").is_file():
        raise SystemExit("未找到配套的 pythonw.exe。")
    with tempfile.TemporaryDirectory(dir=ROOT) as temp:
        # Install a standard GUI entry point. No project DLLs or engine files
        # are embedded. The prebuilt launcher runs the same adjacent .pyw.
        maker = ScriptMaker(None, temp)
        maker.variants = {""}
        maker.script_template = (
            "import runpy, sys\n"
            "from pathlib import Path\n"
            "runpy.run_path(str(Path(sys.argv[0]).resolve().with_name('FrameKite.pyw')), run_name='__main__')\n"
        )
        scripts = maker.make("FrameKite = framekite.ui.panel:main",
                             options={"gui":True, "interpreter_args":["-I", "-B"]})
        template = Path(scripts[0])
        with ZipFile(template) as archive:
            assert archive.read("__main__.py").decode("utf-8") == maker.script_template
        if destination.is_symlink() or destination.is_junction():
            raise SystemExit("同名链接已存在，已保留原链接。")
        if destination.exists():
            # Only refresh this entry point, never replace an unrelated program.
            try:
                with ZipFile(destination) as old:
                    same = (old.namelist() == ["__main__.py"] and
                            old.read("__main__.py") == maker.script_template.encode("utf-8"))
            except (BadZipFile, OSError, RuntimeError):
                same = False
            if not same:
                raise SystemExit("同名文件已存在，已保留原文件。")
        template.replace(destination)
    print(destination)


if __name__ == "__main__":
    install()
