/*
Copyright (c) FufuLauncher Dev Team. All rights reserved.
Licensed under the AGPL-3.0 License.

FrameKite modification: the original reads and writes config.ini next to the
DLL. The controller now owns the settings and passes them in memory before the
DLL is loaded, so this file performs no file I/O and opens no network handles.
*/
#include "Config.h"
#include "../ResinChoices/ResinChoices.h"
#include "../DomainMap/DomainMap.h"
#include <atomic>
#include <cmath>
#include <cstddef>
#include <cstring>
#include <string>

ModConfig g_Config;

namespace Config
{
    static std::atomic<unsigned int> g_ResinChoiceMask{31};

    ModConfig& Get() { return g_Config; }

    unsigned int GetResinChoiceMask()
    {
        return g_ResinChoiceMask.load(std::memory_order_acquire);
    }

    static bool ReadBool(const unsigned char* data, size_t size, size_t offset)
    {
        return offset < size && data[offset] != 0;
    }

    template <typename T>
    static T Read(const unsigned char* data, size_t size, size_t offset)
    {
        T value{};
        if (offset + sizeof(T) <= size)
            memcpy(&value, data + offset, sizeof(T));
        return value;
    }

    // The controller sends the exact ModConfig layout below. Offsets are
    // checked by tests/unit/test_gametools.py against this exact field order.
    // ModConfig is plain-old-data (Config.h), so offsetof is well-defined and
    // the same layout is sent by the controller (tests/unit/test_gametools.py).
    constexpr size_t kTitleOffset = offsetof(ModConfig, custom_title_text);
    constexpr size_t kTitleSize = sizeof(ModConfig::custom_title_text);

    void Apply(const unsigned char* data, size_t size)
    {
        if (!data || size < sizeof(ModConfig)) return;

        auto& c = g_Config;
        c.debug_console = false;
        c.enable_vsync_override = ReadBool(data, size, offsetof(ModConfig, enable_vsync_override));
        c.enable_fps_override = ReadBool(data, size, offsetof(ModConfig, enable_fps_override));
        c.enable_fps_clamp = ReadBool(data, size, offsetof(ModConfig, enable_fps_clamp));
        c.selected_fps = Read<int>(data, size, offsetof(ModConfig, selected_fps));
        c.enable_fov_override = ReadBool(data, size, offsetof(ModConfig, enable_fov_override));
        c.fov_value = Read<float>(data, size, offsetof(ModConfig, fov_value));
        c.disable_camera_smooth = ReadBool(data, size, offsetof(ModConfig, disable_camera_smooth));
        c.disable_camera_blend = ReadBool(data, size, offsetof(ModConfig, disable_camera_blend));
        c.disable_camera_collision = ReadBool(data, size, offsetof(ModConfig, disable_camera_collision));
        c.enable_camera_distance = ReadBool(data, size, offsetof(ModConfig, enable_camera_distance));
        c.camera_max_distance = Read<float>(data, size, offsetof(ModConfig, camera_max_distance));
        c.enable_camera_offset = ReadBool(data, size, offsetof(ModConfig, enable_camera_offset));
        c.camera_offset_key = Read<int>(data, size, offsetof(ModConfig, camera_offset_key));
        c.camera_offset_x = Read<float>(data, size, offsetof(ModConfig, camera_offset_x));
        c.camera_offset_z = Read<float>(data, size, offsetof(ModConfig, camera_offset_z));
        c.camera_offset_y = Read<float>(data, size, offsetof(ModConfig, camera_offset_y));
        c.camera_height_transition_speed = Read<float>(data, size, offsetof(ModConfig, camera_height_transition_speed));
        c.use_touch_screen = ReadBool(data, size, offsetof(ModConfig, use_touch_screen));
        c.hide_quest_banner = ReadBool(data, size, offsetof(ModConfig, hide_quest_banner));
        c.hide_uid = ReadBool(data, size, offsetof(ModConfig, hide_uid));
        c.use_resin_000106 = ReadBool(data, size, offsetof(ModConfig, use_resin_000106));
        c.use_resin_000201 = ReadBool(data, size, offsetof(ModConfig, use_resin_000201));
        c.use_resin_107009 = ReadBool(data, size, offsetof(ModConfig, use_resin_107009));
        c.use_resin_107012 = ReadBool(data, size, offsetof(ModConfig, use_resin_107012));
        c.use_resin_220007 = ReadBool(data, size, offsetof(ModConfig, use_resin_220007));
        c.disable_show_damage_text = ReadBool(data, size, offsetof(ModConfig, disable_show_damage_text));
        c.disable_event_camera_move = ReadBool(data, size, offsetof(ModConfig, disable_event_camera_move));
        c.disable_fog = ReadBool(data, size, offsetof(ModConfig, disable_fog));
        c.disable_character_fade = ReadBool(data, size, offsetof(ModConfig, disable_character_fade));
        c.enable_anti_censor = ReadBool(data, size, offsetof(ModConfig, enable_anti_censor));
        c.enable_custom_title = ReadBool(data, size, offsetof(ModConfig, enable_custom_title));
        // Fixed-size string, written by the controller; never reads a file.
        memcpy(c.custom_title_text, data + kTitleOffset, kTitleSize);
        c.custom_title_text[kTitleSize - 1] = 0;
        c.enable_redirect_craft_override = ReadBool(data, size, offsetof(ModConfig, enable_redirect_craft_override));
        c.enable_domain_map = ReadBool(data, size, offsetof(ModConfig, enable_domain_map));
        c.enable_remove_team_anim = ReadBool(data, size, offsetof(ModConfig, enable_remove_team_anim));
        c.toggle_key = Read<int>(data, size, offsetof(ModConfig, toggle_key));
        c.craft_key = Read<int>(data, size, offsetof(ModConfig, craft_key));
        c.dump_offsets = false;
        c.enable_fov_limit_check = ReadBool(data, size, offsetof(ModConfig, enable_fov_limit_check));
        c.hide_main_ui = ReadBool(data, size, offsetof(ModConfig, hide_main_ui));
        c.hide_profile_uid = ReadBool(data, size, offsetof(ModConfig, hide_profile_uid));
        c.hide_profile_birthday = ReadBool(data, size, offsetof(ModConfig, hide_profile_birthday));
        c.use_system_cursor = ReadBool(data, size, offsetof(ModConfig, use_system_cursor));
        c.hide_grass = ReadBool(data, size, offsetof(ModConfig, hide_grass));
        c.hide_grass_indiscriminate = ReadBool(data, size, offsetof(ModConfig, hide_grass_indiscriminate));
        c.enable_clock_speedup = ReadBool(data, size, offsetof(ModConfig, enable_clock_speedup));
        c.enable_auto_cook = ReadBool(data, size, offsetof(ModConfig, enable_auto_cook));
        c.enable_auto_expedition = ReadBool(data, size, offsetof(ModConfig, enable_auto_expedition));
        c.auto_cook_key = Read<int>(data, size, offsetof(ModConfig, auto_cook_key));
        c.auto_expedition_key = Read<int>(data, size, offsetof(ModConfig, auto_expedition_key));
        c.enable_rainbow_damage = ReadBool(data, size, offsetof(ModConfig, enable_rainbow_damage));
        c.rainbow_damage_mode = Read<int>(data, size, offsetof(ModConfig, rainbow_damage_mode));
        c.rainbow_fixed_color_idx = Read<int>(data, size, offsetof(ModConfig, rainbow_fixed_color_idx));
        c.disable_underwater_mask = ReadBool(data, size, offsetof(ModConfig, disable_underwater_mask));
        c.enable_low_render_scale = ReadBool(data, size, offsetof(ModConfig, enable_low_render_scale));
        c.render_scale_value = Read<float>(data, size, offsetof(ModConfig, render_scale_value));
        c.enable_free_cam = ReadBool(data, size, offsetof(ModConfig, enable_free_cam));
        c.free_cam_key = Read<int>(data, size, offsetof(ModConfig, free_cam_key));
        c.free_cam_lock_key = Read<int>(data, size, offsetof(ModConfig, free_cam_lock_key));
        c.free_cam_move_speed = Read<float>(data, size, offsetof(ModConfig, free_cam_move_speed));
        c.free_cam_sprint_mult = Read<float>(data, size, offsetof(ModConfig, free_cam_sprint_mult));
        c.free_cam_mouse_sensitivity = Read<float>(data, size, offsetof(ModConfig, free_cam_mouse_sensitivity));
        c.enable_paimon_follow = ReadBool(data, size, offsetof(ModConfig, enable_paimon_follow));

        // Clamp to the ranges the original loader enforced from config.ini.
        if (c.selected_fps > 100000) c.selected_fps = 100000;
        else if (c.selected_fps < 1) c.selected_fps = 60;
        if (!std::isfinite(c.camera_max_distance) || c.camera_max_distance < 6.0f) c.camera_max_distance = 20.0f;
        if (c.camera_height_transition_speed < 0.1f) c.camera_height_transition_speed = 0.1f;
        else if (c.camera_height_transition_speed > 30.0f) c.camera_height_transition_speed = 30.0f;
        if (!std::isfinite(c.render_scale_value) || c.render_scale_value < 0.01f) c.render_scale_value = 0.01f;
        else if (c.render_scale_value > 3.00f) c.render_scale_value = 3.00f;

        const unsigned int choices =
            (c.use_resin_000106 ? 1u : 0u) |
            (c.use_resin_220007 ? 2u : 0u) |
            (c.use_resin_107012 ? 4u : 0u) |
            (c.use_resin_107009 ? 8u : 0u) |
            (c.use_resin_000201 ? 16u : 0u);
        if (g_ResinChoiceMask.exchange(choices, std::memory_order_acq_rel) != choices)
            ResinChoices::ChoicesChanged();
    }

    void Load() {}
    void SaveOverlayPos(float, float) {}
    std::string GetConfigPath() { return {}; }
}
