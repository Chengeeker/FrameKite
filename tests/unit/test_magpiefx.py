"""Offline unit tests for the in-process MagpieFX wrapper and vendored shaders."""
import unittest
from unittest.mock import Mock, patch

from framekite import magpiefx


class MagpieFxCatalogTests(unittest.TestCase):
    def test_all_vendored_effects_and_assets_exist(self):
        self.assertGreaterEqual(len(magpiefx.EFFECTS), 7)
        for spec in magpiefx.EFFECTS:
            with self.subTest(effect=spec.id):
                path = magpiefx.effect_path(spec.id)
                self.assertTrue(path.is_file(), f"missing {path}")
                self.assertIn(spec.group, ("quality", "balanced", "fast"))
        # NIS external lookup tables and include must be vendored alongside NIS.hlsl
        nis_dir = magpiefx.EFFECTS_DIR / "NIS"
        for name in ("NIS.hlsl", "NIS_Scaler.hlsli", "Coef_Scale.dds", "Coef_USM.dds"):
            self.assertTrue((nis_dir / name).is_file(), f"missing NIS/{name}")

    def test_unknown_effect_raises(self):
        with self.assertRaises(ValueError):
            magpiefx.effect_path("does_not_exist")

    def test_available_checks_runtime_dll(self):
        missing = magpiefx.RUNTIME_DLL.with_name("__missing__.dll")
        with patch.object(magpiefx, "RUNTIME_DLL", missing):
            self.assertFalse(magpiefx.available())


class MagpieFxSessionTests(unittest.TestCase):
    def _mock_dll(self):
        dll = Mock()
        dll.MagpieFxCreate.return_value = 0x1234
        dll.MagpieFxCompile.return_value = 0
        dll.MagpieFxResize.return_value = 0
        dll.MagpieFxSetParam.return_value = 0
        dll.MagpieFxRun.return_value = 0
        dll.MagpieFxReadback.return_value = 0
        dll.MagpieFxError.return_value = b""
        dll.MagpieFxParamCount.return_value = 1
        dll.MagpieFxParamName.return_value = b"sharpness"
        dll.MagpieFxParamDefault.return_value = 0.5
        return dll

    def test_session_lifecycle_and_params(self):
        dll = self._mock_dll()
        with magpiefx.FxSession(0xDEAD, "nis", dll=dll) as fx:
            self.assertEqual(fx.params(), [("sharpness", 0.5)])
            fx.set_param("sharpness", 0.75)
            fx.resize(160, 90, 320, 180)
            fx.run(b"\x00" * (160 * 90 * 4))
            data = fx.readback(16)
            self.assertEqual(len(data), 16)
        dll.MagpieFxDestroy.assert_called_once_with(0x1234)

    def test_compile_failure_destroys_handle(self):
        dll = self._mock_dll()
        dll.MagpieFxCompile.return_value = 3
        dll.MagpieFxError.return_value = b"syntax error"
        with self.assertRaisesRegex(RuntimeError, "syntax error"):
            magpiefx.FxSession(0xDEAD, "bilinear", dll=dll)
        dll.MagpieFxDestroy.assert_called_once_with(0x1234)

    def test_invalid_device_or_size_rejected(self):
        dll = self._mock_dll()
        with self.assertRaises(ValueError):
            magpiefx.FxSession(0, "bilinear", dll=dll)
        with magpiefx.FxSession(0xDEAD, "bilinear", dll=dll) as fx:
            with self.assertRaises(ValueError):
                fx.resize(0, 90, 320, 180)


if __name__ == "__main__":
    unittest.main()
