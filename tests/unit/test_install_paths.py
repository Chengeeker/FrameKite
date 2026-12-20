from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from framekite import ROOT, install_paths


class InstallPaths(unittest.TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.file = Path(tmp.name) / "paths.ini"

    def test_example_and_absent_file_give_the_same_defaults(self):
        self.assertEqual(install_paths.load_paths(self.file),
                         install_paths.load_paths(ROOT / "docs" / "paths.example.ini"))
        self.assertFalse(self.file.exists())

    def test_just_one_folder_and_no_interpolation(self):
        self.file.write_text("[paths]\ngame_dir = D:/游戏/100% 原神\n", encoding="utf-8-sig")
        game, ls = install_paths.load_paths(self.file)
        self.assertEqual(game, Path("D:/游戏/100% 原神/YuanShen.exe"))
        self.assertEqual(ls, install_paths.DEFAULT_LOSSLESS)

    def test_rejects_wrong_keys_relative_remote_and_device_paths(self):
        for line in ("game_dir = ../game", "game_dir = //server/share/game",
                     "game_dir = //?/C:/folder", "game_dir = C:/one/../other",
                     "game_exe = another.exe", "lossless_dir = ", "lossless_dir = C:/games:stream"):
            with self.subTest(line=line), self.assertRaises(ValueError):
                self.file.write_text("[paths]\n" + line, encoding="utf-8")
                install_paths.load_paths(self.file)

    def test_windows_paths_and_utf8(self):
        self.file.write_text("[paths]\n" + r"game_dir = X:\games\原神" + "\n" +
                             r"lossless_dir = G:\steamapps\common\Lossless Scaling", encoding="utf-8")
        self.assertEqual(install_paths.load_paths(self.file),
                         (Path("X:/games/原神/YuanShen.exe"), Path("G:/steamapps/common/Lossless Scaling")))
