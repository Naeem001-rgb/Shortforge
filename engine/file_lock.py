"""Process-scoped advisory locks. Closing the file releases the OS lock."""

import os
import time


if os.name == "nt":
    import ctypes
    from ctypes import wintypes
    import msvcrt

    class _Overlapped(ctypes.Structure):
        _fields_ = [
            ("Internal", ctypes.c_size_t),
            ("InternalHigh", ctypes.c_size_t),
            ("Offset", wintypes.DWORD),
            ("OffsetHigh", wintypes.DWORD),
            ("hEvent", wintypes.HANDLE),
        ]

    _kernel = ctypes.WinDLL("kernel32", use_last_error=True)
    _lock = _kernel.LockFileEx
    _lock.argtypes = [
        wintypes.HANDLE,
        wintypes.DWORD,
        wintypes.DWORD,
        wintypes.DWORD,
        wintypes.DWORD,
        ctypes.POINTER(_Overlapped),
    ]
    _lock.restype = wintypes.BOOL
    _unlock = _kernel.UnlockFileEx
    _unlock.argtypes = [
        wintypes.HANDLE,
        wintypes.DWORD,
        wintypes.DWORD,
        wintypes.DWORD,
        ctypes.POINTER(_Overlapped),
    ]
    _unlock.restype = wintypes.BOOL
else:
    import fcntl


def try_lock(handle, shared=False):
    if os.name == "nt":
        # Lock byte zero independently of the file's cursor, even on an empty file.
        flags = 1 if shared else 3  # FAIL_IMMEDIATELY, plus EXCLUSIVE_LOCK for writers
        if _lock(
            msvcrt.get_osfhandle(handle.fileno()),
            flags,
            0,
            1,
            0,
            ctypes.byref(_Overlapped()),
        ):
            return True
        code = ctypes.get_last_error()
        if code == 33:  # ERROR_LOCK_VIOLATION
            return False
        raise ctypes.WinError(code)
    try:
        fcntl.flock(
            handle, (fcntl.LOCK_SH if shared else fcntl.LOCK_EX) | fcntl.LOCK_NB
        )
        return True
    except BlockingIOError:
        return False


def lock(handle):
    if os.name == "nt":
        while not try_lock(handle):
            time.sleep(0.05)
    else:
        fcntl.flock(handle, fcntl.LOCK_EX)


def unlock(handle):
    if os.name == "nt":
        if not _unlock(
            msvcrt.get_osfhandle(handle.fileno()), 0, 1, 0, ctypes.byref(_Overlapped())
        ):
            raise ctypes.WinError(ctypes.get_last_error())
    else:
        fcntl.flock(handle, fcntl.LOCK_UN)
