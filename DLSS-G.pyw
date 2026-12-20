"""Shared windowed entry point for Explorer and the command line."""
from pathlib import Path
import sys

sys.dont_write_bytecode = True
sys.path.insert(0, str(Path(__file__).resolve().parent))
try:
    from framekite.ui.panel import main
    main()
except Exception as exc:
    import ctypes
    detail = str(exc)
    if isinstance(exc, ImportError):
        detail += "\n请按项目 README 里的步骤恢复 Qt 窗口组件。"
    ctypes.windll.user32.MessageBoxW(None, detail, "FrameKite 帧鸢 · 启动失败", 0x10)
    sys.exit(1)
