"""Cross-module Win32 prototype conflicts.

Two modules read the process list with their own ctypes structs. Both used to
set argtypes on the same shared function objects, so whichever module ran a
snapshot last broke the other one. Reproduce that with real calls only.
"""
import ctypes as c
import unittest

from framekite import windows_api as win
from framekite.engines import lossless_core as core
from framekite.game import game_launch as launch


class PrototypeIsolationTests(unittest.TestCase):
    def setUp(self):
        self.before = (win.kernel.Process32FirstW.argtypes,
                       win.kernel.Process32NextW.argtypes)

    def tearDown(self):
        # Leave the shared table exactly as it was found.
        win.kernel.Process32FirstW.argtypes = self.before[0]
        win.kernel.Process32NextW.argtypes = self.before[1]

    def test_client_scan_does_not_rewrite_the_shared_prototypes(self):
        """A Lossless probe must not change what game_launch will call."""
        core.client_pids()
        self.assertEqual(win.kernel.Process32FirstW.argtypes, self.before[0])
        self.assertEqual(win.kernel.Process32NextW.argtypes, self.before[1])

    def test_game_launch_still_works_after_a_client_scan(self):
        """This is the failure the panel reported as 启动或运行失败."""
        core.client_pids()
        # No game process is expected in the test environment; the point is that
        # the call reaches a decision instead of raising ArgumentError.
        try:
            launch._check_idle()
        except launch.GameRunning:
            pass
        except RuntimeError as exc:
            self.assertNotIn("LP__Entry", str(exc))
        except (TypeError, c.ArgumentError) as exc:
            self.fail(f"prototype conflict returned: {exc}")

    def test_client_scan_still_works_after_game_launch_uses_its_struct(self):
        try:
            launch._check_idle()
        except launch.GameRunning:
            pass
        result = core.client_pids()
        self.assertIsInstance(result, tuple)
        self.assertTrue(all(type(pid) is int for pid in result))

    def test_repeated_alternation_keeps_both_structs_valid(self):
        for _ in range(3):
            try:
                launch._check_idle()
            except launch.GameRunning:
                pass
            core.client_pids()
        self.assertEqual(win.kernel.Process32FirstW.argtypes, self.before[0])
