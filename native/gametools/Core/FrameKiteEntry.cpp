/*
Copyright (c) FufuLauncher Dev Team. All rights reserved.
Licensed under the AGPL-3.0 License.

FrameKite entry point. Replaces the upstream Core/dllmain.cpp. The original
opened a console, polled remote endpoints, wrote heartbeat.log and could
terminate the game when a remote UID check failed. None of that is here: the
controller owns all settings and this DLL only installs the in-process hooks.
*/
#ifndef WIN32_LEAN_AND_MEAN
#define WIN32_LEAN_AND_MEAN
#endif
#include <Windows.h>
#include <atomic>
#include <cstdint>
#include <cstring>
#include <thread>
#include "../Config/Config.h"
#include "Hooks.h"

namespace
{
    // Named section created by the controller before injection. Layout:
    //   uint32 magic 'FKG1' | uint32 size | ModConfig bytes
    // The DLL only reads; the controller owns the memory.
    constexpr wchar_t kSectionName[] = L"Local\\FrameKite.GameTools.v1";
    constexpr uint32_t kMagic = 0x31474B46; // "FKG1"
    constexpr size_t kHeaderSize = 8;

    const unsigned char* MapSettings()
    {
        HANDLE mapping = OpenFileMappingW(FILE_MAP_READ, FALSE, kSectionName);
        if (!mapping) return nullptr;
        const auto* view = static_cast<const unsigned char*>(MapViewOfFile(mapping, FILE_MAP_READ, 0, 0, 0));
        // Keep the mapping open for the process lifetime; the controller closes
        // its handle when the session ends and the game keeps the applied hooks.
        if (!view || *reinterpret_cast<const uint32_t*>(view) != kMagic) return nullptr;
        const uint32_t size = *reinterpret_cast<const uint32_t*>(view + 4);
        if (size < sizeof(ModConfig)) return nullptr;
        return view + kHeaderSize;
    }

    // The upstream worker loop polled the craft hotkey and called
    // Hooks::RequestOpenCraft(). Keep that behaviour without the config-file
    // watcher and remote dialog polling that lived beside it.
    void HotkeyLoop()
    {
        while (true)
        {
            Sleep(50);
            const int key = Config::Get().craft_key;
            if (!key) continue;
            const HWND foreground = GetForegroundWindow();
            DWORD owner = 0;
            if (!foreground || !GetWindowThreadProcessId(foreground, &owner) || owner != GetCurrentProcessId())
                continue;
            if (GetAsyncKeyState(key) & 0x8000)
            {
                Hooks::RequestOpenCraft();
                Sleep(500);
            }
        }
    }

    void Worker()
    {
        // Settings must be in place before Hooks::Init(): several features
        // (low render scale, anti-censor) decide whether to install a hook by
        // reading the configuration during init.
        if (const auto* settings = MapSettings())
            Config::Apply(settings, sizeof(ModConfig));

        // Offsets::InitOffsets() checks the PE fingerprint first, so an unknown
        // game build is rejected without touching its memory.
        if (!Hooks::Init())
            return;

        if (Config::Get().craft_key)
            std::thread(HotkeyLoop).detach();
    }
}

BOOL APIENTRY DllMain(HMODULE hModule, DWORD reason, LPVOID)
{
    if (reason == DLL_PROCESS_ATTACH)
    {
        DisableThreadLibraryCalls(hModule);
        // Run on a worker so DllMain never waits on loader locks.
        std::thread(Worker).detach();
    }
    return TRUE;
}
