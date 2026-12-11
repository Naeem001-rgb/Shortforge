"""Run the Windows editor with a per-workspace AppContainer and no network capabilities.

The engine keeps normal desktop privileges. Only the child editor, its editing
folder and its three standard streams are passed across this boundary.
"""

from contextlib import ExitStack, contextmanager
import ctypes as C
from ctypes import wintypes as W
from functools import lru_cache
import hashlib
import os
from pathlib import Path
import subprocess
import sys


class Capabilities(C.Structure):
    _fields_ = [
        ("sid", C.c_void_p),
        ("groups", C.c_void_p),
        ("count", W.DWORD),
        ("reserved", W.DWORD),
    ]


class StartupInfo(C.Structure):
    _fields_ = [
        ("size", W.DWORD),
        ("reserved", W.LPWSTR),
        ("desktop", W.LPWSTR),
        ("title", W.LPWSTR),
        ("x", W.DWORD),
        ("y", W.DWORD),
        ("width", W.DWORD),
        ("height", W.DWORD),
        ("x_count", W.DWORD),
        ("y_count", W.DWORD),
        ("fill", W.DWORD),
        ("flags", W.DWORD),
        ("show", W.WORD),
        ("reserved_size", W.WORD),
        ("reserved_bytes", C.c_void_p),
        ("stdin", W.HANDLE),
        ("stdout", W.HANDLE),
        ("stderr", W.HANDLE),
        ("attributes", C.c_void_p),
    ]


class ProcessInfo(C.Structure):
    _fields_ = [
        ("process", W.HANDLE),
        ("thread", W.HANDLE),
        ("pid", W.DWORD),
        ("tid", W.DWORD),
    ]


class JobLimits(C.Structure):
    _fields_ = [
        ("per_process_time", C.c_int64),
        ("per_job_time", C.c_int64),
        ("flags", W.DWORD),
        ("minimum_set", C.c_size_t),
        ("maximum_set", C.c_size_t),
        ("process_count", W.DWORD),
        ("affinity", C.c_size_t),
        ("priority", W.DWORD),
        ("scheduling", W.DWORD),
    ]


class ExtendedLimits(C.Structure):
    _fields_ = [
        ("basic", JobLimits),
        ("io_counters", C.c_uint64 * 6),
        ("process_memory", C.c_size_t),
        ("job_memory", C.c_size_t),
        ("peak_process_memory", C.c_size_t),
        ("peak_job_memory", C.c_size_t),
    ]


def _checked(result, function, arguments):
    if not result:
        raise C.WinError(C.get_last_error())
    return result


def _bind(dll, name, result, args, *, checked=False):
    fn = getattr(dll, name)
    fn.restype, fn.argtypes = result, args
    if checked:
        fn.errcheck = _checked
    return fn


@lru_cache(maxsize=1)
def _api():
    kernel = C.WinDLL("kernel32", use_last_error=True)
    userenv = C.WinDLL("userenv", use_last_error=True)
    security = C.WinDLL("advapi32", use_last_error=True)
    p, n, h, u = C.c_void_p, C.c_size_t, W.HANDLE, W.DWORD
    _bind(
        userenv,
        "CreateAppContainerProfile",
        C.c_int32,
        [W.LPCWSTR, W.LPCWSTR, W.LPCWSTR, p, u, C.POINTER(p)],
    )
    _bind(
        userenv,
        "DeriveAppContainerSidFromAppContainerName",
        C.c_int32,
        [W.LPCWSTR, C.POINTER(p)],
    )
    _bind(security, "FreeSid", p, [p])
    _bind(
        security,
        "ConvertSidToStringSidW",
        W.BOOL,
        [p, C.POINTER(W.LPWSTR)],
        checked=True,
    )
    _bind(kernel, "LocalFree", p, [p])
    _bind(kernel, "GetCurrentProcess", h, [])
    _bind(kernel, "GetSystemDirectoryW", u, [W.LPWSTR, u], checked=True)
    _bind(kernel, "GetStdHandle", h, [u])
    _bind(
        kernel,
        "DuplicateHandle",
        W.BOOL,
        [h, h, h, C.POINTER(h), u, W.BOOL, u],
        checked=True,
    )
    _bind(kernel, "CloseHandle", W.BOOL, [h])
    _bind(kernel, "InitializeProcThreadAttributeList", W.BOOL, [p, u, u, C.POINTER(n)])
    _bind(
        kernel, "UpdateProcThreadAttribute", W.BOOL, [p, u, n, p, n, p, p], checked=True
    )
    _bind(kernel, "DeleteProcThreadAttributeList", None, [p])
    _bind(
        kernel,
        "CreateProcessW",
        W.BOOL,
        [
            W.LPCWSTR,
            W.LPWSTR,
            p,
            p,
            W.BOOL,
            u,
            p,
            W.LPCWSTR,
            C.POINTER(StartupInfo),
            C.POINTER(ProcessInfo),
        ],
        checked=True,
    )
    _bind(kernel, "TerminateProcess", W.BOOL, [h, u])
    _bind(kernel, "CreateJobObjectW", h, [p, W.LPCWSTR], checked=True)
    _bind(kernel, "SetInformationJobObject", W.BOOL, [h, C.c_int, p, u], checked=True)
    _bind(kernel, "AssignProcessToJobObject", W.BOOL, [h, h], checked=True)
    _bind(kernel, "ResumeThread", u, [h])
    _bind(kernel, "WaitForSingleObject", u, [h, u])
    _bind(kernel, "GetExitCodeProcess", W.BOOL, [h, C.POINTER(u)], checked=True)
    _bind(security, "OpenProcessToken", W.BOOL, [h, u, C.POINTER(h)], checked=True)
    _bind(
        security,
        "GetTokenInformation",
        W.BOOL,
        [h, C.c_int, p, u, C.POINTER(u)],
        checked=True,
    )
    _bind(security, "EqualSid", W.BOOL, [p, p])
    return kernel, userenv, security


def supported():
    if os.name != "nt":
        return False
    try:
        _api()
        return sys.getwindowsversion().major >= 10
    except (AttributeError, OSError):
        return False


def _name(folder):
    identity = hashlib.sha256(os.fsencode(os.path.normcase(str(folder)))).hexdigest()[
        :32
    ]
    return "ShortForge.Studio." + identity


@contextmanager
def _profile(folder, *, create=False):
    _, userenv, security = _api()
    sid = C.c_void_p()
    name = _name(folder)
    if create:
        status = userenv.CreateAppContainerProfile(
            name, "ShortForge Studio", "Offline video editor", None, 0, C.byref(sid)
        )
        if status not in (0, -2147024713):  # HRESULT_FROM_WIN32(ERROR_ALREADY_EXISTS)
            raise OSError(
                f"Could not create the offline editor profile (0x{status & 0xFFFFFFFF:08x})."
            )
    if (
        not sid.value
        and userenv.DeriveAppContainerSidFromAppContainerName(name, C.byref(sid)) != 0
    ):
        raise OSError("Windows could not identify the offline editor profile.")
    try:
        yield sid
    finally:
        security.FreeSid(sid)


@lru_cache(maxsize=64)
def prepare(folder):
    folder.mkdir(parents=True, exist_ok=True)
    kernel, _, security = _api()
    with _profile(folder, create=True) as sid:
        text = W.LPWSTR()
        security.ConvertSidToStringSidW(sid, C.byref(text))
        try:
            principal = "*" + text.value
        finally:
            kernel.LocalFree(C.cast(text, C.c_void_p))
    system = C.create_unicode_buffer(32768)
    kernel.GetSystemDirectoryW(system, len(system))
    tool = str(Path(system.value) / "icacls.exe")
    # Inheritable permissions on this editing tree only. The account database,
    # credentials, other accounts and OS-owner folders are outside this grant.
    for options in (
        ["/grant:r", principal + ":(OI)(CI)(M)"],
        ["/setintegritylevel", "(OI)(CI)L"],
    ):
        result = subprocess.run(
            [tool, str(folder), *options, "/L", "/Q"],
            capture_output=True,
            timeout=30,
            creationflags=subprocess.CREATE_NO_WINDOW,
        )
        if result.returncode != 0:
            raise OSError(
                "Windows could not grant Studio access to this workspace's editing folder."
            )
    return folder


def editor_command(command, folder):
    folder = prepare(folder.resolve())
    return [
        sys.executable,
        "-IB",
        str(Path(__file__).resolve()),
        str(folder),
        *map(str, command),
    ]


def _standard_handles(kernel, stack):
    import msvcrt

    handles = []
    me = kernel.GetCurrentProcess()
    for number in (10, 11, 12):
        handle = kernel.GetStdHandle(-number)
        if handle in (None, C.c_void_p(-1).value):
            stream = stack.enter_context(
                open(os.devnull, "rb" if number == 10 else "wb")
            )
            handle = msvcrt.get_osfhandle(stream.fileno())
        duplicate = W.HANDLE()
        kernel.DuplicateHandle(me, handle, me, C.byref(duplicate), 0, True, 2)
        stack.callback(kernel.CloseHandle, duplicate)
        handles.append(duplicate.value)
    return (W.HANDLE * 3)(*handles)


def _verify_token(security, process, sid, stack, kernel):
    token = W.HANDLE()
    security.OpenProcessToken(process, 8, C.byref(token))  # TOKEN_QUERY
    stack.callback(kernel.CloseHandle, token)
    app_container, length = W.DWORD(), W.DWORD()
    security.GetTokenInformation(
        token, 29, C.byref(app_container), C.sizeof(app_container), C.byref(length)
    )
    # TokenAppContainerSid includes both a pointer and the pointed-to SID in
    # the caller's buffer. Passing only the pointer size fails on real Windows.
    identity = C.create_string_buffer(256)
    security.GetTokenInformation(
        token, 31, identity, C.sizeof(identity), C.byref(length)
    )
    actual_sid = C.cast(identity, C.POINTER(C.c_void_p))[0]
    groups = C.create_string_buffer(4096)
    security.GetTokenInformation(token, 30, groups, C.sizeof(groups), C.byref(length))
    capability_count = C.cast(groups, C.POINTER(W.DWORD))[0]
    if (
        app_container.value != 1
        or not actual_sid
        or not security.EqualSid(sid, actual_sid)
        or capability_count
    ):
        raise OSError("Windows did not apply the required Studio isolation.")


def launch(folder, command):
    kernel, _, security = _api()
    with ExitStack() as stack:
        sid = stack.enter_context(_profile(folder))
        caps = Capabilities(
            sid, None, 0, 0
        )  # No internet, private-network or other capabilities.
        handles = _standard_handles(kernel, stack)
        size = C.c_size_t()
        kernel.InitializeProcThreadAttributeList(None, 2, 0, C.byref(size))
        attrs = C.create_string_buffer(size.value)
        _checked(
            kernel.InitializeProcThreadAttributeList(attrs, 2, 0, C.byref(size)),
            None,
            None,
        )
        stack.callback(kernel.DeleteProcThreadAttributeList, attrs)
        kernel.UpdateProcThreadAttribute(
            attrs, 0, 0x20009, C.byref(caps), C.sizeof(caps), None, None
        )
        kernel.UpdateProcThreadAttribute(
            attrs, 0, 0x20002, handles, C.sizeof(handles), None, None
        )
        startup = StartupInfo(
            size=C.sizeof(StartupInfo),
            flags=0x100,
            stdin=handles[0],
            stdout=handles[1],
            stderr=handles[2],
            attributes=C.cast(attrs, C.c_void_p),
        )
        job = kernel.CreateJobObjectW(None, None)
        stack.callback(kernel.CloseHandle, job)
        limits = ExtendedLimits()
        limits.basic.flags = 0x2000  # JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE
        kernel.SetInformationJobObject(job, 9, C.byref(limits), C.sizeof(limits))
        proc = ProcessInfo()
        line = C.create_unicode_buffer(subprocess.list2cmdline(command))
        binary = Path(command[0]).resolve(strict=True)
        for key, sub in (
            ("APPDATA", "roaming"),
            ("LOCALAPPDATA", "local"),
            ("TEMP", "temp"),
            ("TMP", "temp"),
        ):
            place = folder / "windows-profile" / sub
            place.mkdir(parents=True, exist_ok=True)
            os.environ[key] = str(place)
        os.environ["CONCAT_MCP_ROOTS"] = str(folder)
        kernel.CreateProcessW(
            str(binary),
            line,
            None,
            None,
            True,
            0x80000 | 0x0004,
            None,
            str(binary.parent),
            C.byref(startup),
            C.byref(proc),
        )
        stack.callback(kernel.CloseHandle, proc.process)
        stack.callback(kernel.CloseHandle, proc.thread)
        try:
            _verify_token(security, proc.process, sid, stack, kernel)
            kernel.AssignProcessToJobObject(job, proc.process)
            if kernel.ResumeThread(proc.thread) == 0xFFFFFFFF:
                raise C.WinError(C.get_last_error())
        except BaseException:
            kernel.TerminateProcess(proc.process, 1)
            raise
        if kernel.WaitForSingleObject(proc.process, 0xFFFFFFFF) != 0:
            raise C.WinError(C.get_last_error())
        code = W.DWORD()
        kernel.GetExitCodeProcess(proc.process, C.byref(code))
        return code.value


if __name__ == "__main__":
    if os.name != "nt" or len(sys.argv) < 3:
        raise SystemExit(2)
    try:
        sys.exit(launch(Path(sys.argv[1]).resolve(strict=True), sys.argv[2:]))
    except (OSError, ValueError, subprocess.SubprocessError) as exc:
        if sys.stderr:
            print(
                f"ShortForge could not open the offline editor: {exc}", file=sys.stderr
            )
        sys.exit(1)
