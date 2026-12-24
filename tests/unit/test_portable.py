"""Portable setup tests use small, synthetic files. No network or external tools."""
import hashlib
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch
from urllib.request import Request
from zipfile import ZipFile

from framekite import components as setup, install_paths


class ComponentTests(unittest.TestCase):
    def setUp(self):
        self.base = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        self.offline = self.base / "组件 原包"
        self.offline.mkdir()
        self.local = self.base / ".local"
        self.zip = self.offline / "sample.zip"
        with ZipFile(self.zip, "w") as bundle:
            # The experimental release wraps everything in one top-level folder.
            bundle.writestr("Magpie-Experimental-x64/", b"")
            bundle.writestr("Magpie-Experimental-x64/Magpie.exe", b"not an executable")
            bundle.writestr("Magpie-Experimental-x64/effects/example.txt", b"sample")
        self.metadata = dict(file=self.zip.name, url="https://example.invalid/sample.zip",
                             size=self.zip.stat().st_size, sha256=setup.digest(self.zip))
        self.enterContext(patch.dict(setup.FILES, magpie=self.metadata))
        self.network = self.enterContext(patch.object(setup, "build_opener", side_effect=AssertionError))
        self.progress = []

    def prepare(self, cancelled=lambda: False):
        setup.install("scale", lambda *args: self.progress.append(args),
                      cancelled, local=self.local, offline=self.offline)

    def test_offline_install_and_existing_directory_protection(self):
        self.prepare()
        destination = self.local / setup.COMPONENTS["scale"].directory
        exe = destination / "portable/Magpie.exe"
        self.assertEqual(exe.read_bytes(), b"not an executable")
        self.assertEqual((destination / self.zip.name).read_bytes(), self.zip.read_bytes())
        self.assertEqual(self.progress[-1][1], self.metadata["size"])
        exe.write_bytes(b"changed by user")
        with self.assertRaises(FileExistsError):
            self.prepare()
        self.assertEqual(exe.read_bytes(), b"changed by user")
        self.network.assert_not_called()

    def test_cancel_before_or_after_unpack_has_no_partial_install(self):
        for condition in [lambda: True, lambda: any(p[0].startswith("正在完成") for p in self.progress)]:
            with self.assertRaises(setup.Cancelled):
                self.prepare(condition)
            self.assertEqual(list(self.local.iterdir()), [])

    def test_corrupt_or_oversized_download_never_unpacked(self):
        for data in (b"?" * self.metadata["size"], b"extra" + self.zip.read_bytes(), b""):
            self.zip.write_bytes(data)
            with patch.object(setup, "_expand", side_effect=AssertionError):
                with self.assertRaises(ValueError):
                    self.prepare()
            self.assertEqual(list(self.local.iterdir()), [])

    def test_no_overwrite_if_second_window_finishes_first(self):
        source = self.base / "staging"
        target = self.base / "existing"
        source.mkdir()
        target.mkdir()
        with self.assertRaises(FileExistsError):
            setup._publish(source, target, lambda: False)
        self.assertTrue(source.exists())
        self.assertTrue(target.exists())

    def test_retry_for_transient_file_lock(self):
        source = self.base / "stage"
        with patch.object(Path, "rename", side_effect=[PermissionError(), None]) as move, \
                patch.object(setup.time, "sleep"):
            setup._publish(source, self.base / "result", lambda: False)
        self.assertEqual(move.call_count, 2)

    def test_rejects_unsafe_archive_names(self):
        for path in ("../elsewhere", r"..\x", "/outside", "C:other", "NUL.txt", "foo:bar"):
            with self.subTest(path=path), tempfile.TemporaryDirectory(dir=self.base) as root:
                with ZipFile(self.zip, "w") as bundle:
                    bundle.writestr(path, b"test")
                with self.assertRaises(ValueError):
                    setup.extract_zip(self.zip, Path(root) / "out")

    def test_rejects_archive_without_the_pinned_top_level_folder(self):
        with ZipFile(self.zip, "w") as bundle:
            bundle.writestr("Magpie.exe", b"test")
        with tempfile.TemporaryDirectory(dir=self.base) as root, self.assertRaises(ValueError):
            setup.extract_zip(self.zip, Path(root) / "out", root="Magpie-Experimental-x64")
        with ZipFile(self.zip, "w") as bundle:
            bundle.writestr("Other/../Magpie.exe", b"test")
        with tempfile.TemporaryDirectory(dir=self.base) as root, self.assertRaises(ValueError):
            setup.extract_zip(self.zip, Path(root) / "out", root="Magpie-Experimental-x64")

    def test_tree_hash_covers_relative_paths_and_additional_files(self):
        path = self.offline / "sample.zip"
        check = hashlib.sha256(b"sample.zip\0" + hashlib.sha256(path.read_bytes()).digest()).hexdigest()
        setup.check_tree(self.offline, check)
        path.rename(self.offline / "other.zip")
        with self.assertRaises(ValueError):
            setup.check_tree(self.offline, check)

    def test_tls_and_fixed_release_destinations(self):
        req = Request("https://github.com/example")
        guard = setup._Redirects()
        for url in ["http://github.com/file", "https://github.com.evil.test/file",
                    "https://user@github.com/file", "https://github.com:8080/file"]:
            with self.assertRaises(ValueError):
                guard.redirect_request(req, None, 302, "", {}, url)
        allowed = "https://release-assets.githubusercontent.com/test"
        self.assertEqual(guard.redirect_request(req, None, 302, "", {}, allowed).full_url, allowed)

    def test_sources_are_complete_and_pinned(self):
        self.assertEqual(set(setup.FILES), {k for group in setup.COMPONENTS.values() for k in group.files})
        for info in setup.FILES.values():
            self.assertTrue(info["url"].startswith("https://"))
            self.assertEqual(info["file"], Path(info["file"]).name)
            self.assertGreater(info["size"], 0)
            self.assertRegex(info["sha256"], r"^[0-9a-f]{64}$")


class PortablePaths(unittest.TestCase):
    def test_choose_app_and_reject_stale_edits(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp).resolve()
            prefs = root / ".local/paths.ini"
            old = install_paths.load_paths(prefs)
            game = root / "游戏 50%/YuanShen.exe"
            game.parent.mkdir()
            game.touch()
            other = root / "LosslessScaling.exe"
            other.touch()
            install_paths.save_paths(game, other, old, prefs)
            self.assertEqual(install_paths.load_paths(prefs), (game, other.parent))
            with self.assertRaises(ValueError):
                install_paths.save_paths(old[0], other, old, prefs)
            self.assertEqual(install_paths.load_paths(prefs), (game, other.parent))

    def test_does_not_save_another_program(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp).resolve()
            prefs = root / "paths.ini"
            old = install_paths.load_paths(prefs)
            other = root / "not-the-game.exe"
            other.touch()
            with self.assertRaises(ValueError):
                install_paths.save_paths(other, old[1] / "LosslessScaling.exe", old, prefs)
            self.assertFalse(prefs.exists())
