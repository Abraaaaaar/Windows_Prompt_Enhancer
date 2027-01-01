"""Windows package identity for the frozen desktop application."""

import ctypes
import os
import sys
from functools import cache
from pathlib import Path


@cache
def package_family() -> str | None:
    # A Store-installed Python interpreter can have its own unrelated identity.
    if sys.platform != "win32" or not getattr(sys, "frozen", False):
        return None
    query = ctypes.WinDLL("kernel32").GetCurrentPackageFamilyName
    query.argtypes = [ctypes.POINTER(ctypes.c_uint32), ctypes.c_wchar_p]
    query.restype = ctypes.c_long
    length = ctypes.c_uint32()
    result = query(ctypes.byref(length), None)
    if result == 15700:  # APPMODEL_ERROR_NO_PACKAGE
        return None
    if result != 122:  # ERROR_INSUFFICIENT_BUFFER
        raise ctypes.WinError(result)
    name = ctypes.create_unicode_buffer(length.value)
    result = query(ctypes.byref(length), name)
    if result:
        raise ctypes.WinError(result)
    return name.value


def local_state() -> Path | None:
    family = package_family()
    if not family:
        return None
    # Family stays stable across package version and architecture changes.
    return Path(os.environ["LOCALAPPDATA"]) / "Packages" / family / "LocalState"
