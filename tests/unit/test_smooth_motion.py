"""Temporary recovery journals and simulated driver state. No game or NVAPI calls."""
from dataclasses import asdict
import json
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

from framekite.game.driver_drs import State
from framekite.game import smooth_motion as sm


PROFILE = "Yuan Shen 原神"
DEFAULT = State(PROFILE, None, False)
ON = State(PROFILE, 1, True)
OFF = State(PROFILE, 0, True)


class SmoothMotionTests(unittest.TestCase):
    def setUp(self):
        folder = self.enterContext(TemporaryDirectory())
        self.path = Path(folder) / "test" / "smooth-motion.json"
        self.enterContext(patch.object(sm, "JOURNAL", self.path))
        self.current = self.inherited = DEFAULT
        self.drs = SimpleNamespace(State=State, read=Mock(side_effect=lambda: self.current),
                                   set_local=Mock(side_effect=self.apply), require_dx11=Mock())
        self.enterContext(patch.object(sm, "drs", self.drs))
        self.idle = Mock()
        self.enterContext(patch.dict(sys.modules, {"framekite.game.game_launch": SimpleNamespace(_check_idle=self.idle)}))

    def record(self):
        return json.loads(self.path.read_text("utf-8"))

    def apply(self, expected, value):
        # Every change, including rollback, needs a durable prior record.
        self.assertTrue(self.record()["pending"])
        self.assertEqual(expected, self.current)
        self.current = self.inherited if value is None else State(PROFILE, value, True)
        return self.current

    def test_startup_checks_do_not_create_or_change_preferences(self):
        sm.Preference(True)
        sm.Preference(False)
        self.assertIn("没有", sm.recover())
        self.drs.read.assert_not_called()
        sm.check_external(123)
        self.assertFalse(self.path.exists())
        self.drs.set_local.assert_not_called()
        self.idle.assert_not_called()

    def test_matching_state_never_writes_or_restores_driver(self):
        for state in (DEFAULT, OFF, ON, State(PROFILE, 1, False)):
            with self.subTest(state=state):
                self.current = state
                pref = sm.Preference(state.enabled)
                pref.prepare()
                pref.started(123)
                pref.close()
                self.assertEqual(self.current, state)
                self.assertIn("没有", sm.recover())
        self.drs.set_local.assert_not_called()

    def test_enabled_before_launch_blocks_old_pid_even_if_user_disables_later(self):
        self.current = ON
        pref = sm.Preference(True)
        pref.prepare()
        self.assertFalse(self.path.exists())
        pref.started(123)
        data = self.record()
        self.assertEqual(data["before"], asdict(ON))
        self.assertEqual((data["pid"], data["applied"], data["pending"]), (123, 1, False))
        self.current = OFF
        pref.close()
        self.assertIn("没有", sm.recover())
        self.assertEqual(self.current, OFF)
        with self.assertRaisesRegex(RuntimeError, "重启"):
            sm.check_external(123)
        sm.check_external(456)
        self.drs.set_local.assert_not_called()

    def test_temporary_enable_restores_inheritance_but_old_pid_remains_blocked(self):
        pref = sm.Preference(True)
        pref.prepare()
        self.assertEqual(self.current, ON)
        data = self.record()
        self.assertEqual(data["before"], asdict(DEFAULT))
        self.assertEqual((data["pid"], data["applied"], data["pending"]), (0, 1, True))
        pref.started(123)
        self.assertEqual(self.record()["pid"], 123)
        with self.assertRaises(RuntimeError):
            sm.check_external(456)
        pref.close()
        pref.close()
        self.assertEqual(self.current, DEFAULT)
        self.assertFalse(self.record()["pending"])
        self.assertEqual(self.drs.set_local.call_count, 2)
        self.drs.set_local.assert_called_with(ON, None)
        with self.assertRaisesRegex(RuntimeError, "重启"):
            sm.check_external(123)
        sm.check_external(456)

    def test_temporary_enable_preserves_explicit_off_on_rollback_before_launch(self):
        self.current = OFF
        pref = sm.Preference(True)
        pref.prepare()
        pref.close()  # Launch failed before any PID was assigned.
        self.drs.set_local.assert_called_with(ON, 0)
        self.assertEqual(self.current, OFF)
        sm.check_external(123)

    def test_external_launch_suspends_inherited_on_without_writing_a_global_default(self):
        self.current = self.inherited = State(PROFILE, 1, False)
        with self.assertRaisesRegex(RuntimeError, "叠加"):
            sm.check_external(123)
        pref = sm.Preference(False)
        pref.prepare()
        pref.started(456)
        self.assertEqual(self.current, OFF)
        sm.check_external(456)
        pref.close()
        self.drs.set_local.assert_called_with(OFF, None)
        self.drs.require_dx11.assert_not_called()
        self.assertEqual(self.current, self.inherited)

    def test_recovery_after_crash_waits_for_idle_and_runs_once(self):
        lost = sm.Preference(True)
        lost.prepare()
        lost.started(123)
        raw = self.path.read_bytes()
        with self.assertRaisesRegex(RuntimeError, "尚未恢复"):
            sm.Preference(False).prepare()
        self.idle.side_effect = RuntimeError("原神已在运行")
        with self.assertRaisesRegex(RuntimeError, "已在运行"):
            sm.recover()
        self.assertEqual(self.path.read_bytes(), raw)
        self.assertEqual(self.current, ON)
        self.idle.side_effect = None
        self.assertIn("已恢复", sm.recover())
        self.assertEqual(self.current, DEFAULT)
        self.assertIn("没有", sm.recover())
        self.assertEqual(self.drs.set_local.call_count, 2)

    def test_user_edit_or_profile_change_wins_over_automatic_and_manual_recovery(self):
        pref = sm.Preference(True)
        pref.prepare()
        raw = self.path.read_bytes()
        for state in (OFF, State(PROFILE, 1, False), State("Other", 1, True)):
            self.current = state
            for restore in (pref.close, sm.recover):
                with self.subTest(state=state, restore=restore), self.assertRaisesRegex(RuntimeError, "其他程序"):
                    restore()
                self.assertEqual(self.current, state)
                self.assertEqual(self.path.read_bytes(), raw)
        self.current = DEFAULT  # Already restored elsewhere. Clear only the journal.
        sm.recover()
        self.assertFalse(self.record()["pending"])
        self.drs.set_local.assert_called_once_with(DEFAULT, 1)

    def test_dx11_idle_or_backup_failure_prevents_writes(self):
        pref = sm.Preference(True)
        self.drs.require_dx11.side_effect = RuntimeError("未允许 DX11")
        with self.assertRaisesRegex(RuntimeError, "DX11"):
            pref.prepare()
        self.drs.require_dx11.side_effect = None
        self.idle.side_effect = RuntimeError("已在运行")
        with self.assertRaisesRegex(RuntimeError, "已在运行"):
            pref.prepare()
        self.idle.side_effect = None
        with patch.object(sm, "_write", side_effect=PermissionError), self.assertRaises(PermissionError):
            pref.prepare()
        pref.close()
        self.drs.set_local.assert_not_called()
        self.assertFalse(self.path.exists())

    def test_write_failed_before_commit_does_not_trigger_a_second_driver_write(self):
        pref = sm.Preference(True)
        self.drs.set_local.side_effect = RuntimeError("权限不足")
        with self.assertRaisesRegex(RuntimeError, "权限不足"):
            pref.prepare()
        self.assertTrue(self.record()["pending"])
        pref.close()
        self.assertFalse(self.record()["pending"])
        self.drs.set_local.assert_called_once_with(DEFAULT, 1)

    def test_error_after_commit_and_failed_rollback_keep_a_retryable_journal(self):
        def commit_then_fail(expected, value):
            self.apply(expected, value)
            raise RuntimeError("读回失败")

        pref = sm.Preference(True)
        self.drs.set_local.side_effect = commit_then_fail
        with self.assertRaisesRegex(RuntimeError, "读回失败"):
            pref.prepare()
        self.assertEqual(self.current, ON)
        self.drs.set_local.side_effect = RuntimeError("权限不足")
        with self.assertRaisesRegex(RuntimeError, "权限不足"):
            pref.close()
        self.assertTrue(self.record()["pending"])
        self.drs.set_local.side_effect = self.apply
        sm.recover()
        self.assertEqual(self.current, DEFAULT)
        self.assertFalse(self.record()["pending"])

    def test_unknown_driver_value_or_corrupt_backup_is_never_overwritten(self):
        self.current = State(PROFILE, 9, True)
        for check in (sm.Preference(True).prepare, lambda: sm.check_external(123)):
            with self.assertRaisesRegex(RuntimeError, "未知"):
                check()
        self.drs.read.reset_mock()
        self.path.parent.mkdir()
        for payload in (b"{", b'{"version":1,"version":1}',
                        json.dumps(dict(version=1, before=asdict(DEFAULT), pending=1,
                                        pid=123, applied=1)).encode()):
            self.path.write_bytes(payload)
            for check in (sm.recover, sm.Preference(True).prepare, lambda: sm.check_external(123)):
                with self.assertRaisesRegex(RuntimeError, "备份"):
                    check()
            self.assertEqual(self.path.read_bytes(), payload)
        self.drs.read.assert_not_called()
        self.drs.set_local.assert_not_called()


if __name__ == "__main__":
    unittest.main()
