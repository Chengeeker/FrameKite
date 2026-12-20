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
