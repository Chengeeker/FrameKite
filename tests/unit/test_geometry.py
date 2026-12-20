"""Window transition tests using only fake Win32 calls."""
import ctypes as c
from ctypes import wintypes as w
import unittest
from unittest.mock import patch

from framekite import windows_api as win


def set_rect(pointer, edges):
    rect = c.cast(pointer, c.POINTER(w.RECT)).contents
    rect.left, rect.top, rect.right, rect.bottom = edges
    return True


class WindowGeometryTests(unittest.TestCase):
    def setUp(self):
        self.addCleanup(c.set_last_error, c.get_last_error())
        self.user = self.enterContext(patch.object(win, "user"))
        self.dwm = self.enterContext(patch.object(win, "dwm"))
        self.owner = self.enterContext(patch.object(win, "owner", return_value=321))
        self.user.IsWindowVisible.return_value = True
        self.user.IsIconic.return_value = False
        self.user.GetWindowLongW.return_value = 0x10CF0000
        self.client = (0, 0, 1920, 1080)
        self.frame = (-1920, 30, 2, 1149)
        self.user.GetClientRect.side_effect = lambda hwnd, ptr: set_rect(ptr, self.client)
        self.dwm.DwmGetWindowAttribute.side_effect = self.extended_frame

    def extended_frame(self, hwnd, attribute, ptr, size):
        self.assertEqual(attribute, 9)
        self.assertEqual(size, c.sizeof(w.RECT))
        set_rect(ptr, self.frame)
        return 0

    def sample(self):
        return win.window_geometry(123, 321)

    def test_movement_is_ignored_but_size_and_border_changes_are_not(self):
        before = self.sample()
        self.assertEqual(before, (1920, 1080, 1922, 1119, 0x00C40000))
        self.frame = (0, 0, 1922, 1119)
        self.user.GetWindowLongW.return_value ^= 0x30000
        self.assertEqual(before, self.sample())
        self.user.GetWindowLongW.return_value = 0x90000000
        self.assertEqual(self.sample(), before._replace(style=0))
        self.frame = self.client = (0, 0, 2160, 1440)
        self.assertEqual(self.sample(), (2160, 1440, 2160, 1440, 0))
        self.user.GetWindowRect.assert_not_called()

    def test_window_rect_fallback_and_missing_frame(self):
        self.dwm.DwmGetWindowAttribute.side_effect = None
        self.dwm.DwmGetWindowAttribute.return_value = -1
        self.user.GetWindowRect.side_effect = lambda hwnd, ptr: set_rect(ptr, (8, 6, 1944, 1133))
        self.assertEqual(self.sample(), (1920, 1080, 1936, 1127, 0x00C40000))
        self.user.GetWindowRect.side_effect = None
        self.user.GetWindowRect.return_value = False
        self.assertIsNone(self.sample())

    def test_hidden_minimized_invalid_or_reused_window_is_skipped(self):
        self.assertIsNone(win.window_geometry(0, 321))
        self.assertIsNone(win.window_geometry(123, 0))
        self.assertIsNone(win.window_geometry(123, 987))
        self.user.IsWindowVisible.return_value = False
        self.assertIsNone(self.sample())
        self.user.IsWindowVisible.return_value = True
        self.user.IsIconic.return_value = True
        self.assertIsNone(self.sample())
        self.user.GetClientRect.assert_not_called()
        self.user.IsIconic.return_value = False
        self.owner.side_effect = [321, 987]
        self.assertIsNone(self.sample())

    def test_empty_or_inverted_rect_and_failed_style_lookup(self):
        self.client = (0, 0, 0, 1080)
        self.assertIsNone(self.sample())
        self.client = (0, 0, 1920, 1080)
        self.frame = (100, 0, 20, 1080)
        self.assertIsNone(self.sample())
        self.frame = self.client
        self.user.GetWindowLongW.return_value = 0
        self.assertEqual(self.sample().style, 0)
        def fail(hwnd, index):
            c.set_last_error(1400)
            return 0
        self.user.GetWindowLongW.side_effect = fail
        self.assertIsNone(self.sample())


if __name__ == "__main__":
    unittest.main()
