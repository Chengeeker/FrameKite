"""The HUD must not re-sort the topmost band on a timer.

A periodic SetWindowPos makes the NVIDIA overlay flicker, which is what the
user saw. These tests drive the real FrameHud with Qt in offscreen mode.
"""
import os
import sys
import unittest
from unittest.mock import patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from framekite import windows_api as win
from framekite.ui import qt_fps


class _Geometry:
    client_w = 2560
    client_h = 1440


class HudReorderTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        from PySide6.QtWidgets import QApplication
        cls.app = QApplication.instance() or QApplication([])

    def setUp(self):
        self.hud = qt_fps.FrameHud()
        self.hud.target = (10, 20)
        self.calls = []
        self.enterContext(patch.object(win.user, "GetForegroundWindow", return_value=10))
        self.enterContext(patch.object(win, "window_geometry", return_value=_Geometry()))
        self.enterContext(patch.object(win.user, "ClientToScreen", return_value=True))
        self.enterContext(patch.object(win.user, "SetWindowPos",
                                       side_effect=lambda *a: self.calls.append(a)))
        self.enterContext(patch.object(qt_fps.nv_desktop, "hud_anchor", return_value=None))

    def place(self, values=(180.0, 170.0, 180.0, 175.0)):
        self.hud.position(self.hud.target, 0, True, values, "game", worker_pid=None)

    def test_repeated_updates_at_the_same_place_do_not_reorder(self):
        """The counter stays put, so it must not touch the Z order again."""
        self.place()
        first = len(self.calls)
        self.assertGreaterEqual(first, 1, "the first placement must position the window")
        for _ in range(20):
            self.place()
        self.assertEqual(len(self.calls), first,
                         "SetWindowPos was re-issued while the counter did not move")

    def test_moving_the_counter_reorders_once(self):
        self.place()
        before = len(self.calls)
        # Corner 1 anchors to the right edge, so a narrower window moves it.
        self.hud.position(self.hud.target, 1, True, (180.0,)*4, "game", worker_pid=None)
        self.assertEqual(len(self.calls), before + 1)

    def test_value_changes_still_repaint_without_reordering(self):
        self.place()
        before = len(self.calls)
        for fps in (120.0, 130.0, 140.0):
            self.place(values=(fps, fps, fps, fps))
        self.assertEqual(len(self.calls), before)
        self.assertEqual(self.hud.values, ("140", "140", "140", "140"))

    def test_losing_the_foreground_does_not_hide_the_window(self):
        """Hiding and re-showing re-sorts the topmost band on every poll.

        NVIDIA's overlay repaints each time that happens, which the user sees as
        constant flicker while the game is not in front (for example Alt+Z).
        The counter must stay mapped and simply draw nothing.
        """
        self.place()
        shown = len(self.calls)
        with patch.object(win.user, "GetForegroundWindow", return_value=999):
            for _ in range(20):
                self.place()
        self.assertTrue(self.hud.isVisible(), "the window must stay mapped")
        self.assertTrue(self.hud.blank, "it must draw nothing while unfocused")
        self.assertEqual(len(self.calls), shown, "no further reordering")

    def test_returning_to_the_game_does_not_reorder_again(self):
        self.place()
        shown = len(self.calls)
        with patch.object(win.user, "GetForegroundWindow", return_value=999):
            self.place()
        self.place()
        self.assertFalse(self.hud.blank)
        self.assertEqual(len(self.calls), shown,
                         "the counter did not move, so SetWindowPos must not run")
