"""Offscreen checks for the advanced dialog and the main-panel direct-launch switch."""
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch
import sys
import time

from framekite.ui.panel import QApplication, Panel, ProfileStore, DEFAULTS, style_app
from framekite.ui.qt_advanced import AdvancedDialog
from framekite.advanced import Advanced
from framekite import game_tools
from PySide6.QtGui import QFontDatabase
from PySide6.QtWidgets import QMessageBox, QScrollArea


def pump():
    for _ in range(4):
        QApplication.processEvents()
        time.sleep(.01)


def check_advanced(store):
    dialog = AdvancedDialog(None, store)
    dialog.show(); pump()
    assert len(dialog.tab_buttons) == 3 and len(dialog._tabs) == 3
    # Every game tool field is exposed except FrameCap's own fps target and the
    # tools-internal fps override (the panel's frame limit owns that).
    handled = set(dialog._widgets) | {"camera_offset_x", "camera_offset_y", "camera_offset_z",
        "camera_max_distance", "fov_value", "free_cam_speed", "free_cam_sprint",
        "free_cam_sensitivity", "render_scale", "custom_title_text", "rainbow_mode",
        "rainbow_color", "camera_offset_key", "fps_limit"}
    # Fields the dialog intentionally leaves at their safe defaults: internal
    # hotkeys (the plugin's toggle/craft/cook/expedition/free-cam keys), the
    # FrameCap-owned fps target and override, the upstream fps clamp and the
    # legacy event-camera switch.
    internal = {"fps_override", "target_fps", "fps_clamp", "disable_event_camera",
                "toggle_key", "craft_key", "auto_cook_key", "auto_expedition_key",
                "free_cam_key", "free_cam_lock_key", "camera_height_speed"}
    missing = set(game_tools.DEFAULTS) - handled - internal
    assert not missing, missing
    # All pages fit horizontally and scroll vertically when needed.
    scroll = dialog.findChild(QScrollArea)
    for index in range(3):
        dialog._show_tab(index); pump()
        assert dialog.tab_buttons[index].isChecked()
        assert scroll.horizontalScrollBar().maximum() == 0
        assert dialog.width() <= dialog.screen().availableGeometry().width()
    # FPS confirmation: No keeps it off, Yes enables and edits persist.
    dialog._show_tab(0); pump()
    with patch.object(QMessageBox, "warning", return_value=QMessageBox.No) as warn:
        dialog.fps_switch.click(); pump()
        assert warn.call_count == 1 and not Advanced(store.path).framecap
    with patch.object(QMessageBox, "warning", return_value=QMessageBox.Yes):
        dialog.fps_switch.click(); pump()
    assert Advanced(store.path).framecap
    dialog.fps_limit.setText("144"); dialog.fps_limit.editingFinished.emit(); pump()
    assert Advanced(store.path).fps_limit == 144
    # A tool toggle persists and marks the pack as on; numeric input validates.
    dialog._show_tab(1); pump()
    dialog._widgets["anti_censor"][0].click(); pump()
    saved = Advanced(store.path)
    assert saved.tools["anti_censor"] and saved.gametools
    dialog._show_tab(2); pump()
    dialog.render_scale.setText("abc"); dialog.render_scale.editingFinished.emit(); pump()
    assert "需要填写数字" in dialog.status.text()
    # Turning everything back off leaves the pack off.
    dialog._show_tab(1); pump()
    dialog._widgets["anti_censor"][0].click(); pump()
    assert not Advanced(store.path).gametools
    dialog.close(); pump()


def check_panel(profiles, advanced_path):
    # Panel._advanced reads the real store path; point it at the temporary file.
    from framekite import advanced as advanced_module
    with patch.object(advanced_module, "ADVANCED_PATH", advanced_path):
        window = Panel(profiles)
        window.show(); pump()
        switch = window.direct_launch_switch
        assert switch.isVisible()
        before = switch.isChecked()
        switch.click(); pump()
        assert switch.isChecked() != before
        assert Advanced(advanced_path).direct_launch == switch.isChecked()
        # The switch is visible even when the advanced page is locked.
        locked = Advanced(advanced_path)
        locked._commit(activated=False, framecap=False, gametools=False)
        window._sync_direct_launch(); pump()
        assert switch.isVisible()
        window.close(); pump()


def main():
    app = QApplication([])
    for name in (r"C:\\Windows\\Fonts\\msyh.ttc", r"C:\\Windows\\Fonts\\msyhbd.ttc"):
        QFontDatabase.addApplicationFont(name)
    style_app(app)
    with TemporaryDirectory() as tmp:
        root = Path(tmp)
        profiles = ProfileStore(root / "profiles.json"); profiles.save(DEFAULTS)
        store = Advanced(root / "advanced.json"); store.unlock()
        check_advanced(store)
        check_panel(profiles, root / "advanced.json")
    print("Qt 高级功能分组排版、确认与持久化、主面板直接启动开关检查通过。")


if __name__ == "__main__":
    main()
