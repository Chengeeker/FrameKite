"""Advanced settings and the FPS-unlock module, with no game or real injection."""
import ctypes
import json
import os
from pathlib import Path
import re
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from framekite import advanced, frame_cap, game_tools
from framekite.advanced import ADVANCED_TAPS, FPS_DEFAULT, FPS_MAX, FPS_MIN, Advanced


class AdvancedStoreTests(unittest.TestCase):
    def setUp(self):
        self.temp = self.enterContext(TemporaryDirectory())
        self.path = Path(self.temp) / "advanced.json"

    def test_defaults_are_locked_and_off(self):
        store = Advanced(self.path)
        self.assertFalse(store.activated)
        self.assertFalse(store.framecap)
        self.assertFalse(store.direct_launch)
        self.assertEqual(store.fps_limit, FPS_DEFAULT)
        self.assertFalse(self.path.exists())

    def test_unlock_persists_for_later_sessions(self):
        Advanced(self.path).unlock()
        self.assertTrue(Advanced(self.path).activated)

    def test_framecap_requires_the_unlock(self):
        store = Advanced(self.path)
        with self.assertRaisesRegex(ValueError, "启用"):
            store.set_framecap(True)
        self.assertFalse(store.framecap)

    def test_direct_launch_is_independent_of_the_unlock(self):
        store = Advanced(self.path)
        store.set_direct_launch(True)
        self.assertTrue(store.direct_launch)
        self.assertFalse(store.activated)
        self.assertTrue(Advanced(self.path).direct_launch)

    def test_limit_range_is_enforced(self):
        store = Advanced(self.path)
        store.unlock()
        for bad in (FPS_MIN - 1, FPS_MAX + 1, 0, -1, 99999):
            with self.assertRaises(ValueError):
                store.set_framecap(True, bad)
        for good in (FPS_MIN, 60, 120, FPS_MAX):
            store.set_framecap(True, good)
            self.assertEqual(Advanced(self.path).fps_limit, good)

    def test_corrupt_file_falls_back_to_locked(self):
        self.path.write_text("{ nope", encoding="utf-8")
        store = Advanced(self.path)
        self.assertFalse(store.activated)
        self.assertTrue(store.warning)

    def test_hand_edited_file_cannot_grant_the_feature(self):
        self.path.write_text(json.dumps({
            "version": 1, "activated": False, "framecap": True,
            "fps_limit": 120, "direct_launch": False}), encoding="utf-8")
        store = Advanced(self.path)
        self.assertFalse(store.activated)
        self.assertFalse(store.framecap)

    def test_legacy_file_is_migrated_without_losing_choices(self):
        legacy = {"version": 1, "unlocked": True, "fps_unlock": True,
                  "fps_limit": 150, "direct_launch": True}
        self.path.write_text(json.dumps(legacy), encoding="utf-8")
        store = Advanced(self.path)
        self.assertEqual(store.warning, "")
        self.assertTrue(store.activated and store.framecap and store.direct_launch)
        self.assertEqual(store.fps_limit, 150)
        saved = json.loads(self.path.read_text(encoding="utf-8"))
        self.assertEqual({k: saved[k] for k in ("version", "activated", "framecap",
                                                "fps_limit", "direct_launch")},
                         {"version": 2, "activated": True, "framecap": True,
                          "fps_limit": 150, "direct_launch": True})
        self.assertFalse(set(saved) & {"unlocked", "fps_unlock"})
        self.assertFalse(saved["gametools"])
        self.assertFalse(game_tools.enabled(saved["tools"]))

    def test_legacy_hand_edit_still_cannot_grant_the_feature(self):
        self.path.write_text(json.dumps({
            "version": 1, "unlocked": False, "fps_unlock": True,
            "fps_limit": 120, "direct_launch": False}), encoding="utf-8")
        store = Advanced(self.path)
        self.assertFalse(store.activated or store.framecap)
        self.assertTrue(store.warning)
        self.assertEqual(json.loads(self.path.read_text(encoding="utf-8"))["unlocked"], False)

    def test_unknown_or_missing_keys_are_rejected(self):
        for payload in ({"version": 1, "activated": True},
                        {"version": 3, "activated": True, "framecap": False,
                         "fps_limit": 120, "direct_launch": False},
                        {"version": 2, "activated": True, "framecap": False,
                         "fps_limit": 120, "direct_launch": False, "gametools": False,
                         "tools": {}, "extra": 1}):
            self.path.write_text(json.dumps(payload), encoding="utf-8")
            self.assertFalse(Advanced(self.path).activated)

    def test_tap_count_is_seven(self):
        self.assertEqual(ADVANCED_TAPS, 7)


class SharedMemoryTests(unittest.TestCase):
    def test_request_round_trips_through_the_block(self):
        with frame_cap.Shared() as shared:
            shared.request(144)
            status, requested, applied = shared._read()
            self.assertEqual(status, 0)
            self.assertEqual(requested, 144)
            self.assertEqual(applied, 0)

    def test_request_rejects_out_of_range(self):
        with frame_cap.Shared() as shared:
            for bad in (FPS_MIN - 1, FPS_MAX + 1, 0):
                with self.assertRaises(ValueError):
                    shared.request(bad)

    def test_describe_maps_every_known_status(self):
        with frame_cap.Shared() as shared:
            for code in frame_cap.STATUS:
                ctypes.memmove(shared.view, code.to_bytes(4, "little", signed=True), 4)
                self.assertEqual(shared.describe(), frame_cap.STATUS[code])

    def test_close_is_idempotent(self):
        shared = frame_cap.Shared().open()
        shared.close()
        shared.close()
        self.assertIsNone(shared.view)


class InjectionGuardTests(unittest.TestCase):
    def test_status_map_matches_the_native_enum(self):
        """The C++ stub and this module must agree on every status code."""
        source = (Path(__file__).resolve().parents[2]
                  / "native" / "framecap" / "FrameCap.cpp").read_text(encoding="utf-8")
        pairs = dict(re.findall(r"(\w+) = (\d+),", source))
        expected = {"Idle": 0, "Ready": 1, "BadSection": 2, "BadPattern": 3,
                    "BadVariable": 4, "BadWrite": 5}
        self.assertEqual({k: int(v) for k, v in pairs.items() if k in expected}, expected)
        self.assertEqual(set(frame_cap.STATUS), set(expected.values()))

    def test_stub_targets_the_genshin_73_reader(self):
        """The signature must stay the one verified against Genshin 7.3.

        The pre-7.3 "mov ecx, 60 ; call" pattern still matches bytes in 7.3 but
        lands in metadata, so an accidental revert would look like a code change
        while silently breaking the feature.
        """
        source = (Path(__file__).resolve().parents[2]
                  / "native" / "framecap" / "FrameCap.cpp").read_text(encoding="utf-8")
        self.assertIn("0x66, 0x0F, 0x6E, 0x0D", source, "movd xmm1, [rip+disp] prefix")
        self.assertIn("0x0F, 0x57, 0xC0, 0x0F, 0x5B, 0xC9", source, "xorps / cvtdq2ps tail")
        # The length of movd decides where the variable sits.
        self.assertIn("MOVD_LENGTH = 8", source)
        self.assertNotIn("0xB9, 0x3C, 0x00, 0x00, 0x00, 0xE8", source,
                         "the pre-7.3 pattern must not be used again")

    def test_missing_stub_reports_a_clear_error(self):
        with patch.object(frame_cap, "STUB", Path("does-not-exist.dll")):
            with self.assertRaisesRegex(RuntimeError, "没有包含帧率组件"):
                frame_cap.inject(1, 120)

    def test_invalid_pid_or_limit_is_refused_before_any_handle(self):
        with patch.object(frame_cap, "STUB", Path(__file__)):
            for pid in (0, -1, "1234", None):
                with self.assertRaises(ValueError):
                    frame_cap.inject(pid, 120)
            for fps in (0, FPS_MIN - 1, FPS_MAX + 1):
                with self.assertRaises(ValueError):
                    frame_cap.inject(1234, fps)

    def test_process_open_failure_closes_the_block(self):
        with patch.object(frame_cap, "STUB", Path(__file__)), \
             patch.object(frame_cap.kernel, "OpenProcess", return_value=None):
            with self.assertRaisesRegex(RuntimeError, "无法打开游戏进程"):
                frame_cap.inject(1234, 120)
