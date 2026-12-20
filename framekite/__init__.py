"""Shared locations for the in-place Windows application and its workers."""
from pathlib import Path

PACKAGE = Path(__file__).resolve().parent
ROOT = PACKAGE.parent
LOCAL = ROOT / ".local"
ASSETS = PACKAGE / "assets"
MANIFEST = ASSETS / "engine-sha256.json"
SAMPLES = ASSETS / "samples"
