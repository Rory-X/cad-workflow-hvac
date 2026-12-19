"""Candidate for timing tests ONLY. No registration, document access, job creation or action path.

Windows Tool Help API (Microsoft Learn, tlhelp32.h: PROCESSENTRY32W,
CreateToolhelp32Snapshot, Process32FirstW, Process32NextW). Enumerate from a
fresh process snapshot, never cache identities or retain other applications' names.
"""

import ctypes as c
from ctypes import wintypes as w
import psutil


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
    # Independent current process object, not process_iter's cache. Candidate only.
    proc = psutil.Process(pid)
    check(proc.pid == pid and proc.name().casefold() == "acad.exe" and proc.is_running(), "not running")
    return int(round(proc.create_time() * 1000))


def checked_stamp(pid, expected_start):
    check(type(expected_start) is int and expected_start > 0, "bad start time")
    unique(scan(), pid)
    check(probe(pid) == expected_start, "identity changed before second snapshot")
    unique(scan(), pid)
    check(probe(pid) == expected_start, "identity changed after second snapshot")
    return expected_start
