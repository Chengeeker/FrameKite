"""One requested Super Motion 1.1.5 presenter frame, before its counter and banner."""
import mmap
import os
from pathlib import Path
import struct
import sys
import tempfile

ROOT = Path(__file__).resolve().parent
QT = str(ROOT / ".local" / "qt")
if QT not in sys.path:
    sys.path.insert(0, QT)

from PySide6.QtCore import QBuffer, QIODevice, Qt
from PySide6.QtGui import QColorSpace, QImage


# Engine/lf_counter.inl, ShowProof: four UINT32s followed by D3D12 padded rows.
_HEADER = struct.Struct("<4I")
_FORMATS = {
    # DXGI format -> bytes per pixel, Qt memory layout, color encoding
    28: (4, QImage.Format.Format_RGBX8888, None),
    87: (4, QImage.Format.Format_RGB32, None),
    10: (8, QImage.Format.Format_RGBX16FPx4, QColorSpace.NamedColorSpace.SRgbLinear),
    24: (4, QImage.Format.Format_BGR30, QColorSpace.NamedColorSpace.Bt2100Pq),
}


def _read_frame(path: Path, *, native=False) -> bytes | QImage:
    with path.open("rb") as file:
        head = file.read(_HEADER.size)
        if len(head) != _HEADER.size:
            raise ValueError("快照文件头不完整。")
        width, height, dxgi, pitch = _HEADER.unpack(head)
        if dxgi not in _FORMATS:
            raise ValueError(f"快照像素格式不支持，DXGI {dxgi}。")
        bpp, layout, encoding = _FORMATS[dxgi]
        if not (1 <= width <= 16384 and 1 <= height <= 16384):
            raise ValueError("快照尺寸异常。")
        padded = (width * bpp + 255) & ~255
        if pitch != padded or os.fstat(file.fileno()).st_size != _HEADER.size + pitch * height:
            raise ValueError("快照行跨度或数据长度异常。")

        # Qt reads padded rows directly. Keep the mapping alive until encoding finishes.
        with mmap.mmap(file.fileno(), 0, access=mmap.ACCESS_READ) as source, \
                memoryview(source)[_HEADER.size:] as pixels:
            image = QImage(pixels, width, height, pitch, layout)
            try:
                if width > 1920 and not native:
                    image = image.scaledToWidth(1920, Qt.TransformationMode.SmoothTransformation)
                if encoding:
                    # Preview scRGB / HDR10 as SDR. Bright highlights may clip in JPEG.
                    image.setColorSpace(encoding)
                    image = image.convertedToColorSpace(QColorSpace.NamedColorSpace.SRgb,
                                                        QImage.Format.Format_RGB888)
                if native:
                    # Only the self-hosted scaling check requests an uncompressed
                    # raster. Detach from the mapping before closing the file.
                    return image.copy()
                output = QBuffer()
                if not output.open(QIODevice.OpenModeFlag.WriteOnly) or not image.save(output, "JPEG", 90):
                    raise OSError("无法把输出帧转换为 JPEG。")
                return bytes(output.data())
            finally:
                del image  # Release the borrowed pixels before unmapping, even on failure.


class ProofCapture:
    """A single worker owns each directory. Call close after the worker exits."""

    def __init__(self):
        self._folder = None
        self._pending = False

    def configure(self, env: dict):
        if self._folder is not None:
            raise ValueError("已配置输出帧快照。")
        local = ROOT / ".local"
        local.mkdir(exist_ok=True)
        self._folder = Path(tempfile.mkdtemp(prefix="proof-", dir=local))
        self._raw = self._folder / "frame.raw"
        self._go = self._folder / "frame.raw.go"
        self._temp = self._folder / "request.tmp"
        name = str(self._raw)
        # ShowProof uses GetEnvironmentVariableA and MAX_PATH. The child starts
        # in .local/portable/Engine, so a relative path omits any Unicode parents.
        if not name.isascii() or len(name) + len(".go") >= 260:
            name = os.path.relpath(self._raw, local / "portable" / "Engine")
        env["LF_SHOW_PROOF"] = name
        env.pop("LF_SHOW_PROOF_AFTER", None)

    def request(self, kind: str):
        if self._folder is None or kind not in ("generated", "real"):
            raise ValueError("快照未初始化或帧类型无效。")
        if self._pending:
            raise ValueError("上一帧快照仍在等待引擎。")
        # A newly visible empty .go would be taken for a real-frame request.
        self._temp.write_bytes(b"g" if kind == "generated" else b"r")
        self._temp.rename(self._go)
        self._pending = True

    def poll(self, *, native=False) -> bytes | QImage | None:
        if not self._pending:
            return None
        try:
            self._go.stat()
        except FileNotFoundError:
            pass
        else:
            return None
        # The engine removes .go after closing the raw output file.
        self._pending = False
        try:
            return _read_frame(self._raw, native=native)
        finally:
            self._raw.unlink(missing_ok=True)

    def close(self):
        if self._folder is None:
            return
        for path in (self._go, self._temp, self._raw):
            path.unlink(missing_ok=True)
        self._folder.rmdir()
        self._folder = None
        self._pending = False
