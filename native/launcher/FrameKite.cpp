// SPDX-License-Identifier: GPL-3.0-only
// A movable Windows entry point. It never searches PATH for a Python installation.
#define WIN32_LEAN_AND_MEAN
#define NOMINMAX
#include <windows.h>
#include <string>

static bool file(const std::wstring& name) {
    const auto attrs = GetFileAttributesW(name.c_str());
    return attrs != INVALID_FILE_ATTRIBUTES &&
           !(attrs & (FILE_ATTRIBUTE_DIRECTORY | FILE_ATTRIBUTE_REPARSE_POINT));
}

int WINAPI wWinMain(HINSTANCE, HINSTANCE, PWSTR args, int) {
    const bool test = std::wstring(args) == L"--self-test";
    const auto fail = [test](const wchar_t* reason) {
        if (!test) MessageBoxW(nullptr, reason, L"FrameKite 帧鸢", MB_ICONERROR | MB_OK);
        return 1;
    };
    std::wstring path(32768, L'\0');
    auto count = GetModuleFileNameW(nullptr, path.data(), static_cast<DWORD>(path.size()));
    if (!count || count >= path.size()) return fail(L"无法定位帧鸢，请将软件解压到可写文件夹。");
    path.resize(count);
    const std::wstring root = path.substr(0, path.find_last_of(L'\\'));
    const auto app = root + L"\\app\\";
    // Two layouts share this binary: an extracted portable package keeps the
    // program under app\, while a source checkout has FrameKite.pyw beside the
    // launcher and uses the Python that is already installed.
    const bool portable = file(app + L"portable.json");
    std::wstring python;
    std::wstring entry;
    if (portable) {
        python = app + L"runtime\\pythonw.exe";
        entry = app + L"FrameKite.pyw";
        if (!file(python) || !file(entry) || !file(app + L"runtime\\python314._pth") ||
            !file(app + L"qt\\PySide6\\QtWidgets.pyd")) {
            return fail(L"没有找到完整的程序文件。请右键 ZIP 选择“全部提取”，保留 app 文件夹，再打开 FrameKite.exe。");
        }
    } else {
        entry = root + L"\\FrameKite.pyw";
        if (!file(entry)) {
            return fail(L"没有找到 FrameKite.pyw。请把本程序放在解压后的文件夹里，或按使用说明运行便携版。");
        }
        // A source checkout has no bundled interpreter, so look for the one
        // installed on this machine. "pythonw.exe" alone is resolved through
        // the usual search path by CreateProcessW.
        const std::wstring candidates[] = {
            app + L"runtime\\pythonw.exe",
            root + L"\\runtime\\pythonw.exe",
            L"pythonw.exe",
        };
        for (const auto& candidate : candidates) {
            if (candidate == L"pythonw.exe" || file(candidate)) {
                python = candidate;
                break;
            }
        }
        if (python.empty()) {
            return fail(L"没有找到可用的 Python。请安装 Python 后重试，或使用便携版。");
        }
    }

    // Do not inherit a Qt or Python installation from the parent process.
    for (const auto key : {L"PYTHONHOME", L"PYTHONPATH", L"QT_PLUGIN_PATH",
                           L"QT_QPA_PLATFORM_PLUGIN_PATH", L"QT_QPA_PLATFORM"})
        SetEnvironmentVariableW(key, nullptr);
    if (test) SetEnvironmentVariableW(L"QT_QPA_PLATFORM", L"offscreen");
    auto command = L"\"" + python + L"\" -I -B -X utf8 \"" + entry + L"\"";
    if (test) command += L" --self-test";
    // The child must never flash a console: the engine DLLs load native
    // helpers that would otherwise allocate one and steal input focus from the
    // game the user is playing. CREATE_NO_WINDOW alone is enough; SW_HIDE would
    // also hide the panel window the child creates.
    STARTUPINFOW startup{};
    startup.cb = sizeof(startup);
    PROCESS_INFORMATION child{};
    if (!CreateProcessW(python.c_str(), command.data(), nullptr, nullptr, FALSE,
                        CREATE_UNICODE_ENVIRONMENT | CREATE_NO_WINDOW, nullptr, root.c_str(),
                        &startup, &child)) {
        return fail(L"无法启动随附的运行环境。请将完整压缩包解压到本地可写目录。");
    }
    CloseHandle(child.hThread);
    DWORD result = 0;
    if (test) {
        if (WaitForSingleObject(child.hProcess, 60000) != WAIT_OBJECT_0) {
            TerminateProcess(child.hProcess, 2);
            result = 2;
        } else if (!GetExitCodeProcess(child.hProcess, &result)) {
            result = 3;
        }
    }
    CloseHandle(child.hProcess);
    return static_cast<int>(result);
}
