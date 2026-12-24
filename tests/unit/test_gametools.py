"""Game tools settings, native layout pinning and injection plumbing.

No game process is touched. The native DLL is verified by reading the C++ header
and by the CI build; these tests pin the Python side to the same layout.
"""
import ctypes
import re
import struct
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

from framekite import game_tools, frame_cap
from framekite.game import session
from framekite.game.profiles import DEFAULTS

ROOT = Path(__file__).resolve().parents[2]
NATIVE = ROOT / "native" / "gametools"


class LayoutTests(unittest.TestCase):
    def test_struct_size_matches_native_build(self):
        # Measured with MSVC x64 for the same Config.h.
        self.assertEqual(ctypes.sizeof(game_tools.ModConfig), 208)

    def test_key_offsets_match_the_cpp_header_order(self):
        header = (NATIVE / "Config" / "Config.h").read_text(encoding="utf-8-sig")
        body = header[header.index("struct ModConfig"):header.index("};", header.index("struct ModConfig"))]
        fields = re.findall(r"^\s{4}(bool|int|float|char)\s+(\w+)(?:\[(\d+)\])?\s*(?:=|;)", body, re.M)
        self.assertEqual(len(fields), len(game_tools._LAYOUT))
        for (kind, name, size), (py_name, fmt) in zip(fields, game_tools._LAYOUT):
            self.assertEqual(name, py_name)
            self.assertEqual({"bool": "?", "int": "i", "float": "f", "char": "64s"}[(kind)],
                             "64s" if kind == "char" else fmt)
        # spot-check offsets against the MSVC layout printed during development
        layout = game_tools.layout()
        self.assertEqual(layout["selected_fps"][0], 4)
        self.assertEqual(layout["custom_title_text"][0], 62)
        self.assertEqual(layout["enable_paimon_follow"][0], 204)

    @staticmethod
    def _code_only(text):
        text = re.sub(r"/\*.*?\*/", "", text, flags=re.S)
        return "\n".join(line.split("//", 1)[0] for line in text.splitlines())

    def test_cpp_uses_same_magic_and_shared_name(self):
        source = (NATIVE / "Core" / "FrameKiteEntry.cpp").read_text(encoding="utf-8")
        code = self._code_only(source)
        self.assertIn("0x31474B46", code)
        self.assertIn('L"Local\\\\FrameKite.GameTools.v1"', code)
        self.assertIn("Config::Apply(settings, sizeof(ModConfig))", code)
        # No network, file log or process termination may come back.
        for banned in ("InternetOpen", "WinHttp", "TerminateProcess", "fufu.skin", "heartbeat.log", "AllocConsole"):
            self.assertNotIn(banned, code)

    def test_no_network_or_file_io_in_vendored_native_code(self):
        for path in NATIVE.rglob("*.cpp"):
            if "MinHook" in path.parts:
                continue
            code = self._code_only(path.read_text(encoding="utf-8-sig", errors="replace"))
            for banned in ("InternetOpen", "InternetReadFile", "WinHttpOpen", "TerminateProcess",
                           "WritePrivateProfileString", "GetPrivateProfileInt", "fufu.skin"):
                self.assertNotIn(banned, code, f"{path.relative_to(NATIVE)} contains {banned}")

    def test_defaults_are_inert(self):
        values = game_tools.validate({})
        self.assertFalse(game_tools.enabled(values))
        self.assertEqual(game_tools.summary(values), "仅基础设置")
        self.assertEqual(len(game_tools.pack(values)), 208)

    def test_validation_rejects_bad_values(self):
        for bad in ({"fps_override": 1}, {"target_fps": 500}, {"fov_value": 999.0},
                    {"free_cam_key": 300}, {"rainbow_color": 9}, {"unknown": True},
                    {"custom_title_text": ""}, {"custom_title_text": "x" * 40}):
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                game_tools.validate(bad)

    def test_pack_round_trips_every_flag(self):
        values = game_tools.validate({"fps_override": True, "target_fps": 144, "fov_override": True,
                                      "fov_value": 90.0, "anti_censor": True, "hide_uid": True,
                                      "free_cam": True, "custom_title": True, "custom_title_text": "测试标题",
                                      "rainbow_mode": 1, "rainbow_color": 3, "low_render_scale": True,
                                      "render_scale": 0.5, "resin_107012": False})
        raw = game_tools.pack(values)
        view = game_tools.ModConfig.from_buffer_copy(raw)
        self.assertTrue(view.enable_fps_override)
        self.assertEqual(view.selected_fps, 144)
        self.assertTrue(view.enable_fov_override)
        self.assertEqual(view.fov_value, 90.0)
        self.assertTrue(view.enable_anti_censor)
        self.assertTrue(view.hide_uid)
        self.assertTrue(view.enable_free_cam)
        self.assertEqual(view.custom_title_text.rstrip(b"\\0").decode("utf-8"), "测试标题")
        self.assertEqual(view.rainbow_damage_mode, 1)
        self.assertEqual(view.rainbow_fixed_color_idx, 3)
        self.assertFalse(view.use_resin_107012)
        self.assertFalse(view.enable_vsync_override)  # inert default
        self.assertFalse(view.debug_console)
        self.assertFalse(view.dump_offsets)


class InjectionTests(unittest.TestCase):
    def test_session_publishes_settings_then_loads_dll(self):
        packed = game_tools.pack({"anti_censor": True})
        job = session.Session(DEFAULTS, (1, 1234), gametools=packed)
        with patch.object(frame_cap, "load") as load:
            job._apply_gametools(1234)
            event = job.events.get_nowait()
            job.tools_block.close()
        self.assertEqual(event, {"type": "gametools_applied"})
        pid, module = load.call_args.args
        self.assertEqual(pid, 1234)
        self.assertEqual(module.name, "FrameKiteGameTools.dll")

    def test_mapping_header_and_payload_match_native_contract(self):
        packed = game_tools.pack({"fov_override": True, "fov_value": 75.0})
        job = session.Session(DEFAULTS, (1, 1234), gametools=packed)
        with patch.object(frame_cap, "load"):
            job._apply_gametools(1234)
            magic, size = struct.unpack("<II", ctypes.string_at(job.tools_block.view, 8))
            payload = ctypes.string_at(job.tools_block.view + 8, size)
            job.tools_block.close()
        self.assertEqual(magic, 0x31474B46)
        self.assertEqual(size, 208)
        self.assertEqual(payload, packed)

    def test_loader_failure_is_reported_without_crashing_session(self):
        packed = game_tools.pack({"anti_censor": True})
        job = session.Session(DEFAULTS, (1, 1234), gametools=packed)
        with patch.object(frame_cap, "load", side_effect=RuntimeError("无法打开游戏进程")):
            job._apply_gametools(1234)
            event = job.events.get_nowait()
            job.tools_block.close()
        self.assertEqual(event["type"], "gametools_failed")
        self.assertIn("无法打开游戏进程", event["message"])

    def test_disabled_tools_are_not_injected(self):
        job = session.Session(DEFAULTS, (1, 1234))
        with patch.object(frame_cap, "load") as load:
            self.assertIsNone(job.gametools)
            load.assert_not_called()

    def test_invalid_pid_refused_before_opening_process(self):
        with patch.object(frame_cap.kernel, "OpenProcess") as open_process:
            for bad in (0, -1, "1", None):
                with self.assertRaises(ValueError):
                    frame_cap.load(bad, Path("x.dll"))
        open_process.assert_not_called()

    def test_frame_cap_inject_still_uses_the_frame_cap_module(self):
        shared = Mock()
        with patch.object(frame_cap, "Shared") as shared_cls, patch.object(frame_cap, "load") as load, \
             patch.object(frame_cap, "available", return_value=True):
            shared_cls.return_value.open.return_value = shared
            result = frame_cap.inject(1234, 120)
        self.assertIs(result, shared)
        self.assertEqual(load.call_args.args[0], 1234)
        self.assertEqual(load.call_args.args[1], frame_cap.STUB)
        self.assertEqual(shared.request.call_args_list[0].args, (120,))
        self.assertEqual(shared.request.call_args_list[-1].args, (120,))


if __name__ == "__main__":
    unittest.main()
