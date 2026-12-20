"""Narrow Win32 handle operations for pinned removal and process leases."""

from __future__ import annotations

from collections.abc import Callable
import ctypes as ct
import os
from ctypes import wintypes as wt
from functools import cache
from pathlib import Path
import stat
import sys
from typing import NamedTuple


class _FileInfo(ct.Structure):
    _fields_ = [
        ("attributes", wt.DWORD), ("created", wt.FILETIME), ("accessed", wt.FILETIME),
        ("modified", wt.FILETIME), ("volume", wt.DWORD), ("size_high", wt.DWORD),
        ("size_low", wt.DWORD), ("links", wt.DWORD), ("index_high", wt.DWORD),
        ("index_low", wt.DWORD),
    ]


class _FileBasicInfo(ct.Structure):
    _fields_ = [
        ("created", ct.c_int64), ("accessed", ct.c_int64),
        ("modified", ct.c_int64), ("changed", ct.c_int64), ("attributes", wt.DWORD),
    ]


class _Overlapped(ct.Structure):
    _fields_ = [
        ("internal", ct.c_size_t), ("high", ct.c_size_t), ("offset", wt.DWORD),
        ("offset_high", wt.DWORD), ("event", wt.HANDLE),
    ]


class FileIdentity(NamedTuple):
    device: int
    inode: int
    directory: bool
    size: int
    modified_ns: int


@cache
def _api() -> ct.CDLL:
    if sys.platform != "win32":
        raise NotImplementedError
    dll = ct.WinDLL("kernel32", use_last_error=True)
    dll.CreateFileW.argtypes = [wt.LPCWSTR, wt.DWORD, wt.DWORD, wt.LPVOID,
                                wt.DWORD, wt.DWORD, wt.HANDLE]
    dll.CreateFileW.restype = wt.HANDLE
    dll.GetFileInformationByHandle.argtypes = [wt.HANDLE, ct.POINTER(_FileInfo)]
    dll.GetFileInformationByHandleEx.argtypes = [wt.HANDLE, ct.c_int, wt.LPVOID, wt.DWORD]
    dll.SetFileInformationByHandle.argtypes = [wt.HANDLE, ct.c_int, wt.LPVOID, wt.DWORD]
    dll.CloseHandle.argtypes = [wt.HANDLE]
    dll.LockFileEx.argtypes = [wt.HANDLE, wt.DWORD, wt.DWORD, wt.DWORD, wt.DWORD,
                               ct.POINTER(_Overlapped)]
    return dll


def _error() -> OSError:
    if sys.platform == "win32":
        return ct.WinError(ct.get_last_error())
    raise NotImplementedError


def lock(fd: int, exclusive: bool, wait: bool) -> None:
    if sys.platform != "win32":
        raise NotImplementedError
    import msvcrt
    # Reserve a byte beyond the bounded registration data. Close releases it.
    region = _Overlapped(offset=0x7FFFFFFF)
    flags = (0 if wait else 1) | (2 if exclusive else 0)  # FAIL_IMMEDIATELY | EXCLUSIVE_LOCK
    if not _api().LockFileEx(msvcrt.get_osfhandle(fd), flags, 0, 1, 0, ct.byref(region)):
        raise _error()


def pin(path: Path, *, deleting: bool, directory: bool) -> int:
    # An attributes-only directory handle does not participate in delete
    # sharing. FILE_LIST_DIRECTORY is essential to prevent renames.
    access = (0x81 if directory or not deleting else 0x80) | (0x10000 if deleting else 0)
    share = 3 if directory else 1  # never share DELETE, nor WRITE for a file
    flags = 0x02000000 | 0x00200000  # BACKUP_SEMANTICS | OPEN_REPARSE_POINT
    handle = _api().CreateFileW(str(path), access, share, None, 3, flags, None)
    if handle == wt.HANDLE(-1).value:
        raise _error()
    return int(handle)


def inspect(handle: int, *, stage: bool = False) -> FileIdentity:
    info = _FileInfo()
    if not _api().GetFileInformationByHandle(handle, ct.byref(info)):
        raise _error()
    directory = bool(info.attributes & stat.FILE_ATTRIBUTE_DIRECTORY)
    if (info.attributes & stat.FILE_ATTRIBUTE_REPARSE_POINT
            or (not directory and info.links != 1 and not (stage and info.links == 2))):
        raise ValueError("Unsafe managed entry")
    volume, inode = info.volume, info.index_high << 32 | info.index_low
    if sys.version_info >= (3, 12):
        # Match the metadata used by CPython's Windows stat. DrivePool can
        # return different last-write times from the legacy handle query
        # and FileBasicInfo even on the same handle before any rename.
        basic = _FileBasicInfo()
        if not _api().GetFileInformationByHandleEx(handle, 0, ct.byref(basic), ct.sizeof(basic)):
            raise _error()
        ticks = basic.modified
        # FILE_ID_INFO has a 64-bit volume and 128-bit ID.
        file_id = (ct.c_uint64 * 3)()
        if _api().GetFileInformationByHandleEx(wt.HANDLE(handle), 18, ct.byref(file_id), 24):
            volume, inode = file_id[0], file_id[1] | file_id[2] << 64
        else:
            # Some SMB servers reject FileIdInfo. Keep this handle's legacy
            # identity and FileBasicInfo time. Callers still require an exact match.
            error = _error()
            if getattr(error, "winerror", None) != 87 or inode == 0xFFFFFFFFFFFFFFFF:
                raise error
    else:
        ticks = (info.modified.dwHighDateTime << 32) | info.modified.dwLowDateTime
    if not inode:
        raise ValueError("Unsafe managed entry")
    return FileIdentity(
        volume, inode, directory,
        0 if directory else info.size_high << 32 | info.size_low,
        0 if directory else (ticks - 116444736000000000) * 100,
    )


def track_publication(source: Path, destination: Path, expected: tuple[int, int],
                      publish: Callable[[Path, Path], None], *, directory: bool = False) -> os.stat_result:
    """Follow one opened object through a link or same-volume move.

    DrivePool can assign a different file ID on rename, including replacement.
    Only the original open handle can attest to a change of identity. Share
    READ and DELETE for the move, deny file writes, and never follow a reparse.
    """
    handle = _api().CreateFileW(str(source), 0x81, 5, None, 3, 0x02200000, None)
    if handle == wt.HANDLE(-1).value:
        raise _error()
    try:
        before = inspect(handle)
        if before.directory != directory or (before.device, before.inode) != expected:
            raise OSError("Publication stage changed")
        publish(source, destination)
        current = destination.lstat()
        after = inspect(handle, stage=True)
        if (after.device != before.device or after[2:] != before[2:]
                or (current.st_dev, current.st_ino) != (after.device, after.inode)
                or not current.st_ino or getattr(current, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT
                or (not directory and (current.st_size, current.st_mtime_ns) != (after.size, after.modified_ns))):
            raise OSError("Publication destination changed")
        return current
    finally:
        close(handle)


def dispose(handle: int) -> None:
    # FileDispositionInfoEx, DELETE | POSIX_SEMANTICS. Prefer immediate
    # unlink even when another reader still holds a delete-sharing handle.
    flags = wt.DWORD(3)
    if _api().SetFileInformationByHandle(handle, 21, ct.byref(flags), ct.sizeof(flags)):
        return
    error = _error()
    if getattr(error, "winerror", None) not in (1, 50, 87, 120):
        raise error
    # Older filesystems only implement FileDispositionInfo.
    flag = ct.c_ubyte(1)
    if not _api().SetFileInformationByHandle(handle, 4, ct.byref(flag), ct.sizeof(flag)):
        raise _error()


def close(handle: int) -> None:
    if not _api().CloseHandle(handle):
        raise _error()
