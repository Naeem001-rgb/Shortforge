"""Store and retrieve ShortForge's per-vault encryption keys in the login Keychain."""

import ctypes
from ctypes import c_char_p, c_uint32, c_void_p, POINTER
from functools import lru_cache


@lru_cache(maxsize=1)
def _security():
    lib = ctypes.CDLL("/System/Library/Frameworks/Security.framework/Security")
    lib.SecKeychainAddGenericPassword.argtypes = [
        c_void_p,
        c_uint32,
        c_char_p,
        c_uint32,
        c_char_p,
        c_uint32,
        c_char_p,
        POINTER(c_void_p),
    ]
    lib.SecKeychainAddGenericPassword.restype = ctypes.c_int32
    lib.SecKeychainFindGenericPassword.argtypes = [
        c_void_p,
        c_uint32,
        c_char_p,
        c_uint32,
        c_char_p,
        POINTER(c_uint32),
        POINTER(c_void_p),
        POINTER(c_void_p),
    ]
    lib.SecKeychainFindGenericPassword.restype = ctypes.c_int32
    lib.SecKeychainItemFreeContent.argtypes = [c_void_p, c_void_p]
    lib.SecKeychainItemFreeContent.restype = ctypes.c_int32
    return lib


_SERVICE = b"ShortForge desktop vault"


def save(identity: str, key: bytes) -> None:
    account = identity.encode("ascii")
    rc = _security().SecKeychainAddGenericPassword(
        None, len(_SERVICE), _SERVICE, len(account), account, len(key), key, None
    )
    if rc:
        raise RuntimeError(
            "ShortForge could not save a key in the macOS login Keychain."
        )


def read(identity: str) -> bytes:
    account = identity.encode("ascii")
    length, value = c_uint32(), c_void_p()
    lib = _security()
    rc = lib.SecKeychainFindGenericPassword(
        None,
        len(_SERVICE),
        _SERVICE,
        len(account),
        account,
        ctypes.byref(length),
        ctypes.byref(value),
        None,
    )
    if rc:
        raise RuntimeError(
            "Unlock the macOS login Keychain to restore your ShortForge sign-in."
        )
    try:
        if length.value != 44 or not value.value:
            raise RuntimeError("The saved ShortForge Keychain item is damaged.")
        return ctypes.string_at(value, length.value)
    finally:
        lib.SecKeychainItemFreeContent(None, value)
