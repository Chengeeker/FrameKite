// SPDX-License-Identifier: MIT
// Derived from 34736384/genshin-fps-unlock (MIT), UnlockerStub/dllmain.cpp.
//
// Loaded into YuanShen.exe by FrameKite only after the user unlocks the
// advanced page and opts in. It finds the game's frame-limit global and writes
// the requested value.
//
// Compared with the upstream stub this build:
//   * targets the Genshin 7.3 reader (movd xmm1, [rip+disp]) instead of the
//     pre-7.3 "mov ecx, 60 ; call" pattern, which no longer resolves to code;
//   * keeps only the frame-limit write. The mobile-UI hook upstream also
//     installs is unrelated to frame rate, so the Zydis dependency it needs is
//     gone entirely;
//   * validates every derived address, so an unrecognised build reports a
//     status instead of reading or writing outside the module;
//   * exposes the result through a shared-memory block, so the panel can show
//     the exact outcome instead of opening a dialog inside the game.
// WIN32_LEAN_AND_MEAN and NOMINMAX come from the build script's /D flags;
// redefining them here would trip C4005 under /WX.
#include <Windows.h>
#include <cstddef>
#include <cstdint>
#include <cstring>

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

    // Genshin 7.3 reads the frame cap with:
    //   66 0F 6E 0D <disp32>   movd    xmm1, [rip+disp32]
    //   0F 57 C0               xorps   xmm0, xmm0
    //   0F 5B C9               cvtdq2ps xmm1, xmm1
    // The disp32 is the only varying operand, so it is wildcarded. Both
    // occurrences in the binary resolve to the same writable global, which is
    // Unity's targetFrameRate.
    constexpr uint8_t PATTERN[] = { 0x66, 0x0F, 0x6E, 0x0D };
    constexpr uint8_t TAIL[] = { 0x0F, 0x57, 0xC0, 0x0F, 0x5B, 0xC9 };
    constexpr size_t PATTERN_SIZE = sizeof(PATTERN);
    constexpr size_t TAIL_SIZE = sizeof(TAIL);
    constexpr size_t MOVD_LENGTH = 8;  // prefix, 0F 6E, modrm, disp32
    // Locating the reader can need a moment: the game maps its code section
    // before filling it in. Roughly a minute of retries covers a cold start.
    constexpr int MISS_LIMIT = 300;
    constexpr DWORD RETRY_DELAY_MS = 200;
    // How often to check whether the engine reset the cap and put it back.
    // The engine rewrites the global once the world finishes loading, and a
    // slower tick leaves the game running on its own cap long enough to notice.
    constexpr DWORD REASSERT_MS = 100;

    void Publish(Status status) {
        if (g_shared) g_shared->status = static_cast<int32_t>(status);
    }

    bool WriteLimit(int32_t value) {
        if (!g_framerate || value < FPS_MIN || value > FPS_MAX) return false;
        DWORD old = 0;
        if (!VirtualProtect(g_framerate, sizeof(*g_framerate), PAGE_READWRITE, &old)) {
            return false;
        }
        *g_framerate = value;
        VirtualProtect(g_framerate, sizeof(*g_framerate), old, &old);
        // Confirm the write landed in the global we resolved. Reporting success
        // from the fact that a store was issued is how a wrong address used to
        // look like a working unlock.
        if (*g_framerate != value) return false;
        if (g_shared) g_shared->applied = value;
        return true;
    }

    // Locate the reader inside one executable section and return the global it
    // dereferences, or null when this section does not contain it.
    const int32_t* ScanSection(const uint8_t* code, size_t size, const uint8_t* base,
                               size_t image_size) {
        if (!code || size < PATTERN_SIZE + TAIL_SIZE + 8) return nullptr;
        for (size_t offset = 0; offset + PATTERN_SIZE + TAIL_SIZE + 4 <= size; offset++) {
            if (std::memcmp(code + offset, PATTERN, PATTERN_SIZE) != 0) continue;
            // Requiring the following xorps/cvtdq2ps rejects a stray prefix that
            // merely happens to precede unrelated code.
            if (std::memcmp(code + offset + MOVD_LENGTH, TAIL, TAIL_SIZE) != 0) continue;

            const auto disp = *reinterpret_cast<const int32_t*>(code + offset + 4);
            const uint8_t* where = code + offset + MOVD_LENGTH
                                   + static_cast<ptrdiff_t>(disp);
            if (where < base || where + sizeof(int32_t) > base + image_size) continue;

            MEMORY_BASIC_INFORMATION info{};
            if (!VirtualQuery(where, &info, sizeof(info))) continue;
            if (info.State != MEM_COMMIT) continue;
            if (info.Protect != PAGE_READWRITE && info.Protect != PAGE_WRITECOPY) continue;
            if (info.Type != MEM_IMAGE) continue;

            // Accept any value the engine could plausibly hold before it
            // initialises the cap: -1 means "not set yet", 0 means zero, and a
            // positive count is a real limit. Rejecting the sentinel made a
            // cold start skip the correct global and match something else.
            const auto current = *reinterpret_cast<const int32_t*>(where);
            if (current < -1 || current > 1000) continue;
            return reinterpret_cast<const int32_t*>(where);
        }
        return nullptr;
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
        for (WORD index = 0; index < nt->FileHeader.NumberOfSections; index++) {
            const auto& entry = section[index];
            if ((entry.Characteristics & IMAGE_SCN_MEM_EXECUTE) == 0) continue;
            const auto* code = base + static_cast<size_t>(entry.VirtualAddress);
            const auto found = ScanSection(code, entry.Misc.VirtualSize, base, image_size);
            if (found) {
                g_framerate = const_cast<int32_t*>(found);
                return Status::Ready;
            }
        }
        return Status::BadPattern;
    }

    DWORD WINAPI Worker(void*) {
        // Pin the module from the worker, never from DllMain: the loader lock is
        // already held there, and pinning makes a later unload a no-op so the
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

        // Right after the game starts the code section is mapped but its bytes
        // are only filled in later, so a miss this early says nothing about the
        // build. Keep retrying for a bounded time instead of failing on the
        // first scan; when the game is already running the first attempt finds
        // the reader immediately.
        Status located = Status::BadPattern;
        for (int attempt = 0; attempt < MISS_LIMIT; attempt++) {
            located = LocateLimit();
            if (g_framerate) break;
            // Both "section not ready" and "pattern not found yet" are retried:
            // the game can expose the section before its contents are readable.
            Sleep(RETRY_DELAY_MS);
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

        // Re-assert the requested limit continuously, not only when the value
        // changes. The engine rewrites this global from its own settings once
        // the world finishes loading, so a single store at attach time is
        // silently undone minutes later; the game then runs at its own cap
        // while this thread still believes the write succeeded.
        for (;;) {
            Sleep(REASSERT_MS);
            if (!g_shared) return 0;
            const int32_t next = g_shared->requested;
            if (next < FPS_MIN || next > FPS_MAX) continue;
            if (g_framerate && *g_framerate != next) {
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
