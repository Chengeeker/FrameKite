"""Game-side tools derived from FufuLauncher's UnlockerIsland plugin.

This module owns the *controller* side of the optional in-game feature pack:
the settings the user can change, their validation, and the binary layout the
native DLL reads. It never touches a game process by itself; Session performs
the injection with frame_cap's loader after the user opted in on the advanced
page.

The native side is `native/gametools`, a modified copy of
FufuLauncher.UnlockerIsland (AGPL-3.0). The original plugin read a config.ini
from its own folder, opened a console, polled two remote endpoints, wrote a
heartbeat log and could terminate the game on a remote verdict. This
integration removes all of that: settings travel in a read-only shared
mapping created by this process, and the DLL only installs in-process hooks.
"""
import ctypes
import struct

# Layout of the native ModConfig. Field order and types mirror
# native/gametools/Config/Config.h exactly; tests/unit/test_gametools.py pins
# the offsets against the C++ header and against a real MSVC build.
_LAYOUT = (
    ("debug_console", "?"), ("enable_vsync_override", "?"), ("enable_fps_override", "?"),
    ("enable_fps_clamp", "?"), ("selected_fps", "i"), ("enable_fov_override", "?"),
    ("fov_value", "f"), ("disable_camera_smooth", "?"), ("disable_camera_blend", "?"),
    ("disable_camera_collision", "?"), ("enable_camera_distance", "?"),
    ("camera_max_distance", "f"), ("enable_camera_offset", "?"), ("camera_offset_key", "i"),
    ("camera_offset_x", "f"), ("camera_offset_z", "f"), ("camera_offset_y", "f"),
    ("camera_height_transition_speed", "f"), ("use_touch_screen", "?"),
    ("hide_quest_banner", "?"), ("hide_uid", "?"),
    ("use_resin_000106", "?"), ("use_resin_000201", "?"), ("use_resin_107009", "?"),
    ("use_resin_107012", "?"), ("use_resin_220007", "?"),
    ("disable_show_damage_text", "?"), ("disable_event_camera_move", "?"),
    ("disable_fog", "?"), ("disable_character_fade", "?"), ("enable_anti_censor", "?"),
    ("enable_custom_title", "?"), ("custom_title_text", "64s"),
    ("enable_redirect_craft_override", "?"), ("enable_domain_map", "?"),
    ("enable_remove_team_anim", "?"), ("toggle_key", "i"), ("craft_key", "i"),
    ("dump_offsets", "?"), ("enable_fov_limit_check", "?"), ("hide_main_ui", "?"),
    ("hide_profile_uid", "?"), ("hide_profile_birthday", "?"), ("use_system_cursor", "?"),
    ("hide_grass", "?"), ("hide_grass_indiscriminate", "?"), ("enable_clock_speedup", "?"),
    ("enable_auto_cook", "?"), ("enable_auto_expedition", "?"), ("auto_cook_key", "i"),
    ("auto_expedition_key", "i"), ("enable_rainbow_damage", "?"),
    ("rainbow_damage_mode", "i"), ("rainbow_fixed_color_idx", "i"),
    ("disable_underwater_mask", "?"), ("enable_low_render_scale", "?"),
    ("render_scale_value", "f"), ("enable_free_cam", "?"), ("free_cam_key", "i"),
    ("free_cam_lock_key", "i"), ("free_cam_move_speed", "f"), ("free_cam_sprint_mult", "f"),
    ("free_cam_mouse_sensitivity", "f"), ("enable_paimon_follow", "?"),
)


class ModConfig(ctypes.LittleEndianStructure):
    _pack_ = 8
    _fields_ = [(name, ctypes.c_bool if fmt == "?" else
                 ctypes.c_char * 64 if fmt == "64s" else
                 ctypes.c_int if fmt == "i" else
                 ctypes.c_float if fmt == "f" else ctypes.c_ubyte)
                for name, fmt in _LAYOUT]


def layout():
    """Return {field: (offset, kind)} for documentation, tests and serializers."""
    result = {}
    for name, fmt in _LAYOUT:
        result[name] = (getattr(ModConfig, name).offset, fmt)
    return result


# Field values are validated by `GameTools`. Keep every feature opt-in: the
# defaults below are what the upstream plugin shipped disabled.
DEFAULTS = {
    "vsync_override": False,
    "fps_override": False,
    "fps_clamp": False,
    "target_fps": 60,
    "fov_override": False,
    "fov_value": 45.0,
    "fov_limit_check": True,
    "camera_smooth": False,
    "camera_blend": False,
    "camera_collision": False,
    "camera_distance": False,
    "camera_max_distance": 12.0,
    "camera_offset": False,
    "camera_offset_key": 0x24,
    "camera_offset_x": 0.0,
    "camera_offset_y": 0.0,
    "camera_offset_z": 0.0,
    "camera_height_speed": 8.0,
    "touch_screen": False,
    "hide_quest_banner": False,
    "hide_uid": False,
    "resin_000106": True,
    "resin_000201": True,
    "resin_107009": True,
    "resin_107012": True,
    "resin_220007": True,
    "hide_damage_text": False,
    "disable_event_camera": False,
    "disable_fog": False,
    "disable_character_fade": False,
    "anti_censor": False,
    "custom_title": False,
    "custom_title_text": "原神",
    "redirect_craft": False,
    "domain_map": False,
    "remove_team_anim": False,
    "toggle_key": 0x24,
    "craft_key": 0,
    "hide_main_ui": False,
    "hide_profile_uid": False,
    "hide_profile_birthday": False,
    "system_cursor": False,
    "hide_grass": False,
    "hide_grass_all": False,
    "clock_speedup": False,
    "auto_cook": False,
    "auto_expedition": False,
    "auto_cook_key": 0x79,
    "auto_expedition_key": 0x78,
    "rainbow_damage": False,
    "rainbow_mode": 0,
    "rainbow_color": 0,
    "underwater_mask": False,
    "low_render_scale": False,
    "render_scale": 1.0,
    "free_cam": False,
    "free_cam_key": 0x2D,
    "free_cam_lock_key": 0x2E,
    "free_cam_speed": 8.0,
    "free_cam_sprint": 3.0,
    "free_cam_sensitivity": 0.12,
    "paimon_follow": False,
}

# Fields that may be changed while the game is already running: the upstream
# hooks read them on every frame, so the UI can mark them as live.
LIVE = {
    "vsync_override", "fps_override", "fps_clamp", "target_fps", "fov_override", "fov_value",
    "camera_smooth", "camera_blend", "camera_collision", "camera_distance", "camera_max_distance",
    "camera_offset", "camera_offset_x", "camera_offset_y", "camera_offset_z", "camera_height_speed",
    "touch_screen", "hide_quest_banner", "hide_uid", "resin_000106", "resin_000201",
    "resin_107009", "resin_107012", "resin_220007", "hide_damage_text", "disable_event_camera",
    "disable_fog", "disable_character_fade", "custom_title", "custom_title_text",
    "redirect_craft", "domain_map", "remove_team_anim", "hide_main_ui", "hide_profile_uid",
    "hide_profile_birthday", "system_cursor", "hide_grass", "hide_grass_all", "clock_speedup",
    "auto_cook", "auto_expedition", "rainbow_damage", "rainbow_mode", "rainbow_color",
    "underwater_mask", "low_render_scale", "render_scale", "free_cam", "free_cam_key",
    "free_cam_lock_key", "free_cam_speed", "free_cam_sprint", "free_cam_sensitivity",
    "paimon_follow",
}

_INT_RANGES = {
    "target_fps": (30, 480), "camera_offset_key": (0, 255), "toggle_key": (0, 255),
    "craft_key": (0, 255), "auto_cook_key": (0, 255), "auto_expedition_key": (0, 255),
    "free_cam_key": (0, 255), "free_cam_lock_key": (0, 255),
    "rainbow_mode": (0, 1), "rainbow_color": (0, 7),
}
_FLOAT_RANGES = {
    "fov_value": (20.0, 160.0), "camera_max_distance": (6.0, 100.0),
    "camera_offset_x": (-5.0, 5.0), "camera_offset_y": (-5.0, 5.0), "camera_offset_z": (-5.0, 5.0),
    "camera_height_speed": (0.1, 30.0), "render_scale": (0.01, 3.0),
    "free_cam_speed": (0.5, 60.0), "free_cam_sprint": (1.0, 10.0),
    "free_cam_sensitivity": (0.01, 2.0),
}


def validate(values):
    """Return a complete, type-checked settings dict or raise ValueError."""
    if not isinstance(values, dict) or values.keys() - DEFAULTS.keys():
        raise ValueError("游戏工具设置包含不支持的选项。")
    result = {**DEFAULTS, **values}
    for key, value in result.items():
        default = DEFAULTS[key]
        if isinstance(default, bool):
            if type(value) is not bool:
                raise ValueError(f"{key} 必须是布尔值。")
        elif isinstance(default, int):
            if type(value) is not int or not _INT_RANGES[key][0] <= value <= _INT_RANGES[key][1]:
                raise ValueError(f"{key} 的值超出范围。")
        elif isinstance(default, float):
            if type(value) not in (int, float) or not _FLOAT_RANGES[key][0] <= value <= _FLOAT_RANGES[key][1]:
                raise ValueError(f"{key} 的值超出范围。")
        elif key == "custom_title_text":
            if not isinstance(value, str) or not 1 <= len(value.strip()) <= 31 or any(ord(ch) < 32 for ch in value):
                raise ValueError("窗口标题必须是 1 到 31 个可显示字符。")
    return result


def enabled(values):
    """Whether any game tool differs from the inert defaults."""
    values = validate(values)
    return any(key != "custom_title_text" and values[key] != default
               for key, default in DEFAULTS.items())


def pack(values):
    """Serialize settings into the exact byte layout the native DLL reads."""
    values = validate(values)
    raw = ModConfig()
    mapping = {
        "debug_console": False,
        "enable_vsync_override": values["vsync_override"],
        "enable_fps_override": values["fps_override"],
        "enable_fps_clamp": values["fps_clamp"],
        "selected_fps": values["target_fps"],
        "enable_fov_override": values["fov_override"],
        "fov_value": values["fov_value"],
        "disable_camera_smooth": values["camera_smooth"],
        "disable_camera_blend": values["camera_blend"],
        "disable_camera_collision": values["camera_collision"],
        "enable_camera_distance": values["camera_distance"],
        "camera_max_distance": values["camera_max_distance"],
        "enable_camera_offset": values["camera_offset"],
        "camera_offset_key": values["camera_offset_key"],
        "camera_offset_x": values["camera_offset_x"],
        "camera_offset_z": values["camera_offset_z"],
        "camera_offset_y": values["camera_offset_y"],
        "camera_height_transition_speed": values["camera_height_speed"],
        "use_touch_screen": values["touch_screen"],
        "hide_quest_banner": values["hide_quest_banner"],
        "hide_uid": values["hide_uid"],
        "use_resin_000106": values["resin_000106"],
        "use_resin_000201": values["resin_000201"],
        "use_resin_107009": values["resin_107009"],
        "use_resin_107012": values["resin_107012"],
        "use_resin_220007": values["resin_220007"],
        "disable_show_damage_text": values["hide_damage_text"],
        "disable_event_camera_move": values["disable_event_camera"],
        "disable_fog": values["disable_fog"],
        "disable_character_fade": values["disable_character_fade"],
        "enable_anti_censor": values["anti_censor"],
        "enable_custom_title": values["custom_title"],
        "custom_title_text": values["custom_title_text"].encode("utf-8")[:63],
        "enable_redirect_craft_override": values["redirect_craft"],
        "enable_domain_map": values["domain_map"],
        "enable_remove_team_anim": values["remove_team_anim"],
        "toggle_key": values["toggle_key"],
        "craft_key": values["craft_key"],
        "dump_offsets": False,
        "enable_fov_limit_check": values["fov_limit_check"],
        "hide_main_ui": values["hide_main_ui"],
        "hide_profile_uid": values["hide_profile_uid"],
        "hide_profile_birthday": values["hide_profile_birthday"],
        "use_system_cursor": values["system_cursor"],
        "hide_grass": values["hide_grass"],
        "hide_grass_indiscriminate": values["hide_grass_all"],
        "enable_clock_speedup": values["clock_speedup"],
        "enable_auto_cook": values["auto_cook"],
        "enable_auto_expedition": values["auto_expedition"],
        "auto_cook_key": values["auto_cook_key"],
        "auto_expedition_key": values["auto_expedition_key"],
        "enable_rainbow_damage": values["rainbow_damage"],
        "rainbow_damage_mode": values["rainbow_mode"],
        "rainbow_fixed_color_idx": values["rainbow_color"],
        "disable_underwater_mask": values["underwater_mask"],
        "enable_low_render_scale": values["low_render_scale"],
        "render_scale_value": values["render_scale"],
        "enable_free_cam": values["free_cam"],
        "free_cam_key": values["free_cam_key"],
        "free_cam_lock_key": values["free_cam_lock_key"],
        "free_cam_move_speed": values["free_cam_speed"],
        "free_cam_sprint_mult": values["free_cam_sprint"],
        "free_cam_mouse_sensitivity": values["free_cam_sensitivity"],
        "enable_paimon_follow": values["paimon_follow"],
    }
    for field, value in mapping.items():
        setattr(raw, field, value)
    return bytes(raw)


def summary(values):
    """Human-readable count of enabled categories, for status lines."""
    values = validate(values)
    parts = []
    if values["fps_override"]:
        parts.append(f"帧率 {values['target_fps']}")
    if values["fov_override"]:
        parts.append("视场角")
    camera = [k for k in ("camera_smooth", "camera_blend", "camera_collision", "camera_distance",
                          "camera_offset", "free_cam") if values[k]]
    if camera:
        parts.append("相机")
    visual = [k for k in ("hide_quest_banner", "hide_uid", "hide_damage_text", "disable_event_camera",
                          "disable_fog", "disable_character_fade", "anti_censor", "hide_main_ui",
                          "hide_profile_uid", "hide_profile_birthday", "system_cursor", "hide_grass",
                          "underwater_mask", "rainbow_damage", "paimon_follow", "low_render_scale")
              if values[k]]
    if visual:
        parts.append("画面与隐私")
    utility = [k for k in ("clock_speedup", "auto_cook", "auto_expedition", "redirect_craft",
                           "domain_map", "remove_team_anim", "touch_screen", "custom_title") if values[k]]
    if utility:
        parts.append("操作便利")
    return " · ".join(parts) if parts else "仅基础设置"
