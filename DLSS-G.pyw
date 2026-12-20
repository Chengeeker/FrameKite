"""Shared windowed entry point for Explorer and the command line."""
from pathlib import Path
import sys

sys.dont_write_bytecode = True
sys.path.insert(0, str(Path(__file__).resolve().parent))
try:
    if sys.argv[1:] == ["--self-test"]:
        from framekite.portable_check import check
        check()
    else:
        from framekite.ui.panel import main
        main()
except Exception as exc:
    if sys.argv[1:] == ["--self-test"]:
        # A packaged pythonw.exe has no console. The build runner can use
        # python.exe to repeat this check with a traceback.
        raise
    import ctypes
    detail = str(exc)
    if isinstance(exc, ImportError):
        detail += ("\n请将完整便携包解压到本地，保留 app 文件夹。"
                   if Path(__file__).with_name("portable.json").is_file()
                   else "\n请按项目 README 里的步骤恢复 Qt 窗口组件。")
    ctypes.windll.user32.MessageBoxW(None, detail, "FrameKite 帧鸢 · 启动失败", 0x10)
    sys.exit(1)
