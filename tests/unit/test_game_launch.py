"""No client, file, process list, or GPU access."""
import ctypes as c
from pathlib import Path
import unittest
from unittest.mock import call, patch

from framekite.game import game_launch as launch
from framekite.windows_api import WindowGeometry


class LaunchTests(unittest.TestCase):
    def setUp(self):
        self.start = self.enterContext(patch("framekite.game.game_launch.subprocess.Popen"))
        self.start.return_value.pid = 12345
        self.enterContext(patch.object(Path, "is_file", return_value=True))
        self.resolve = self.enterContext(patch.object(Path, "resolve", return_value=launch.GAME))
        self.k = self.enterContext(patch("framekite.game.game_launch.kernel"))
        self.k.CreateMutexW.return_value = 9
        self.k.CreateToolhelp32Snapshot.return_value = 11
        self.k.Process32FirstW.side_effect = self.k.Process32NextW.side_effect = self._next
        self.names = iter(["System", "YuanShenHelper.exe"])
        self.end_error = 18
        self.addCleanup(c.set_last_error, c.get_last_error())

    def _next(self, snapshot, output):
        self.assertEqual(snapshot, 11)
        item = c.cast(output, c.POINTER(launch._Process)).contents
        self.assertEqual(item.dwSize, c.sizeof(item))
        name = next(self.names, None)
        if name is None:
            c.set_last_error(self.end_error)
            return False
        item.szExeFile = name
        return True

    def test_driver_fullscreen_uses_same_borderless_parameters(self):
        with patch.object(launch,"_check_idle"):
            launch.launch_driver_game(fullscreen=True,prepare=lambda:None)
        self.start.assert_called_once_with([str(launch.GAME), "-screen-fullscreen", "1",
            "-screen-width", "2560", "-screen-height", "1440", "-window-mode", "borderless"],
            cwd=launch.GAME.parent, creationflags=launch.subprocess.CREATE_NO_WINDOW)
        self.start.return_value.terminate.assert_not_called()

    def test_driver_preparation_is_inside_guard_with_no_implicit_size(self):
        events=[]
        with patch.object(launch,"_check_idle",side_effect=lambda: events.append("idle")):
            client=launch.launch_driver_game(prepare=lambda: events.append("prepare"))
        self.assertEqual(events,["idle","prepare","idle"])
        self.assertIs(client,self.start.return_value)
        self.start.assert_called_once_with(
            [str(launch.GAME)],cwd=launch.GAME.parent,
            creationflags=launch.subprocess.CREATE_NO_WINDOW)

    def test_driver_race_does_not_launch_second_client(self):
        with patch.object(launch,"_check_idle",side_effect=[None,RuntimeError("已启动")]):
            with self.assertRaisesRegex(RuntimeError,"已启动"):
                launch.launch_driver_game(fullscreen=True,prepare=lambda:None)
        self.start.assert_not_called()
        self.k.CloseHandle.assert_called_once_with(9)

    def test_driver_cannot_touch_running_game_settings(self):
        self.names=iter(["YuanShen.exe"])
        with self.assertRaisesRegex(RuntimeError,"完全退出"):
            launch.launch_driver_game(prepare=lambda:self.fail("touched driver"))
        self.start.assert_not_called()

    def test_fullscreen_args_change_display_only(self):
        for size, flag in [((1280,720),True), ((1707,960),False), (launch.QHD,False), (launch.QHD,"1")]:
            with self.assertRaises(ValueError):
                launch.launch_game(size, fullscreen=flag)
        with self.assertRaises(ValueError):
            launch.launch_game((1707,960))
        self.assertEqual(launch.launch_game(launch.QHD, fullscreen=True), 12345)
        self.assertEqual(self.k.CloseHandle.call_args_list, [call(11), call(9)])
        self.start.assert_called_once_with([str(launch.GAME), "-screen-fullscreen", "1",
            "-screen-width", "2560", "-screen-height", "1440", "-window-mode", "borderless"],
            cwd=launch.GAME.parent, creationflags=launch.subprocess.CREATE_NO_WINDOW)

    def test_fullscreen_rejects_offset_border_or_wrong_monitor(self):
        target = 900,12345
        size = launch.QHD
        full = WindowGeometry(*size,*size,0)
        geom = self.enterContext(patch.object(launch, "window_geometry", return_value=full))
        pos = ((-2560,0), size)
        bounds = self.enterContext(patch("framekite.game.game_launch.bounds", return_value=pos))
        self.assertTrue(launch.matches_fullscreen(target,size))
        for mismatch in (((-2559,0),size), ((-2560,0),(1920,1080))):
            bounds.side_effect = [pos,mismatch]
            self.assertFalse(launch.matches_fullscreen(target,size))
        for geo in (None,full._replace(style=1),full._replace(frame_h=1441),full._replace(client_w=1280)):
            geom.return_value = geo
            self.assertFalse(launch.matches_fullscreen(target,size))

    def test_reject_invalid_size_before_checking_client(self):
        for size in (None, [2560,1440], (2560.,1440), (), (1280, 720, 3), (True, 720), (1280., 720),
                     ("1280 -arg", 720), (639, 720), (1280, 359), (4097, 1440), (2560, 2161)):
            with self.subTest(size=size), self.assertRaises(ValueError):
                launch.launch_game(size, fullscreen=True)
        self.resolve.assert_not_called()
        self.start.assert_not_called()

    def test_existing_process_even_without_window(self):
        for names in (["YuanShen.exe"], ["System", "YUANSHEN.EXE"]):
            self.names = iter(names)
            with self.assertRaisesRegex(RuntimeError, "已在运行"):
                launch.launch_game(launch.QHD, fullscreen=True)
        self.start.assert_not_called()

    def test_cannot_confirm_absence(self):
        self.names = iter([])
        with self.assertRaises(RuntimeError):
            launch.launch_game(launch.QHD, fullscreen=True)
        self.end_error = 5
        self.names = iter(["System"])
        with self.assertRaises(RuntimeError):
            launch.launch_game(launch.QHD, fullscreen=True)
        self.k.CreateToolhelp32Snapshot.return_value = c.c_void_p(-1).value
        with self.assertRaises(RuntimeError):
            launch.launch_game(launch.QHD, fullscreen=True)
        self.start.assert_not_called()

    def test_concurrent_panel(self):
        self.k.CreateMutexW.side_effect = lambda *_: c.set_last_error(183) or 9
        with self.assertRaisesRegex(RuntimeError, "另一面板"):
            launch.launch_game(launch.QHD, fullscreen=True)
        self.k.CloseHandle.assert_called_once_with(9)
        self.start.assert_not_called()

    def test_launch_error_and_redirect(self):
        self.start.side_effect = PermissionError(13, "denied")
        with self.assertRaisesRegex(RuntimeError, "启动失败"):
            launch.launch_game(launch.QHD, fullscreen=True)
        self.k.CloseHandle.assert_called_with(9)
        self.resolve.return_value = launch.GAME.with_name("other.exe")
        with self.assertRaisesRegex(RuntimeError, "安装路径"):
            launch.launch_game(launch.QHD, fullscreen=True)
        self.start.assert_called_once()
