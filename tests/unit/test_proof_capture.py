"""Simulate the 1.1.5 ShowProof handshake using only temporary synthetic rows."""
from pathlib import Path
import struct
import tempfile
import unittest
from unittest.mock import patch

from framekite.diagnostics import proof_capture as proof


def frame(dxgi, pixel, width=19, height=12):
    pitch = (width * len(pixel) + 255) & ~255
    row = (pixel * width).ljust(pitch, b"\x01")
    return struct.pack("<4I", width, height, dxgi, pitch) + row * height


class ProofTests(unittest.TestCase):
    def setUp(self):
        root = self.enterContext(tempfile.TemporaryDirectory(dir=proof.ROOT / ".local"))
        self.enterContext(patch.object(proof, "ROOT", Path(root)))
        self.capture = proof.ProofCapture()
        self.addCleanup(self.capture.close)

    def configure(self):
        engine = proof.ROOT / ".local" / "portable" / "Engine"
        engine.mkdir(parents=True, exist_ok=True)
        env = {"LF_SHOW_PROOF_AFTER": "1", "OTHER": "keep"}
        self.capture.configure(env)
        self.assertEqual(env["OTHER"], "keep")
        self.assertNotIn("LF_SHOW_PROOF_AFTER", env)
        self.assertTrue(env["LF_SHOW_PROOF"].isascii())
        self.raw = (engine / env["LF_SHOW_PROOF"]).resolve()
        self.go = self.raw.with_name(self.raw.name + ".go")
        self.assertEqual(self.raw.parent.parent, proof.ROOT / ".local")
        self.assertEqual(list(self.raw.parent.iterdir()), [])

    def finish(self, data):
        self.raw.write_bytes(data)
        self.go.unlink()
        result = self.capture.poll()
        self.assertFalse(self.raw.exists())
        self.assertIsNone(self.capture.poll())
        self.assertTrue(result.startswith(b"\xff\xd8"))
        return proof.QImage.fromData(result)

    def test_no_automatic_capture_and_no_partial_or_relabelled_frame(self):
        self.assertIsNone(self.capture.poll())
        with self.assertRaises(ValueError):
            self.capture.request("real")
        self.configure()
        with self.assertRaises(ValueError):
            self.capture.request("invalid")
        self.assertFalse(self.go.exists())
        self.capture.request("generated")
        self.raw.write_bytes(b"partial")
        self.assertIsNone(self.capture.poll())
        with self.assertRaises(ValueError):
            self.capture.request("real")
        self.assertEqual(self.go.read_bytes(), b"g")
        self.finish(frame(28, b"\x10\x20\x30\xff"))
        self.capture.request("real")
        self.assertEqual(self.go.read_bytes(), b"r")
        self.finish(frame(87, b"\x30\x20\x10\xff"))

    def test_self_test_can_read_native_pixels_after_mapping_and_file_are_closed(self):
        self.configure()
        self.capture.request("real")
        self.raw.write_bytes(frame(87,b"\x22\x55\x77\xff",width=2560))
        self.go.unlink()
        image = self.capture.poll(native=True)
        self.assertFalse(self.raw.exists())
        self.assertEqual(image.width(),2560)
        self.assertEqual(image.pixelColor(2559,8).getRgb()[:3],(0x77,0x55,0x22))

    def test_padded_dxgi_rows_and_hdr_to_sdr(self):
        self.configure()
        for dxgi, pixel, rgb in (
            (28, bytes((210, 40, 90, 0)), (210, 40, 90)),
            (87, bytes((90, 40, 210, 255)), (210, 40, 90)),
            (10, struct.pack("<4e", 0.5, 0.25, 0.0, 1.0), (188, 137, 0)),
            (24, struct.pack("<I", 0xC00003FF), (255, 0, 0)),
        ):
            with self.subTest(dxgi=dxgi):
                self.capture.request("real")
                image = self.finish(frame(dxgi, pixel))
                self.assertEqual((image.width(), image.height()), (19, 12))
                for actual, expected in zip(image.pixelColor(9, 10).getRgb(), rgb):
                    self.assertAlmostEqual(actual, expected, delta=3)

    def test_unicode_parent_and_1920_pixel_limit(self):
        with patch.object(proof, "ROOT", proof.ROOT / "原神 快照"):
            self.configure()
            self.capture.request("generated")
            image = self.finish(frame(28, b"\x90\x80\x70\xff", width=3840, height=120))
            self.assertEqual((image.width(), image.height()), (1920, 60))

    def test_invalid_frames_removed_before_retry(self):
        self.configure()
        for bad in (b"", struct.pack("<4I", 0, 1, 28, 256),
                    struct.pack("<4I", 0xffffffff, 1, 28, 256),
                    frame(99, bytes(4)), struct.pack("<4I", 1, 1, 28, 4) + bytes(4),
                    frame(28, bytes(4))[:-1], frame(28, bytes(4)) + b"x"):
            with self.subTest(header=bad[:16]):
                self.capture.request("generated")
                self.raw.write_bytes(bad)
                self.go.unlink()
                with self.assertRaises(ValueError):
                    self.capture.poll()
                self.assertFalse(self.raw.exists())
        self.capture.request("real")
        self.go.unlink()
        with self.assertRaises(OSError):
            self.capture.poll()
        self.capture.request("generated")
        self.finish(frame(28, bytes(4)))

    def test_close_only_cleans_this_worker_including_pending_files(self):
        self.configure()
        other = proof.ProofCapture()
        self.addCleanup(other.close)
        env = {}
        other.configure(env)
        other.request("real")
        other_raw = proof.ROOT / ".local" / "portable" / "Engine" / env["LF_SHOW_PROOF"]
        self.assertNotEqual(other_raw.resolve(), self.raw)
        self.capture.request("generated")
        self.raw.write_bytes(b"partial")
        self.capture.close()
        self.capture.close()
        self.assertFalse(self.raw.parent.exists())
        self.assertEqual(other_raw.with_name(other_raw.name + ".go").read_bytes(), b"r")

    def test_jpeg_failure_still_releases_and_removes_mapped_file(self):
        self.configure()
        self.capture.request("real")
        self.raw.write_bytes(frame(87, bytes(4)))
        self.go.unlink()
        with patch.object(proof.QBuffer, "open", return_value=False), self.assertRaises(OSError):
            self.capture.poll()
        self.assertFalse(self.raw.exists())


if __name__ == "__main__":
    unittest.main()
