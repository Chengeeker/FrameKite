"""Simulated DRS only. No driver DLL, GPU, game or real profile writes."""
import ctypes as c
from dataclasses import FrozenInstanceError
import unittest
from unittest.mock import patch

from framekite.game import driver_drs as drs


NAME = "Yuan Shen 原神"
SID = 0xB0D384C0
OTHER = 0xB0CC0875


class FakeDRS:
    """Only the target setting in the selected application can be staged."""
    def __init__(self):
        self.stored = {OTHER: 2}
        self.inherited = None
        self.profile = 123
        self.application = "yuanshen.exe"
        self.profile_name = NAME
        self.fail = {}
        self.calls = []
        self.updates = []
        self.sessions = self.destroyed = self.saves = 0
        self.ignore_change = self.ignore_save = False
        self.kind = 0

    def __call__(self, key, types, *args):
        self.calls.append(key)
        if key in self.fail:
            return self.fail[key]
        if key in (0x0150E828, 0xD22BDD7E):
            return 0
        if key == 0x0694D52E:
            self.sessions += 1
            args[0]._obj.value = self.sessions
            return 0
        session, *params = args
        assert session.value == self.sessions
        if key == 0xDAD9CFF8:
            self.destroyed += 1
        elif key == 0x375DBD6B:
            self.pending = self.stored.copy()
        elif key == 0xEEE566B2:
            path, profile, app = params
            assert path.lower().endswith("yuanshen.exe")
            profile._obj.value = self.profile
            app._obj.name, app._obj.predefined = self.application, 1
        elif key in (0xDA8466A0, 0x617BFF9F):
            params[0]._obj.value = 100 if key == 0xDA8466A0 else 101
        elif key == 0xFCBC7E14:
            if not self.ignore_save:
                self.stored = self.pending.copy()
            self.saves += 1
        else:
            assert params[0].value == self.profile == 123
            if key == 0x61CD6FD6:
                info = params[1]._obj
                info.name, info.predefined, info.apps = self.profile_name, 1, 2
            elif key == 0xEA99498D:
                assert len(params)==4 and params[3]._obj.value==0
                assert params[1] in (SID, OTHER)
                row = params[2]._obj
                row.id, row.kind = params[1], self.kind
                if row.id in self.pending:
                    row.current.dword = self.pending[row.id]
                elif self.inherited:
                    row.location, row.predefined, row.current.dword = self.inherited
                else:
                    return -160
            elif key == 0x8A2CF5F5:
                assert params[2:]==[0,0]
                row = params[1]._obj
                assert row.id == SID and row.kind == 0 and row.version == (12320 | 65536)
                self.updates.append(row.current.dword)
                if not self.ignore_change:
                    self.pending[SID] = row.current.dword
            elif key == 0xD20D29DF:
                assert params[1] == SID
                self.updates.append(None)
                del self.pending[SID]
            else:
                raise AssertionError(f"Unexpected API {key:#x}")
        return 0


class DriverTests(unittest.TestCase):
    def setUp(self):
        self.api = FakeDRS()
        self.enterContext(patch.object(drs, "_api", return_value=self.api))

    def tearDown(self):
        self.assertEqual(self.api.destroyed, self.api.sessions)
        self.assertEqual(self.api.stored[OTHER], 2)

    def test_layout_and_missing_setting(self):
        self.assertEqual((c.sizeof(drs._Application), c.sizeof(drs._Profile), c.sizeof(drs._Setting)),
                         (12296, 4116, 12320))
        self.assertEqual((drs._Setting.id.offset, drs._Setting.current.offset), (4100, 8220))
        state = drs.read()
        self.assertEqual(state, drs.State(NAME, None, False))
        self.assertFalse(state.enabled)
        with self.assertRaises(FrozenInstanceError):
            state.local = True
        self.assertEqual(drs.set_local(state, None), state)
        self.assertEqual(self.api.saves, 0)
        self.assertFalse(self.api.updates)

    def test_local_override_and_fresh_readback(self):
        self.api.stored[SID] = 0
        before = drs.read()
        self.assertEqual(before, drs.State(NAME, 0, True))
        result = drs.set_local(before, 1)
        self.assertEqual(self.api.sessions, 3)
        self.assertEqual(result, drs.State(NAME, 1, True))
        self.assertTrue(result.enabled)
        self.assertEqual(drs.set_local(result, 1), result)
        self.assertEqual(drs.set_local(result, before.value), before)
        self.assertEqual(self.api.updates, [1, 0])
        self.assertEqual(self.api.saves, 2)

    def test_dx11_mask_absent_explicit_and_inherited_are_read_only(self):
        try:
            for mask in (None, 0, 1, 2, 3, 4, 5, 6, 7):
                with self.subTest(mask=mask):
                    if mask is None:
                        self.api.stored.pop(OTHER)
                    else:
                        self.api.stored[OTHER] = mask
                    if mask is None or mask & 2:
                        self.assertIsNone(drs.require_dx11())
                    else:
                        with self.assertRaisesRegex(RuntimeError, "DX11.*NVIDIA App"):
                            drs.require_dx11()
                    self.assertEqual(self.api.stored.get(OTHER), mask)
            self.api.stored.pop(OTHER)
            self.api.inherited = (1, 0, 5)
            with self.assertRaisesRegex(RuntimeError, "DX11"):
                drs.require_dx11()
            self.assertFalse(self.api.updates)
            self.assertEqual(self.api.saves, 0)
        finally:
            self.api.stored[OTHER] = 2

    def test_remove_only_this_dword_and_reveal_predefined_or_inherited_setting(self):
        for inherited in (None, (0, 1, 0), (1, 0, 1), (2, 1, 0), (3, 1, 1)):
            with self.subTest(inherited=inherited):
                self.api.inherited = inherited
                before = drs.read()
                self.assertFalse(before.local)
                self.assertEqual(before.value, inherited[2] if inherited else None)
                changed = drs.set_local(before, 0 if before.enabled else 1)
                self.assertTrue(changed.local)
                self.assertEqual(drs.set_local(changed, None), before)
                self.assertEqual(self.api.stored, {OTHER: 2})

    def test_stale_profile_value_or_provenance_cannot_be_overwritten(self):
        self.api.stored[SID] = 1
        for expected in (drs.State("Other", 1, True), drs.State(NAME, 0, True),
                         drs.State(NAME, 1, False)):
            with self.assertRaisesRegex(RuntimeError, "已变化"):
                drs.set_local(expected, 0)
        self.assertFalse(self.api.updates)
        self.assertEqual(self.api.saves, 0)

    def test_no_global_or_wrong_application_fallback(self):
        for handle in (None, 100, 101, c.c_void_p(-1).value):
            self.api.profile = handle
            with self.assertRaises(RuntimeError):
                drs.set_local(drs.State(NAME, None, False), 1)
        self.api.profile = 123
        self.api.application = "genshinimpact.exe"
        with self.assertRaises(RuntimeError):
            drs.read()
        self.api.fail = {0xEEE566B2: -166}
        with self.assertRaisesRegex(RuntimeError, "没有现成"):
            drs.read()
        self.assertFalse(self.api.updates)

    def test_malformed_or_unknown_values_do_not_replace_a_user_override(self):
        baseline = drs.read()
        for value in (True, 2, -1, "1"):
            with self.assertRaises(ValueError):
                drs.set_local(baseline, value)
        self.api.stored[SID] = 0xFF
        with self.assertRaisesRegex(RuntimeError, "未知"):
            drs.set_local(drs.read(), 1)
        self.api.kind = 1
        with self.assertRaisesRegex(RuntimeError, "类型"):
            drs.read()
        self.assertFalse(self.api.updates)

    def test_access_denied_and_save_failure_do_not_claim_success(self):
        before = drs.read()
        for endpoint, code in ((0xEA99498D, -175), (0x8A2CF5F5, -137), (0xFCBC7E14, -175)):
            self.api.fail = {endpoint: code}
            with self.assertRaisesRegex(RuntimeError, "权限不足"):
                drs.set_local(before, 1)
            self.assertNotIn(SID, self.api.stored)
        self.assertEqual(self.api.saves, 0)

    def test_rejected_stage_and_failed_readback(self):
        before = drs.read()
        self.api.ignore_change = True
        with self.assertRaisesRegex(RuntimeError, "取消保存"):
            drs.set_local(before, 1)
        self.assertEqual(self.api.saves, 0)
        self.api.ignore_change, self.api.ignore_save = False, True
        with self.assertRaisesRegex(RuntimeError, "读回"):
            drs.set_local(before, 1)
        self.assertEqual(self.api.saves, 1)


if __name__ == "__main__":
    unittest.main()
