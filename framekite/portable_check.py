"""Non-interactive smoke test for a relocated source or portable Windows client."""
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
from unittest.mock import patch

from framekite import LOCAL, MANIFEST, PACKAGE, PORTABLE, QT_DIR, ROOT, SAMPLES
from framekite.components import CORE_NAME, VIDEO_CORE, digest
from framekite.version import BUILD, VERSION


def check():
    assert sys.flags.isolated and not sys.flags.optimize
    assert MANIFEST.is_file() and LOCAL == ROOT / ".local"
    assert (PACKAGE.parent / "FrameKite.pyw").is_file()
    if PORTABLE:
        assert Path(sys.executable).resolve().parent == ROOT / "app/runtime"
        metadata = json.loads((ROOT / "app/portable.json").read_text("utf-8"))
        assert (metadata["version"], metadata["build"]) == (VERSION, BUILD)
        assert PACKAGE == ROOT / "app/framekite"
        assert digest(ROOT / "app/video" / CORE_NAME) == VIDEO_CORE.lower()
    else:
        assert PACKAGE == ROOT / "framekite" and QT_DIR == LOCAL / "qt"
        assert (ROOT / "FrameKite.cmd").is_file()
    os.environ["QT_QPA_PLATFORM"] = "offscreen"
    from framekite.ui import panel
    from framekite.ui.qt_components import ComponentsDialog, Confirm
    from PySide6 import QtCore
    from PySide6.QtGui import QImageReader
    from PySide6.QtWidgets import QApplication
    from framekite.video import browser_address, video_rife

    assert QtCore.qVersion() == "6.12.1" and Path(QtCore.__file__).resolve().is_relative_to(QT_DIR)
    assert video_rife.HOST_SCRIPT.is_file()
    if PORTABLE:
        assert video_rife.LIBRARY == ROOT / "app/video"
        assert video_rife.HOST == LOCAL / "video-rife-111/host/pwsh.exe"
    else:
        assert video_rife.LIBRARY == LOCAL / "video-rife-111/directml"
    app = QApplication([])
    panel.style_app(app)
    shots = list(SAMPLES.glob("*.png"))
    assert len(shots) == 17 and all(QImageReader(str(p)).canRead() for p in shots)
    with tempfile.TemporaryDirectory() as temp, \
            patch.object(panel.win.user, "RegisterHotKey", return_value=True), \
            patch.object(panel.win.user, "UnregisterHotKey", return_value=True), \
            patch.object(panel.Panel, "_probe", return_value=None):
        window = panel.Panel(panel.ProfileStore(Path(temp) / "profiles.json"))
        window.show()
        app.processEvents()
        assert window.isVisible() and window.windowTitle() == panel.TITLE
        assert "FrameKite" in window.windowTitle() and "原神" in window.windowTitle()
        window.mode_items[1].click()
        app.processEvents()
        assert window.video_mode and "浏览器视频" in window.windowTitle()
        assert "FrameKite" in window.windowTitle()
        setup = ComponentsDialog(window, "video")
        setup.show()
        app.processEvents()
        assert len(setup.actions) == 4 and setup.actions["video"].isVisible()
        prompt = Confirm(setup, "video")
        prompt.show()
        app.processEvents()
        assert prompt.isVisible()
        prompt.reject()
        setup.reject()
        from framekite.ui.qt_app_info import Reader, license_files
        actions = window.support.menu().actions()
        # The advanced entry is appended after the fixed items and stays hidden
        # until the About version taps unlock it, so compare only what is shown.
        assert [a.text() for a in actions[:4]] == ["检查更新", "开放源代码许可", "隐私政策", "关于应用"]
        assert all(a.text() == "高级功能" for a in actions[4:])
        for index, phrase in ((1, "GPL-3.0-only"), (2, "Chengeeker")):
            actions[index].trigger()
            app.processEvents()
            dialog = app.activeModalWidget()
            assert isinstance(dialog, Reader) and phrase in dialog.text.toPlainText()
            dialog.reject()
        if PORTABLE:
            paths = [path for _, path in license_files()]
            assert all((ROOT / p).is_file() for p in paths)
            assert any(p.startswith("docs/licenses/qtbase/LICENSES/LGPL-3.0") for p in paths)
            assert any(p.startswith("docs/licenses/pyside/") for p in paths)
        assert not window.session and not window.video.session
        window.close()
        app.processEvents()
        # Use the same worker names as the two background entry points. An
        # invalid window cannot read a real browser or start a session.
        python = Path(sys.executable).with_name("python.exe")
        for script, args in ((browser_address.__file__, ("0", "0", "chrome")),
                             (panel.engine.__file__, ("--help",))):
            subprocess.run([python, "-I", "-S", "-B", "-X", "utf8", script, *args],
                           cwd=temp, timeout=15, capture_output=True,
                           creationflags=subprocess.CREATE_NO_WINDOW, check=True)
