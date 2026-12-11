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

static int explain(const wchar_t *message) {
    MessageBoxW(NULL, message, L"ShortForge", MB_OK | MB_ICONERROR);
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
    if (!CreateProcessW(python, args, NULL, NULL, FALSE, 0, NULL, app, &startup, &process))
        return explain(L"ShortForge could not start its installed engine. Choose Repair in Windows Installer.");
    CloseHandle(process.hThread);
    CloseHandle(process.hProcess);
    return 0;
}
