import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from framekite.game.profiles import AUTO, DEFAULTS, DRIVER, EXTERNAL, ProfileStore, driver_mode, validate


class ProfileTests(unittest.TestCase):
    def setUp(self):
        directory = self.enterContext(TemporaryDirectory())
        self.path = Path(directory) / "local" / "profiles.json"
        self.single = Path(directory) / "export.json"
        self.store = ProfileStore(self.path)

    def test_defaults_and_validation(self):
        self.assertFalse(self.path.exists())
        self.assertEqual(self.store.current, DEFAULTS)
        self.assertTrue(all(type(x) is int for x in DEFAULTS.values()))
        self.assertEqual(validate({"flow": 10})["counter"], 1)
        for invalid in (None, [], {"generator": 1}, {"hwnd": 1}, {"source": 0},
                        {"scale_mode": 0}, {"scale_mode": 5}, {"scale_mode": True},
                        {"scale_enabled": 2}, {"scale_enabled": False},
                        {"scale_enabled":1, "multiplier":2, "fg_backend":DRIVER},
                        {"sr_mode": 5}, {"sr_mode": -2}, {"sr_mode": True}, {"sr_mode": 1.0},
                        {"sr_mode": 7}, {"sr_mode": 3, "source": 0}, {"fg_enabled": 2},
                        {"sr_mode": 1, "fg_backend": DRIVER, "multiplier": 2},
                        {"fg_backend": 4}, {"fg_backend": True}, {"fg_backend": -1},
                        {"fg_backend": 2, "multiplier": 3},
                        {"multiplier": 1}, {"multiplier": 7}, {"queue": 5}, {"queue": -1},
                        {"msm_tri": 2}, {"msm_tri": True}, {"smooth": 1},
                        {"flow": 9}, {"flow": 101}, {"sharpness": -1},
                        {"adaptive": 2}, {"adaptive": True}, {"match_refresh": -1},
                        {"match_refresh": False}, {"target_fps": 29}, {"target_fps": 1001},
                        {"target_fps": 60.0}, {"target_fps": "240"}, {"ratio": 20},
                        {"counter": True}, {"fixed_beat": 1.0}, {"still": "1"},
                        {"counter_pos": -1}, {"counter_pos": 4}, {"nv_overlay": 2},
                        {"first_pacing":-1}, {"first_pacing":3}, {"turn_only":2},
                        {"first_pacing":True}, {"turn_only":True},
                        {"nv_overlay": True}, {"SM_NVOVERLAY": "1"}):
            with self.subTest(invalid=invalid), self.assertRaises(ValueError):
                validate(invalid)

    def test_legacy_fixed_profiles_load_and_import_without_changing_saved_values(self):
        legacy = {"multiplier": 3, "screen_limit": 1, "flow": 80, "queue": 2,
                  "low_latency": 0, "fixed_beat": 1, "still": 1, "hud_ai": 1,
                  "sharpness": 20, "counter": 0}
        expected = dict(legacy, scale_mode=1, scale_enabled=0, adaptive=0, target_fps=240, match_refresh=0, guard=0,
                        nv_overlay=0, counter_pos=0, msm_tri=0, fg_enabled=1, fg_backend=1,
                        first_pacing=2, turn_only=0)
        self.path.parent.mkdir()
        raw = json.dumps({"version": 1, "active": "旧版", "profiles": {"旧版": legacy}})
        self.path.write_text(raw, encoding="utf-8")
        store = ProfileStore(self.path)
        self.assertFalse(store.warning)
        self.assertEqual(store.current, expected)
        self.assertEqual(self.path.read_text(encoding="utf-8"), raw)
        self.single.write_text(json.dumps({"version": 1, "name": "导入", "settings": legacy}),
                               encoding="utf-8")
        store.import_file(self.single)
        self.assertEqual(store.active, "导入")
        self.assertEqual(ProfileStore(self.path).current, expected)

    def test_scale_is_independent_and_preserved_on_export(self):
        for mode in (1,2,3,4):
            values = validate(dict(multiplier=2, scale_enabled=1,scale_mode=mode))
            self.assertFalse(driver_mode(values))
            self.assertTrue(driver_mode(dict(values,scale_enabled=0)))
            self.store.save(dict(values,fg_enabled=0))
            self.assertEqual(ProfileStore(self.path).current,dict(values,fg_enabled=0))
            self.store.export_file(self.single)
            self.assertEqual(json.loads(self.single.read_text(encoding="utf-8"))["settings"],
                             dict(values,fg_enabled=0))

    def test_removed_field_is_read_only_compatibility_for_all_profiles_and_exports(self):
        self.assertNotIn("sr_mode", DEFAULTS)
        expected = dict(DEFAULTS, multiplier=3, queue=4, guard=1, hud_ai=1, target_fps=180)
        old = {str(i): dict(expected, sr_mode=i) for i in (-1, 0, 1, 2, 3, 4, 6)}
        raw = json.dumps(dict(version=1, active="3", profiles=old))
        self.path.parent.mkdir()
        self.path.write_text(raw, encoding="utf-8")
        store = ProfileStore(self.path)
        self.assertFalse(store.warning)
        self.assertEqual(store.active, "3")
        self.assertEqual(store.profiles, {name: expected for name in old})
        self.assertEqual(self.path.read_text(encoding="utf-8"), raw)
        store.export_file(self.single)
        self.assertEqual(json.loads(self.single.read_bytes())["settings"], expected)
        self.single.write_text(json.dumps(dict(version=1, name="旧版", settings=old["6"])), encoding="utf-8")
        store.import_file(self.single)
        self.assertEqual(store.current, expected)
        self.assertNotIn("sr_mode", self.path.read_text(encoding="utf-8"))

    def test_legacy_fixed_two_keeps_external_route_after_migration(self):
        for mode in (0, 1, 2, 3, 4, 6):
            legacy = dict(DEFAULTS, multiplier=2, sr_mode=mode, guard=1)
            self.assertFalse(driver_mode(legacy))
            self.store.save(legacy)
            migrated = ProfileStore(self.path).current
            self.assertEqual(migrated, dict(DEFAULTS, multiplier=2, fg_backend=EXTERNAL, guard=1))
            self.assertFalse(driver_mode(migrated))
            self.assertEqual(validate(migrated), migrated)
            self.assertEqual(legacy["sr_mode"], mode)
            self.assertEqual(legacy["fg_backend"], AUTO)
        self.assertEqual(validate(dict(multiplier=2, sr_mode=3))["fg_backend"], EXTERNAL)

    def test_existing_backend_preferences_are_preserved_for_other_routes(self):
        for backend in (AUTO, DRIVER, EXTERNAL):
            expected = dict(DEFAULTS, multiplier=2, fg_backend=backend)
            self.assertEqual(validate(dict(expected, sr_mode=-1)), expected)
            self.assertEqual(driver_mode(expected), backend != EXTERNAL)
        for overrides in (dict(adaptive=1), dict(fg_enabled=0), dict(fg_backend=EXTERNAL)):
            expected = dict(DEFAULTS, multiplier=2, **overrides)
            self.assertEqual(validate(dict(expected, sr_mode=3)), expected)
            self.assertFalse(driver_mode(expected))

    def test_adaptive_round_trip_retains_inactive_controls(self):
        for follow in (0, 1):
            with self.subTest(match_refresh=follow):
                settings = dict(DEFAULTS, adaptive=1, match_refresh=follow, target_fps=165,
                                multiplier=2, screen_limit=1)
                self.store.save(settings)
                self.assertEqual(ProfileStore(self.path).current, settings)
                self.store.export_file(self.single)
                self.store.save(DEFAULTS)
                self.store.import_file(self.single)
                self.assertEqual(self.store.current, settings)

    def test_lifecycle_and_restart(self):
        store = self.store
        store.save({"multiplier": 6, "hud_ai": 1, "sharpness": 100})
        copy = store.current
        copy["multiplier"] = 2
        self.assertEqual(store.current["multiplier"], 6)
        store.create("  低延迟  ", copy)
        self.assertEqual(store.active, "低延迟")
        copy["multiplier"] = 3
        self.assertEqual(store.current["multiplier"], 2)
        store.rename("游戏配置")
        reloaded = ProfileStore(self.path)
        self.assertEqual(reloaded.active, "游戏配置")
        self.assertEqual(reloaded.profiles, store.profiles)
        reloaded.select("默认配置")
        self.assertEqual(ProfileStore(self.path).active, "默认配置")
        reloaded.delete()
        self.assertEqual(ProfileStore(self.path).active, "游戏配置")
        with self.assertRaises(ValueError):
            reloaded.delete()

    def test_bad_name_or_conflict_does_not_replace(self):
        self.store.create("Desktop", DEFAULTS)
        saved = self.path.read_bytes()
        for invalid in ("", "  ", "bad\nname", "x/y", "x" * 33, "desktop", None):
            with self.subTest(invalid=invalid), self.assertRaises(ValueError):
                self.store.create(invalid, DEFAULTS)
        with self.assertRaises(ValueError):
            self.store.rename("默认配置")
        with self.assertRaises(ValueError):
            self.store.select("不存在")
        self.assertEqual(self.path.read_bytes(), saved)

    def test_import_adds_a_copy_without_clobbering(self):
        name = "测" * 32
        self.store.create(name, {"multiplier": 5})
        self.store.export_file(self.single)
        self.store.save(DEFAULTS)
        for number in (2, 3):
            self.store.import_file(self.single)
            self.assertTrue(self.store.active.endswith(f" ({number})"))
            self.assertEqual(len(self.store.active), 32)
            self.assertEqual(self.store.current["multiplier"], 5)
        self.assertEqual(self.store.profiles[name], DEFAULTS)
        with self.assertRaises(ValueError):
            self.store.export_file(self.path)

    def test_bad_import_does_not_change_profiles(self):
        self.store.save(DEFAULTS)
        saved = self.path.read_bytes()
        for item in ({"version": 1, "name": "unsafe", "settings": {"capture_api": 0}},
                     {"version": 1, "name": "raw", "settings": {"adaptive": 240}},
                     {"version": 1, "name": "bad", "settings": {"target_fps": 0}},
                     {"version": 3, "name": "future", "settings": DEFAULTS},
                     {"version": 1, "name": "extra", "settings": DEFAULTS, "cmd": "oops"}):
            self.single.write_text(json.dumps(item), encoding="utf-8")
            with self.assertRaises(ValueError):
                self.store.import_file(self.single)
        self.assertEqual(self.path.read_bytes(), saved)
        self.assertEqual(list(self.store.profiles), ["默认配置"])

    def test_unreadable_or_unknown_store_is_preserved(self):
        self.path.parent.mkdir()
        for raw in (b"{", b"\xff", b'{"version": 2}', b'{"version": 1, "version": 1}',
                    b'{"version":1,"active":"a","profiles":{"a":{"queue":9}}}',
                    b'{"version":1,"active":"a","profiles":{"a":{},"A":{}}}'):
            self.path.write_bytes(raw)
            store = ProfileStore(self.path)
            self.assertTrue(store.warning)
            self.assertEqual(store.current, DEFAULTS)
            with self.assertRaises(ValueError):
                store.save(DEFAULTS)
            self.assertEqual(self.path.read_bytes(), raw)

    def test_atomic_failure_preserves_file_and_memory(self):
        self.store.save({"queue": 2})
        saved = self.path.read_bytes()
        with patch("framekite.game.profiles.os.replace", side_effect=PermissionError("test")), self.assertRaises(OSError):
            self.store.create("new", DEFAULTS)
        self.assertEqual(self.path.read_bytes(), saved)
        self.assertEqual(self.store.active, "默认配置")
        self.assertEqual(self.store.current["queue"], 2)
        self.assertEqual(list(self.path.parent.iterdir()), [self.path])

    def test_stale_window_cannot_overwrite_newer_settings(self):
        second = ProfileStore(self.path)
        self.store.save({"queue": 2})
        with self.assertRaises(ValueError):
            second.save(DEFAULTS)
        self.assertEqual(ProfileStore(self.path).current["queue"], 2)

    def test_recovery_retains_bytes_and_reenables_saving(self):
        self.path.parent.mkdir()
        bad = b'{"version": 2, "future": "keep"}'
        self.path.write_bytes(bad)
        locked = ProfileStore(self.path)
        self.assertTrue(locked.can_recover)
        backup = locked.recover()
        self.assertEqual(backup.read_bytes(), bad)
        self.assertEqual(backup.parent, self.path.parent)
        self.assertFalse(locked.can_recover)
        self.assertFalse(ProfileStore(self.path).warning)
        locked.save({"multiplier": 6})
        self.assertEqual(ProfileStore(self.path).current["multiplier"], 6)
        with self.assertRaises(ValueError):
            locked.recover()

    def test_recovery_refuses_changed_file_and_failed_backup(self):
        self.path.parent.mkdir()
        self.path.write_bytes(b'bad')
        locked = ProfileStore(self.path)
        with patch("framekite.game.profiles._stage", side_effect=PermissionError), self.assertRaises(OSError):
            locked.recover()
        self.assertTrue(locked.can_recover)
        self.assertEqual(self.path.read_bytes(), b'bad')
        self.path.write_bytes(b'new')
        with self.assertRaises(ValueError):
            locked.recover()
        self.assertEqual(self.path.read_bytes(), b'new')


if __name__ == "__main__":
    unittest.main()
