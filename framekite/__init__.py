"""Shared locations for the in-place Windows application and its workers."""
from pathlib import Path

PACKAGE = Path(__file__).resolve().parent
PORTABLE = (PACKAGE.parent / "portable.json").is_file()
ROOT = PACKAGE.parent.parent if PORTABLE else PACKAGE.parent
LOCAL = ROOT / ".local"
QT_DIR = PACKAGE.parent / "qt" if PORTABLE else LOCAL / "qt"
ASSETS = PACKAGE / "assets"
MANIFEST = ASSETS / "engine-sha256.json"
SAMPLES = ASSETS / "samples"
