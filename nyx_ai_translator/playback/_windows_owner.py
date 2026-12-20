"""Check the Windows owner of a plain playback directory."""

from __future__ import annotations

from collections.abc import Callable
import ctypes
from ctypes import wintypes
from functools import cache
from pathlib import Path
import sys

TOKEN_USER = 1
TOKEN_GROUPS = 2
TOKEN_OWNER = 4
SE_GROUP_ENABLED = 0x04
SE_GROUP_USE_FOR_DENY_ONLY = 0x10
WIN_BUILTIN_ADMINISTRATORS_SID = 26


@cache
def _security_api() -> ctypes.CDLL:
    if sys.platform != "win32":
        raise OSError("Windows ownership check unavailable")
    security = ctypes.WinDLL("advapi32", use_last_error=True)
    security.GetFileSecurityW.argtypes = [
        wintypes.LPCWSTR, wintypes.DWORD, ctypes.c_void_p, wintypes.DWORD,
        ctypes.POINTER(wintypes.DWORD),
    ]
    return security


def _copy_sid(sid: ctypes.c_void_p) -> bytes | None:
    # The descriptor or token buffer owns this pointer. Copy before it expires.
    if not sid or not _security_api().IsValidSid(sid):
        return None
    return ctypes.string_at(sid, _security_api().GetLengthSid(sid))


def _directory_owner_sid(path: Path) -> bytes | None:
    length = wintypes.DWORD()
    owner = ctypes.c_void_p()
    defaulted = wintypes.BOOL()
    # Query only OWNER_SECURITY_INFORMATION.
    _security_api().GetFileSecurityW(str(path), 1, None, 0, ctypes.byref(length))
    if not length.value:
        return None
    descriptor = ctypes.create_string_buffer(length.value)
    if not _security_api().GetFileSecurityW(str(path), 1, descriptor, len(descriptor), ctypes.byref(length)):
        return None
    if not _security_api().GetSecurityDescriptorOwner(descriptor, ctypes.byref(owner), ctypes.byref(defaulted)):
        return None
    return _copy_sid(owner)


class _SidAndAttributes(ctypes.Structure):
    _fields_ = [("sid", ctypes.c_void_p), ("attributes", wintypes.DWORD)]


class _TokenGroups(ctypes.Structure):
    _fields_ = [("count", wintypes.DWORD), ("groups", _SidAndAttributes * 1)]


def _token_buffer(kind: int) -> ctypes.Array[ctypes.c_char] | None:
    # GetCurrentProcessToken() is the Windows pseudo-handle -4.
    token = wintypes.HANDLE(-4)
    length = wintypes.DWORD()
    _security_api().GetTokenInformation(token, kind, None, 0, ctypes.byref(length))
    if length.value < ctypes.sizeof(ctypes.c_void_p):
        return None
    data = ctypes.create_string_buffer(length.value)
    if not _security_api().GetTokenInformation(token, kind, data, len(data), ctypes.byref(length)):
        return None
    return data


def _token_sid(kind: int) -> bytes | None:
    # Both TOKEN_USER and TOKEN_OWNER begin with a SID pointer.
    data = _token_buffer(kind)
    return _copy_sid(ctypes.c_void_p.from_buffer(data)) if data is not None else None


def _group_attributes(sid: bytes) -> int:
    # TokenGroups includes deny-only groups on a filtered administrator token.
    data = _token_buffer(TOKEN_GROUPS)
    offset = _TokenGroups.groups.offset
    if data is None or len(data) < offset:
        return 0
    count = wintypes.DWORD.from_buffer(data).value
    if count > (len(data) - offset) // ctypes.sizeof(_SidAndAttributes):
        return 0
    for item in (_SidAndAttributes * count).from_buffer(data, offset):
        if item.sid and _copy_sid(ctypes.c_void_p(item.sid)) == sid:
            return int(item.attributes)
    return 0


def has_playback_owner(path: Path, default_root: Callable[[], Path]) -> bool:
    owner = _directory_owner_sid(path)
    if not owner:
        return False
    user = _token_sid(TOKEN_USER)
    if owner == user:
        return True
    administrators = _security_api().IsWellKnownSid(
        ctypes.create_string_buffer(owner), WIN_BUILTIN_ADMINISTRATORS_SID,
    )
    attributes = _group_attributes(owner) if administrators else 0
    if owner == _token_sid(TOKEN_OWNER) and (not administrators or attributes & SE_GROUP_ENABLED):
        return True

    # A filtered token proves membership only for recognizing the two
    # installer-created parents. It grants no rights on other directories.
    if not user or not attributes & (SE_GROUP_ENABLED | SE_GROUP_USE_FOR_DENY_ONLY):
        return False
    root = default_root()
    return path in (root.parent, root) and _directory_owner_sid(root.parent.parent) == user
