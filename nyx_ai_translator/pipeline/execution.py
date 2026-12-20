"""One process identity for an execution attempt. A failed probe never grants ownership."""
from __future__ import annotations

import json
import os
from pathlib import Path
import secrets
import sys


UNKNOWN = ("Cannot verify the original worker. Close it or restart the computer, then check again. "
           "Stop can revoke this attempt. A request already sent may still finish.")


def _windows_process(pid: int) -> tuple[bool | None, int | None]:
    if sys.platform != "win32":
        return None, None
    import ctypes as ct
    from ctypes import wintypes as wt

    kernel = ct.WinDLL("kernel32", use_last_error=True)
    kernel.OpenProcess.restype = wt.HANDLE
    handle = wt.HANDLE(kernel.OpenProcess(0x1000 | 0x100000, False, pid))
    if not handle:
        # Access denied and exited processes both fail OpenProcess. Require a
        # complete, independent enumeration before concluding that a PID is gone.
        used = wt.DWORD()
        ids = (wt.DWORD * 65536)()
        size = ct.sizeof(ids)
        if kernel.K32EnumProcesses(ids, size, ct.byref(used)) and 0 < used.value < size:
            if pid not in ids[:used.value // ct.sizeof(wt.DWORD)]:
                return False, None
        return None, None
    try:
        status = kernel.WaitForSingleObject(handle, 0)
        if status == 0:
            return False, None
        times = (ct.c_uint64 * 4)()
        if status == 258 and kernel.GetProcessTimes(handle, *(ct.byref(times, i * 8) for i in range(4))):
            return True, times[0]
        return None, None
    finally:
        kernel.CloseHandle(handle)


def probe(pid: int) -> tuple[bool | None, int | None]:
    if pid == -1:  # in-process launcher used by offline hosts
        return True, None
    if pid <= 0:
        return None, None
    try:
        if sys.platform == "win32":
            return _windows_process(pid)
        os.kill(pid, 0)
        if sys.platform.startswith("linux"):
            fields = Path(f"/proc/{pid}/stat").read_bytes().rsplit(b") ", 1)[1].split()
            return fields[0] != b"Z", int(fields[19])
        return True, None
    except ProcessLookupError:
        return False, None
    except (OSError, ValueError, IndexError, OverflowError, AttributeError):
        return None, None


def identity(*, launch: bool = False, pid: int | None = None, token: str | None = None) -> str:
    pid = pid or os.getpid()
    return json.dumps(dict(token=token or secrets.token_hex(16), pid=pid,
                           birth=probe(pid)[1], launch=launch), separators=(",", ":"))


def alive(owner: str) -> bool | None:
    try:
        saved = json.loads(owner)
        live, birth = probe(int(saved["pid"]))
        if live and saved["birth"] is not None:
            return None if birth is None else birth == saved["birth"]
        return live
    except (ValueError, KeyError, TypeError):
        return None
