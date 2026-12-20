"""The isolated workers must start from outside the source tree without PYTHONPATH."""
import json
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory
import unittest

from framekite.engines import lossless_core
from framekite.game import genshin_mfg
from framekite.video import browser_address


class EntryPointTests(unittest.TestCase):
    def invoke(self, module, *args, status=0):
        with TemporaryDirectory() as cwd:
            result = subprocess.run(
                [sys.executable, "-I", "-S", "-B", "-X", "utf8",
                 str(Path(module.__file__).resolve()), *args],
                cwd=cwd, stdin=subprocess.DEVNULL, capture_output=True,
                encoding="utf-8", timeout=10,
            )
        self.assertEqual(result.returncode, status, result.stderr)
        return result.stdout

    def test_controller_help_without_engine(self):
        self.assertIn("--check", self.invoke(genshin_mfg, "--help"))

    def test_address_worker_rejects_missing_window(self):
        self.assertEqual(self.invoke(browser_address, "0", "0", "chrome"), "")

    def test_lossless_worker_refuses_missing_session(self):
        # No session or probe argument. The adapter must not start its engine.
        result = self.invoke(lossless_core, status=1)
        self.assertEqual(json.loads(result)["type"], "error")


@unittest.skipUnless(sys.platform == "win32", "Windows launchers")
class WindowsLauncherTests(unittest.TestCase):
    def test_cmd_help_from_unrelated_directory(self):
        root = Path(__file__).resolve().parents[2]
        with TemporaryDirectory() as cwd:
            result = subprocess.run(
                [str(root / "FrameKite.cmd"), "--help"], cwd=cwd, stdin=subprocess.DEVNULL,
                capture_output=True, timeout=15, creationflags=subprocess.CREATE_NO_WINDOW,
            )
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn(b"--check", result.stdout)

    def test_installed_launcher_follows_the_folder_and_protects_other_exes(self):
        import shutil

        root = Path(__file__).resolve().parents[2]
        with TemporaryDirectory() as work:
            project = Path(work) / "source"
            (project / "scripts").mkdir(parents=True)
            shutil.copy2(root / "scripts/install_entry.py", project / "scripts/install_entry.py")
            (project / "FrameKite.pyw").write_text(
                "import sys\nfrom pathlib import Path\n"
                "assert sys.flags.isolated and sys.dont_write_bytecode\n"
                "Path(__file__).with_name('opened').write_text(sys.argv[1])\n",
                encoding="utf-8",
            )
            options = dict(cwd=work, capture_output=True, timeout=30,
                           creationflags=subprocess.CREATE_NO_WINDOW)
            command = [sys.executable, "-I", "-B", "-X", "utf8", project / "scripts/install_entry.py"]
            other = project / "FrameKite.exe"
            other.write_bytes(b"keep")
            self.assertNotEqual(subprocess.run(command, **options).returncode, 0)
            self.assertEqual(other.read_bytes(), b"keep")
            other.unlink()
            subprocess.run(command, check=True, **options)
            subprocess.run(command, check=True, **options)
            moved = project.rename(Path(work) / "移动后 FrameKite")
            subprocess.run([moved / "FrameKite.exe", "ok"], check=True, **options)
            self.assertEqual((moved / "opened").read_text(), "ok")

    def test_source_panel_self_test_from_unrelated_directory(self):
        from framekite import QT_DIR, ROOT

        if not (QT_DIR / "PySide6/QtWidgets.pyd").is_file():
            self.skipTest("Source Qt not installed")
        with TemporaryDirectory() as cwd:
            result = subprocess.run(
                [sys.executable, "-I", "-B", "-X", "utf8", ROOT / "FrameKite.pyw", "--self-test"],
                cwd=cwd, capture_output=True, timeout=45, creationflags=subprocess.CREATE_NO_WINDOW,
            )
        self.assertEqual(result.returncode, 0, result.stderr)
