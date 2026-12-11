#ifndef UNICODE
#define UNICODE
#endif
#ifndef _UNICODE
#define _UNICODE
#endif
#include <windows.h>
#include <shellapi.h>
#include <wchar.h>
#include <strsafe.h>

static int background;
static int explain(const wchar_t *message) {
    OutputDebugStringW(message);
    HANDLE error = GetStdHandle(STD_ERROR_HANDLE);
    if (error && error != INVALID_HANDLE_VALUE) {
        char utf8[1024];
        int length = WideCharToMultiByte(CP_UTF8, 0, message, -1, utf8, sizeof(utf8), NULL, NULL);
        DWORD written;
        if (length > 1) {
            WriteFile(error, utf8, (DWORD)length-1, &written, NULL);
            WriteFile(error, "\r\n", 2, &written, NULL);
        }
    }
    if (!background) MessageBoxW(NULL, message, L"ShortForge", MB_OK | MB_ICONERROR);
    return 1;
}

/* The protocol is only an activation request. Never pass arbitrary URI
   components, paths or commands to the engine or a shell. */
static int accepted(const wchar_t *arg) {
    return !wcscmp(arg, L"shortforge://library") ||
           !wcscmp(arg, L"shortforge://library/") ||
           !wcscmp(arg, L"--background") || !wcscmp(arg, L"--choose-library") ||
           !wcscmp(arg, L"--default-library");
}

int WINAPI wWinMain(HINSTANCE module, HINSTANCE prev, wchar_t *cmd, int show) {
    static wchar_t exe[32768], app[32768], python[32768], args[32768];
    int argc = 0;
    wchar_t **argv = CommandLineToArgvW(GetCommandLineW(), &argc);
    if (!argv || argc < 1 || argc > 2 || (argc == 2 && !accepted(argv[1])))
        return explain(L"Open ShortForge from Start, or choose Library in ShortForge Scout.");
    background = argc == 2 && !wcscmp(argv[1], L"--background");
    DWORD size = GetModuleFileNameW(NULL, exe, ARRAYSIZE(exe));
    if (!size || size >= ARRAYSIZE(exe) || !SetEnvironmentVariableW(L"SHORTFORGE_DESKTOP_EXECUTABLE", exe))
        return explain(L"Windows could not locate ShortForge. Reinstall the desktop app.");
    wchar_t *last = wcsrchr(exe, L'\\');
    if (!last) return explain(L"Windows could not locate ShortForge.");
    *last = L'\0';
    if (FAILED(StringCchPrintfW(app, ARRAYSIZE(app), L"%ls\\app", exe)) ||
        FAILED(StringCchPrintfW(python, ARRAYSIZE(python), L"%ls\\python\\pythonw.exe", app)))
        return explain(L"ShortForge's installed path is too long.");
    const wchar_t *arg = argc == 2 ? argv[1] : L"";
    if (!wcscmp(arg, L"shortforge://library/")) arg = L"shortforge://library";
    if (FAILED(StringCchPrintfW(args, ARRAYSIZE(args), L"\"%ls\" -IB -m engine.desktop %ls", python, arg)))
        return explain(L"ShortForge's installed path is too long.");
    LocalFree(argv);
    STARTUPINFOW startup = {0}; startup.cb = sizeof(startup);
    PROCESS_INFORMATION process = {0};
    if (!CreateProcessW(python, args, NULL, NULL, FALSE, 0, NULL, app, &startup, &process)) {
        DWORD code = GetLastError();
        wchar_t message[256];
        StringCchPrintfW(message, ARRAYSIZE(message), L"ShortForge could not start its installed runtime (Windows error %lu). Choose Repair in Windows Installer.", code);
        return explain(message);
    }
    CloseHandle(process.hThread);
    /* The desktop coordinator exits once the independent engine is ready.
       Waiting for it makes a launch failure observable without waiting for the engine. */
    DWORD code;
    if (WaitForSingleObject(process.hProcess, INFINITE) != WAIT_OBJECT_0 || !GetExitCodeProcess(process.hProcess, &code)) {
        CloseHandle(process.hProcess);
        return explain(L"Windows could not verify that ShortForge started. Try opening the app again.");
    }
    CloseHandle(process.hProcess);
    return (int)code;
}
