"""Offline interaction tests. Never open a browser or modify an existing profile."""
import os
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Event
import time
import unittest
from unittest.mock import patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import framekite
from framekite import updates
from framekite.ui import qt_app_info as info
from PySide6.QtCore import QUrl
from PySide6.QtGui import QDesktopServices
from PySide6.QtWidgets import QApplication


class AppInfo(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def setUp(self):
        directory = TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.enterContext(patch.object(framekite, "LOCAL", Path(directory.name).resolve()))
        self.query = self.enterContext(patch.object(updates, "check", return_value=updates.Result("已是最新版本")))
        self.browser = self.enterContext(patch.object(QDesktopServices, "openUrl", return_value=True))

    def open_dialog(self):
        dialog = info.UpdateDialog(None)
        self.addCleanup(dialog.reject)
        self.assertIsNone(dialog.inbox)
        dialog.show()
        return dialog

    def finish(self, dialog):
        until = time.monotonic() + 4
        while dialog.inbox is not None and time.monotonic() < until:
            self.app.processEvents()
            time.sleep(.005)
        self.assertIsNone(dialog.inbox)
        self.assertTrue(dialog.manual.isEnabled())

    def test_channel_persists_and_manual_download_is_explicit(self):
        dialog = self.open_dialog()
        self.finish(dialog)
        self.query.assert_called_once_with(False, info.VERSION, info.BUILD)
        self.assertEqual(dialog.value.text(), "已是最新版本")
        dialog.channels.button(1).click()
        self.assertEqual(dialog.value.text(), "尚未检查")
        self.assertEqual(self.query.call_count, 1)
        url = "https://github.com/Chengeeker/FrameKite/releases/download/v1.2.0/FrameKite-Windows-x64.zip"
        self.query.return_value = updates.Result("", "1.2.0", 7, url, True)
        dialog.manual.click()
        self.finish(dialog)
        self.assertEqual(self.query.call_count, 2)
        self.assertEqual(dialog.value.text(), "1.2.0（7）")
        self.assertEqual(dialog.download.text(), "下载更新")
        self.browser.assert_not_called()
        dialog.download.click()
        self.browser.assert_called_once_with(QUrl(url))
        dialog.reject()
        reopened = self.open_dialog()
        self.finish(reopened)
        self.assertEqual(reopened.channels.checkedId(), 1)
        self.query.assert_called_with(True, info.VERSION, info.BUILD)
        self.assertEqual(self.query.call_count, 3)
        reopened.channels.button(0).click()
        self.assertTrue(reopened.download.isHidden())
        self.assertEqual(reopened.url, "")

    def test_previous_channel_reply_cannot_replace_newer_result(self):
        started, resume = Event(), Event()
        self.addCleanup(resume.set)

        def wait(preview, *_):
            if preview:
                return updates.Result("暂无预发行版")
            started.set()
            resume.wait(4)
            return updates.Result("", "1.2.0", 7, "https://github.com/", False)

        self.query.side_effect = wait
        dialog = self.open_dialog()
        self.assertTrue(started.wait(4))
        old = dialog.inbox
        dialog.manual.click()
        self.assertFalse(dialog.manual.isEnabled())
        dialog.channels.button(1).click()
        self.assertEqual(self.query.call_count, 1)
        dialog.manual.click()
        self.finish(dialog)
        resume.set()
        self.assertEqual(old.get(timeout=4).version, "1.2.0")
        dialog._receive()
        self.assertEqual(dialog.value.text(), "暂无预发行版")
        self.assertTrue(dialog.download.isHidden())
        self.assertEqual(self.query.call_count, 2)

    def test_failure_allows_retry_and_fallback_is_labeled(self):
        self.query.side_effect = [RuntimeError(), updates.Result("", "1.2.0", 7,
                                  "https://github.com/Chengeeker/FrameKite/releases/tag/v1.2.0")]
        dialog = self.open_dialog()
        self.finish(dialog)
        self.assertEqual(dialog.value.text(), "检查失败")
        dialog.manual.click()
        self.finish(dialog)
        self.assertEqual(dialog.download.text(), "查看发行页")
        self.browser.return_value = False
        dialog.download.click()
        self.assertEqual(dialog.value.text(), "无法打开浏览器")
        with patch.object(updates, "save_channel", side_effect=PermissionError()):
            dialog.channels.button(1).click()
        self.assertEqual(dialog.channels.checkedId(), 0)
        self.assertEqual(dialog.value.text(), "无法保存通道")
        self.assertEqual(self.query.call_count, 2)

    def test_local_privacy_and_license_search(self):
        policy = info.Reader(None, "隐私政策")
        self.assertIn("Chengeeker", policy.text.toPlainText())
        self.assertIn("检查更新", policy.text.toPlainText())
        policy.reject()
        docs = info.Reader(None, "开放源代码许可")
        self.assertIn("GPL-3.0-only", docs.text.toPlainText())
        docs.text.anchorClicked.emit(QUrl("../LICENSE"))
        self.assertIn("GNU GENERAL PUBLIC LICENSE", docs.text.toPlainText())
        docs.search.setText("nvapi")
        self.assertIn("NVAPI", docs.name.text())
        self.assertIn("Permission is hereby granted", docs.text.toPlainText())
        docs.search.setText("no-such-project")
        self.assertIn("未找到", docs.text.toPlainText())
        docs.read("missing-license.txt")
        self.assertIn("无法读取", docs.text.toPlainText())
        docs.reject()
        self.query.assert_not_called()
        self.browser.assert_not_called()
