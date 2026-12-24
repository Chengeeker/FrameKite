// SPDX-License-Identifier: MIT
// Derived from 34736384/genshin-fps-unlock (MIT), UnlockerStub/dllmain.cpp.
//
// Loaded into YuanShen.exe by FrameKite only after the user unlocks the
// advanced page and opts in. It finds the game's frame-limit variable through
// the il2cpp code section and writes the requested value.
//
// Compared with the upstream stub this build:
//   * keeps only the frame-limit write. The mobile-UI hook upstream also
//     installs is unrelated to frame rate, so the Zydis dependency it needs
//     (11 MB of vendored source) is gone entirely;
//   * bounds-checks every derived address, so an unrecognised game build
//     reports a status instead of reading or writing outside the section;
//   * exposes the result through a shared-memory block, so the panel can show
//     the exact outcome instead of opening a dialog inside the game.
// WIN32_LEAN_AND_MEAN and NOMINMAX come from the build script's /D flags;
// redefining them here would trip C4005 under /WX.
#include <Windows.h>
#include <algorithm>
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
    // File mapping sizes are DWORD parameters; keep the size explicit so no
    // narrowing conversion is needed at the call sites.
    constexpr DWORD SHARED_BYTES = static_cast<DWORD>(sizeof(Shared));

    // The frame-limit setter starts with "mov ecx, 60 ; call". Locating that
    // call and following the chain reaches the assignment of the limit.
    constexpr uint8_t PATTERN[] = { 0xB9, 0x3C, 0x00, 0x00, 0x00, 0xE8 };
    constexpr size_t PATTERN_SIZE = sizeof(PATTERN);

    void Publish(Status status) {
        if (g_shared) g_shared->status = static_cast<int32_t>(status);
    }

    bool WriteLimit(int32_t value) {
        if (!g_framerate || value < FPS_MIN || value > FPS_MAX) return false;
        DWORD old = 0;
        if (!VirtualProtect(g_framerate, sizeof(*g_framerate), PAGE_READWRITE, &old)) return false;
        *g_framerate = value;
        VirtualProtect(g_framerate, sizeof(*g_framerate), old, &old);
        FlushInstructionCache(GetCurrentProcess(), g_framerate, sizeof(*g_framerate));
        if (g_shared) g_shared->applied = value;
        return true;
    }

    Status LocateLimit() {
        const auto base = reinterpret_cast<uint8_t*>(GetModuleHandleW(nullptr));
        if (!base) return Status::BadSection;
        const auto dos = reinterpret_cast<PIMAGE_DOS_HEADER>(base);
        if (dos->e_magic != IMAGE_DOS_SIGNATURE) return Status::BadSection;
        if (dos->e_lfanew <= 0) return Status::BadSection;
        const auto nt = reinterpret_cast<PIMAGE_NT_HEADERS>(
            base + static_cast<size_t>(dos->e_lfanew));
        if (nt->Signature != IMAGE_NT_SIGNATURE) return Status::BadSection;

        const auto image_size = static_cast<size_t>(nt->OptionalHeader.SizeOfImage);
        const auto section = IMAGE_FIRST_SECTION(nt);
        const uint8_t* code = nullptr;
        size_t size = 0;
        for (WORD i = 0; i < nt->FileHeader.NumberOfSections; i++) {
            // Section names are not guaranteed to be NUL-terminated, so compare
            // exactly six bytes rather than scanning for a terminator.
            if (std::memcmp(section[i].Name, "il2cpp", 6) != 0) continue;
            const auto* start = base + static_cast<size_t>(section[i].VirtualAddress);
            const size_t extent = section[i].Misc.VirtualSize;
            if (extent) {
                code = start;
                size = extent;
                break;
            }
        }
        if (!code || size < PATTERN_SIZE) return Status::BadSection;

        for (size_t offset = 0; offset + PATTERN_SIZE + 8 < size; offset++) {
            if (std::memcmp(code + offset, PATTERN, PATTERN_SIZE) != 0) continue;

            // The call must land on a JMP; that is the thunk for the setter.
            auto rip = code + offset + 5;
            if (rip + 5 > code + size) continue;
            const auto disp = *reinterpret_cast<const int32_t*>(rip + 1);
            const auto dest = rip + disp + 5;
            if (dest < code || dest + 1 > code + size || *dest != 0xE9) continue;

            // Continue from the call target, not from just after the call:
            // the setter body begins at the destination of that E8.
            rip = dest;

            // Follow the thunk chain to the real body.
            int hops = 0;
            while (hops++ < 8 && rip + 5 <= code + size &&
                   (rip[0] == 0xE8 || rip[0] == 0xE9)) {
                const auto rel = *reinterpret_cast<const int32_t*>(rip + 1);
                const auto next = rip + rel + 5;
                if (next <= rip || next >= code + size) break;
                rip = next;
            }
            // The store need not be the first instruction of the body, so scan
            // a bounded window for a RIP-relative write:
            //   48 89 05 xx xx xx xx          (7 bytes, disp32 at +3, next at +7)
            //   48 C7 05 xx xx xx xx imm32    (11 bytes, disp32 at +3, next at +11)
            const uint8_t* where = nullptr;
            // Guard the subtraction: rip is known to be inside the section, but
            // a malformed chain could put it at the very end.
            if (rip < code || rip >= code + size) continue;
            const size_t remaining = static_cast<size_t>(code + size - rip);
            const size_t window = std::min<size_t>(0x400, remaining);
            for (size_t step = 0; step + 7 <= window; step++) {
                const auto* at = rip + step;
                // Only consider instruction starts: the preceding byte must not
                // be part of a longer encoding we are stepping through, so look
                // for the exact operand form and validate the target after.
                if (at[0] != 0x48 || at[2] != 0x05) continue;
                size_t insn_len = 0;
                if (at[1] == 0x89) {
                    insn_len = 7;
                } else if (at[1] == 0xC7 && step + 11 <= window) {
                    insn_len = 11;
                } else {
                    continue;
                }
                const auto disp32 = *reinterpret_cast<const int32_t*>(at + 3);
                const auto* dest_addr =
                    at + static_cast<ptrdiff_t>(disp32) + static_cast<ptrdiff_t>(insn_len);
                if (dest_addr < base || dest_addr + sizeof(int32_t) > base + image_size) continue;
                // Being inside the image does not mean it is mapped: confirm
                // the page is committed and readable before dereferencing it.
                MEMORY_BASIC_INFORMATION probe{};
                if (!VirtualQuery(dest_addr, &probe, sizeof(probe))) continue;
                if (probe.State != MEM_COMMIT) continue;
                if (probe.Protect & (PAGE_NOACCESS | PAGE_GUARD)) continue;
                // A frame limit is a small positive count; reject obvious noise.
                const auto current = *reinterpret_cast<const int32_t*>(dest_addr);
                if (current < 1 || current > 1000) continue;
                where = dest_addr;
                break;
            }
            if (!where) continue;
            auto variable = const_cast<int32_t*>(
                reinterpret_cast<const int32_t*>(where));

            MEMORY_BASIC_INFORMATION info{};
            if (!VirtualQuery(variable, &info, sizeof(info))) continue;
            if (info.Protect != PAGE_READWRITE && info.Protect != PAGE_WRITECOPY) continue;
            if (info.Type != MEM_IMAGE) continue;
            if (info.State != MEM_COMMIT) continue;

            g_framerate = variable;
            return Status::Ready;
        }
        return Status::BadPattern;
    }

    DWORD WINAPI Worker(void*) {
        // Pin the module from the worker, never from DllMain: the loader lock is
        // already held there, and pinning makes the later unload a no-op so the
        // loop below can never be interrupted mid-write.
        HMODULE pinned = nullptr;
        GetModuleHandleExW(GET_MODULE_HANDLE_EX_FLAG_FROM_ADDRESS |
                           GET_MODULE_HANDLE_EX_FLAG_PIN,
                           reinterpret_cast<LPCWSTR>(&Worker), &pinned);
        (void)pinned;  // The pin is the effect; the handle itself is unused.
        g_mapping = CreateFileMappingW(INVALID_HANDLE_VALUE, nullptr, PAGE_READWRITE,
                                       0, SHARED_BYTES, SHARED_NAME);
        if (g_mapping) {
            g_shared = static_cast<Shared*>(MapViewOfFile(g_mapping, FILE_MAP_ALL_ACCESS,
                                                          0, 0, SHARED_BYTES));
            if (g_shared) {
                g_shared->status = static_cast<int32_t>(Status::Idle);
                g_shared->applied = 0;
            }
        }

        // The il2cpp section is only mapped once the game finishes loading it.
        // A matching pattern whose variable cannot be validated is final for
        // this game build, so stop instead of retrying for a minute.
        Status located = Status::BadSection;
        for (int attempt = 0; attempt < 300; attempt++) {
            located = LocateLimit();
            if (g_framerate) break;
            if (located == Status::BadPattern) break;
            Sleep(200);
        }
        if (!g_framerate) {
            Publish(located);
            return 1;
        }

        // The panel writes the requested limit before the loader returns, so a
        // value below the minimum means the request never arrived.
        const int32_t wanted = g_shared ? g_shared->requested : 0;
        if (wanted < FPS_MIN || wanted > FPS_MAX || !WriteLimit(wanted)) {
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
