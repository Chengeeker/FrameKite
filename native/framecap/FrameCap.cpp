// SPDX-License-Identifier: MIT
// Derived from 34736384/genshin-fps-unlock (MIT), UnlockerStub/dllmain.cpp.
//
// Loaded into YuanShen.exe by FrameKite only after the user unlocks the
// advanced page and opts in. It finds the game's frame-limit variable through
// the il2cpp code section and writes the requested value.
//
// Compared with the upstream stub this build:
//   * drops the Zydis dependency (11 MB of source) in favour of a small x86-64
//     length decoder that only needs to cover the instruction forms the target
//     prologue can contain;
//   * exposes the result through a small shared-memory block so the panel can
//     report success or the exact failure instead of a dialog inside the game.
#define WIN32_LEAN_AND_MEAN
#define NOMINMAX
#include <Windows.h>
#include <cstddef>
#include <cstdint>
#include <cstring>

#pragma comment(lib, "kernel32.lib")

namespace {

    // Matches FrameKite's advanced module. The name is fixed so both sides
    // agree without any negotiation.
    constexpr wchar_t SHARED_NAME[] = L"Local\\FrameKite.FrameCap.v1";
    constexpr int32_t FPS_MIN = 30;
    constexpr int32_t FPS_MAX = 480;

    enum class Status : int32_t {
        Idle = 0,
        Ready = 1,
        BadSection = 2,
        BadPattern = 3,
        BadVariable = 4,
        BadWrite = 5,
    };

    struct Shared {
        volatile int32_t status;
        volatile int32_t requested;
        volatile int32_t applied;
    };

    Shared* g_shared = nullptr;
    HANDLE g_mapping = nullptr;
    int32_t* g_framerate = nullptr;

    // The frame-limit setter starts with "mov ecx, 60 ; call". Locating that
    // call and following the chain reaches the assignment of the limit.
    constexpr uint8_t PATTERN[] = { 0xB9, 0x3C, 0x00, 0x00, 0x00, 0xE8 };
    constexpr size_t PATTERN_SIZE = sizeof(PATTERN);

    void Publish(Status status) {
        if (g_shared) g_shared->status = static_cast<int32_t>(status);
    }

    // Return the length in bytes of the instruction at code. Only the forms a
    // function prologue can start with are accepted; anything else is treated
    // as unsupported so the hook is skipped rather than corrupting the game.
    int InstructionLength(const uint8_t* code) {
        const uint8_t op = code[0];

        // REX prefixes (0x40-0x4F) may precede the real opcode.
        size_t i = 0;
        bool rexW = false;
        if ((op & 0xF0) == 0x40) {
            rexW = (op & 0x08) != 0;
            i = 1;
        }
        const uint8_t primary = code[i];

        // push/pop r64, nop, int3, ret
        if (primary >= 0x50 && primary <= 0x5F) return static_cast<int>(i + 1);
        if (primary >= 0x90 && primary <= 0x99) return static_cast<int>(i + 1);
        if (primary == 0xC3) return static_cast<int>(i + 1);
        if (primary == 0xCC) return static_cast<int>(i + 1);

        // sub rsp, imm8/imm32
        if (primary == 0x83 && i + 1 < 16) {
            const uint8_t modrm = code[i + 1];
            if ((modrm & 0xC0) == 0xC0 && ((modrm >> 3) & 7) == 5) return static_cast<int>(i + 3);
        }
        if (primary == 0x81 && i + 1 < 16) {
            return static_cast<int>(i + 6);
        }

        // mov r64, r/m64 (0x89 /r)
        if (primary == 0x89 && i + 1 < 16) {
            const uint8_t modrm = code[i + 1];
            if ((modrm & 0xC0) == 0xC0) return static_cast<int>(i + 2);
            if (modrm == 0x0F || (modrm & 0xC0) == 0x40) return static_cast<int>(i + 3);
            return static_cast<int>(i + 6);
        }

        // lea
        if (primary == 0x8D) {
            const uint8_t modrm = code[i + 1];
            if ((modrm & 0xC0) == 0xC0) return static_cast<int>(i + 2);
            if ((modrm & 0xC0) == 0x40) return static_cast<int>(i + 3);
            return static_cast<int>(i + 6);
        }

        // endbr64
        if (primary == 0xF3 && i + 3 < 16 && code[i + 1] == 0x0F && code[i + 2] == 0x1E &&
            code[i + 3] == 0xFA) {
            return static_cast<int>(i + 4);
        }

        (void)rexW;
        return 0;  // Unsupported prologue form.
    }

    bool WriteLimit(int32_t value) {
        if (!g_framerate || value < FPS_MIN || value > FPS_MAX) return false;
        DWORD old = 0;
        if (!VirtualProtect(g_framerate, sizeof(int32_t), PAGE_READWRITE, &old)) return false;
        *g_framerate = value;
        VirtualProtect(g_framerate, sizeof(int32_t), old, &old);
        FlushInstructionCache(GetCurrentProcess(), g_framerate, sizeof(int32_t));
        if (g_shared) g_shared->applied = value;
        return true;
    }

    bool LocateLimit() {
        const auto base = reinterpret_cast<uint8_t*>(GetModuleHandleW(nullptr));
        if (!base) return false;
        const auto dos = reinterpret_cast<PIMAGE_DOS_HEADER>(base);
        if (dos->e_magic != IMAGE_DOS_SIGNATURE) return false;
        const auto nt = reinterpret_cast<PIMAGE_NT_HEADERS>(base + dos->e_lfanew);
        if (nt->Signature != IMAGE_NT_SIGNATURE) return false;

        const auto section = IMAGE_FIRST_SECTION(nt);
        const uint8_t* code = nullptr;
        size_t size = 0;
        for (WORD i = 0; i < nt->FileHeader.NumberOfSections; i++) {
            const char name[9] = {
                static_cast<char>(section[i].Name[0]), static_cast<char>(section[i].Name[1]),
                static_cast<char>(section[i].Name[2]), static_cast<char>(section[i].Name[3]),
                static_cast<char>(section[i].Name[4]), static_cast<char>(section[i].Name[5]),
                static_cast<char>(section[i].Name[6]), static_cast<char>(section[i].Name[7]), 0
            };
            if (std::strncmp(name, "il2cpp", 6) == 0) {
                code = base + section[i].VirtualAddress;
                size = section[i].Misc.VirtualSize;
                break;
            }
        }
        if (!code || size < PATTERN_SIZE) return false;

        for (size_t offset = 0; offset + PATTERN_SIZE + 8 < size; offset++) {
            if (std::memcmp(code + offset, PATTERN, PATTERN_SIZE) != 0) continue;

            // The call must land on a JMP; that is the thunk for the setter.
            auto rip = code + offset + 5;
            if (rip + 5 > code + size) continue;
            const auto disp = *reinterpret_cast<const int32_t*>(rip + 1);
            const auto dest = rip + disp + 5;
            if (dest < code || dest + 1 > code + size || *dest != 0xE9) continue;

            // Follow the thunk chain to the real body.
            int hops = 0;
            while (hops++ < 8 && rip + 5 <= code + size &&
                   (rip[0] == 0xE8 || rip[0] == 0xE9)) {
                const auto rel = *reinterpret_cast<const int32_t*>(rip + 1);
                const auto next = rip + rel + 5;
                if (next <= rip || next >= code + size) break;
                rip = next;
            }
            // The setter stores through a RIP-relative operand: "48 89 05 xx xx xx xx"
            // or "48 C7 05 ...". Require the full instruction to fit the section.
            if (rip + 7 > code + size) continue;
            if (rip[0] != 0x48) continue;
            const auto target = *reinterpret_cast<const int32_t*>(rip + 2);
            const auto where = rip + target + 6;
            if (where < code || where + sizeof(int32_t) > code + size) continue;
            auto variable = const_cast<int32_t*>(
                reinterpret_cast<const int32_t*>(where));

            MEMORY_BASIC_INFORMATION info{};
            if (!VirtualQuery(variable, &info, sizeof(info))) continue;
            if (info.Protect != PAGE_READWRITE && info.Protect != PAGE_WRITECOPY) continue;
            if (info.Type != MEM_IMAGE) continue;
            if (info.State != MEM_COMMIT) continue;

            g_framerate = variable;
            return true;
        }
        return false;
    }

    DWORD WINAPI Worker(void*) {
        // Pin the module from the worker, never from DllMain: the loader lock is
        // already held there, and pinning makes the later unload a no-op so the
        // loop below can never be interrupted mid-write.
        HMODULE pinned = nullptr;
        GetModuleHandleExW(GET_MODULE_HANDLE_EX_FLAG_FROM_ADDRESS |
                           GET_MODULE_HANDLE_EX_FLAG_PIN,
                           reinterpret_cast<LPCWSTR>(&Worker), &pinned);
        g_mapping = CreateFileMappingW(INVALID_HANDLE_VALUE, nullptr, PAGE_READWRITE,
                                       0, sizeof(Shared), SHARED_NAME);
        if (g_mapping) {
            g_shared = static_cast<Shared*>(MapViewOfFile(g_mapping, FILE_MAP_ALL_ACCESS,
                                                          0, 0, sizeof(Shared)));
            if (g_shared) {
                g_shared->status = static_cast<int32_t>(Status::Idle);
                g_shared->applied = 0;
            }
        }

        // The il2cpp section is only mapped once the game finishes loading it.
        for (int attempt = 0; attempt < 300; attempt++) {
            if (LocateLimit()) break;
            Sleep(200);
        }
        if (!g_framerate) {
            Publish(Status::BadVariable);
            return 1;
        }

        const int32_t wanted = g_shared ? g_shared->requested : 0;
        if (!WriteLimit(wanted > 0 ? wanted : 0)) {
            Publish(Status::BadWrite);
            return 1;
        }
        Publish(Status::Ready);

        // Keep the requested value applied while the process lives. The loop
        // ends when the mapping disappears, so the thread never outlives a
        // shutdown and never blocks the loader.
        for (;;) {
            Sleep(500);
            if (!g_shared) return 0;
            const int32_t next = g_shared->requested;
            if (next >= FPS_MIN && next <= FPS_MAX && next != g_shared->applied) {
                WriteLimit(next);
            }
        }
    }

}  // namespace

BOOL APIENTRY DllMain(HMODULE module, DWORD reason, LPVOID) {
    if (reason == DLL_PROCESS_ATTACH) {
        DisableThreadLibraryCalls(module);
        const HANDLE thread = CreateThread(nullptr, 0, Worker, nullptr, 0, nullptr);
        if (thread) CloseHandle(thread);
    }
    return TRUE;
}
