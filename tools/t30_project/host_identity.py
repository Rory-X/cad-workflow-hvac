import os
"""Identity check only. Not a permission, license, document or quiescence check.

Windows Tool Help API (Microsoft Learn, tlhelp32.h: PROCESSENTRY32W,
CreateToolhelp32Snapshot, Process32FirstW, Process32NextW). Enumerate from a
fresh process snapshot, never cache identities or retain other applications' names.
"""

import ctypes as c
from ctypes import wintypes as w
from pathlib import Path
from math import isfinite
import psutil

IMAGE = Path(os.environ.get("AUTOCAD_EXE", str(Path(os.environ.get("AUTOCAD_INSTALL_ROOT", "")) / "acad.exe")))
VERSION = "1.16.0"


class Entry(c.Structure):
    _fields_ = [
        ("dwSize", w.DWORD),
        ("cntUsage", w.DWORD),
        ("th32ProcessID", w.DWORD),
        ("th32DefaultHeapID", c.c_size_t),
        ("th32ModuleID", w.DWORD),
        ("cntThreads", w.DWORD),
        ("th32ParentProcessID", w.DWORD),
        ("pcPriClassBase", w.LONG),
        ("dwFlags", w.DWORD),
        ("szExeFile", w.WCHAR * 260),
    ]


def check(ok, message):
    if not ok:
        raise ValueError(message)


SNAP_PROCESS = 2
ERROR_NO_MORE_FILES = 18
INVALID_HANDLE_VALUE = w.HANDLE(-1).value
_K = c.WinDLL("kernel32", use_last_error=True)
_snap = _K.CreateToolhelp32Snapshot
_snap.argtypes = [w.DWORD, w.DWORD]
_snap.restype = w.HANDLE
_first = _K.Process32FirstW
_next = _K.Process32NextW
for _fn in (_first, _next):
    _fn.argtypes = [w.HANDLE, c.POINTER(Entry)]
    _fn.restype = w.BOOL
_close = _K.CloseHandle
_close.argtypes = [w.HANDLE]
_close.restype = w.BOOL


def scan():
    """Keep only acad.exe PID/thread pairs. Partial lists are not usable."""
    check(c.sizeof(Entry) == (568 if c.sizeof(w.HANDLE) == 8 else 556), "unexpected Windows ABI")
    snap = _snap(SNAP_PROCESS, 0)
    if not snap or snap == INVALID_HANDLE_VALUE:
        raise c.WinError(c.get_last_error())
    hits = []
    try:
        proc = Entry()
        proc.dwSize = c.sizeof(Entry)
        if not _first(snap, c.byref(proc)):
            raise c.WinError(c.get_last_error())
        while True:
            check(proc.dwSize == c.sizeof(Entry), "unexpected process entry size")
            if proc.szExeFile.casefold() == "acad.exe":
                hits.append((proc.th32ProcessID, proc.cntThreads))
            c.set_last_error(0)
            if not _next(snap, c.byref(proc)):
                err = c.get_last_error()
                if err != ERROR_NO_MORE_FILES:
                    raise c.WinError(err)
                break
    finally:
        if not _close(snap):
            raise c.WinError(c.get_last_error())
    return hits


def unique(hits, pid):
    check(type(pid) is int and 0 < pid < 2**32, "invalid expected pid")
    ids = set()
    live = []
    for k, n in hits:
        check(
            type(k) is int and 0 < k < 2**32 and k not in ids and type(n) is int and 0 <= n < 2**32,
            "ambiguous record",
        )
        ids.add(k)
        if n > 0:
            live.append(k)
    check(live == [pid], "not exactly one matching live host")


def probe(pid):
    # Fresh process object each time. Do not cache the process, a PID or a previous challenge.
    proc = psutil.Process(pid)
    born = proc.create_time()
    check(type(born) in (float, int) and isfinite(born) and born > 0, "无有效进程启动时间")
    check(
        proc.pid == pid
        and proc.name().casefold() == "acad.exe"
        and Path(proc.exe()) == IMAGE
        and proc.is_running(),
        "非本机已核验的 AutoCAD 进程",
    )
    return born


def process_stamp(pid):
    """Two complete enumerations and independent identity probes. Keep the legacy ms ABI."""
    check(type(pid) is int and 0 < pid < 2**32, "要求刚查得的有效 PID")
    try:
        unique(scan(), pid)
        start = probe(pid)
        unique(scan(), pid)
        check(probe(pid) == start, "两次核验间宿主发生变化")
    except (OSError, psutil.Error) as ex:
        raise ValueError("无法完整核对唯一宿主，停止本次操作") from ex
    stamp = int(round(start * 1000))
    check(stamp > 0, "无有效宿主标识")
    return stamp
