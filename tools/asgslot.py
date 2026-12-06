"""A machine-wide queue for assetgen.exe. Every tool that starts it (bpbuild, the suites, btdecomp...) goes through
run() or slot(), so at most SLOTS AssetGen processes run at once across every process and checkout, and each runs at
below-normal priority. Several agents' builds and suites at once used to start 16 or more and starve the machine.

A slot is one of SLOTS named mutexes (Local\\ElytrasAssetGenSlot<i>). Windows hands a mutex whose owner died to the next
waiter (WAIT_ABANDONED), so a killed tool never leaks a slot. A mutex belongs to the thread that took it: take and give
back a slot on the same thread, as run() and slot() do. ASSETGEN_SLOTS sets the count (default: a quarter of the CPUs);
every process should agree on it. On a platform other than Windows this is plain subprocess.run.

    python asgslot.py          the slots and which are free right now
    python asgslot.py --govern the same cap on every assetgen.exe, gated or not (a worktree's older tools, a scratch
                               script): the SLOTS oldest run, the rest are suspended until one ahead of them exits.
                               Only one runs at a time. It resumes them when it stops; one killed outright leaves them
                               suspended until the next --govern or --resume.
    python asgslot.py --resume resumes every assetgen.exe (run it only with no governor running)
"""
import contextlib
import os
import subprocess
import sys
import threading

SLOTS = max(1, min(64, int(os.environ.get("ASSETGEN_SLOTS") or (os.cpu_count() or 4) // 4)))
BELOW_NORMAL = 0x00004000       # BELOW_NORMAL_PRIORITY_CLASS
_WAIT_ABANDONED, _INFINITE = 0x80, 0xFFFFFFFF
_lock, _handles = threading.Lock(), None

if os.name == "nt":
    import ctypes
    from ctypes import wintypes
    _k32 = ctypes.WinDLL("kernel32", use_last_error=True)
    _k32.CreateMutexW.restype = wintypes.HANDLE
    _k32.CreateMutexW.argtypes = [ctypes.c_void_p, wintypes.BOOL, wintypes.LPCWSTR]
    _k32.WaitForMultipleObjects.restype = wintypes.DWORD
    _k32.WaitForMultipleObjects.argtypes = [wintypes.DWORD, ctypes.POINTER(wintypes.HANDLE), wintypes.BOOL, wintypes.DWORD]
    _k32.ReleaseMutex.argtypes = [wintypes.HANDLE]


def _slots():
    global _handles
    with _lock:
        if _handles is None:
            hs = [_k32.CreateMutexW(None, False, "Local\\ElytrasAssetGenSlot%d" % i) for i in range(SLOTS)]
            if not all(hs):
                raise OSError("asgslot: CreateMutexW failed (%d)" % ctypes.get_last_error())
            _handles = (wintypes.HANDLE * SLOTS)(*hs)
        return _handles


def _take(timeout_ms):
    """The index of the slot this thread took, or None when none freed up within timeout_ms."""
    r = _k32.WaitForMultipleObjects(SLOTS, _slots(), False, timeout_ms)
    if r < SLOTS: return r
    if _WAIT_ABANDONED <= r < _WAIT_ABANDONED + SLOTS: return r - _WAIT_ABANDONED
    if r == 0x102: return None      # WAIT_TIMEOUT
    raise OSError("asgslot: WaitForMultipleObjects returned %#x (%d)" % (r, ctypes.get_last_error()))


@contextlib.contextmanager
def slot():
    """Holds one AssetGen slot for the with-block, waiting for one (and saying so once) when all are taken."""
    if os.name != "nt":
        yield
        return
    i = _take(0)
    if i is None:
        print("asgslot: all %d AssetGen slots busy, waiting" % SLOTS, file=sys.stderr, flush=True)
        i = _take(_INFINITE)
    try:
        yield
    finally:
        _k32.ReleaseMutex(_slots()[i])


def run(cmd, **kw):
    """subprocess.run(cmd, **kw) in an AssetGen slot, below normal priority."""
    if os.name == "nt":
        kw["creationflags"] = kw.get("creationflags", 0) | BELOW_NORMAL
    with slot():
        return subprocess.run(cmd, **kw)




def _assetgens():
    """Every running assetgen.exe as (creation time, pid, handle), oldest first. The caller closes the handles."""
    class PE(ctypes.Structure):
        _fields_ = [("dwSize", wintypes.DWORD), ("cntUsage", wintypes.DWORD), ("th32ProcessID", wintypes.DWORD),
                    ("th32DefaultHeapID", ctypes.c_void_p), ("th32ModuleID", wintypes.DWORD),
                    ("cntThreads", wintypes.DWORD), ("th32ParentProcessID", wintypes.DWORD),
                    ("pcPriClassBase", ctypes.c_long), ("dwFlags", wintypes.DWORD), ("szExeFile", ctypes.c_wchar * 260)]
    _k32.CreateToolhelp32Snapshot.restype = wintypes.HANDLE
    _k32.OpenProcess.restype = wintypes.HANDLE
    snap, pe, found = _k32.CreateToolhelp32Snapshot(2, 0), PE(), []     # TH32CS_SNAPPROCESS
    pe.dwSize = ctypes.sizeof(PE)
    ok = _k32.Process32FirstW(wintypes.HANDLE(snap), ctypes.byref(pe))
    while ok:
        if pe.szExeFile.lower() == "assetgen.exe":
            # PROCESS_SUSPEND_RESUME | PROCESS_SET_INFORMATION | PROCESS_QUERY_LIMITED_INFORMATION
            h = _k32.OpenProcess(0x0800 | 0x0200 | 0x1000, False, pe.th32ProcessID)
            t = (wintypes.FILETIME * 4)()
            if h and _k32.GetProcessTimes(wintypes.HANDLE(h), *[ctypes.byref(x) for x in t]):
                found.append(((t[0].dwHighDateTime << 32) | t[0].dwLowDateTime, pe.th32ProcessID, h))
            elif h:
                _k32.CloseHandle(wintypes.HANDLE(h))
        ok = _k32.Process32NextW(wintypes.HANDLE(snap), ctypes.byref(pe))
    _k32.CloseHandle(wintypes.HANDLE(snap))
    return sorted(found)


def _resume_all():
    """Resumes every assetgen.exe all the way. Only a governor suspends them, so with none running any suspended one
    is a dead governor's leftover. A process's suspend count can be above one (two governors once overlapped), and a
    resume past zero does nothing, so each gets a few."""
    for c, pid, h in _assetgens():
        for _ in range(8):
            ctypes.windll.ntdll.NtResumeProcess(wintypes.HANDLE(h))
        _k32.CloseHandle(wintypes.HANDLE(h))


def govern(poll=0.5):
    """Lets the SLOTS oldest assetgen.exe run and keeps every newer one suspended, below normal priority, until it moves
    up. The oldest set only changes when one exits, so nothing is suspended and resumed back and forth."""
    import time
    nt = ctypes.windll.ntdll
    # One governor at a time: a second would suspend the same processes again and leave them frozen when it exits.
    _k32.GetLastError.restype = wintypes.DWORD
    _governor = _k32.CreateMutexW(None, True, "Local\\ElytrasAssetGenGovernor")
    if not _governor or ctypes.get_last_error() == 183:     # ERROR_ALREADY_EXISTS
        return "asgslot: a governor is already running"
    _resume_all()
    held = set()        # (creation, pid) of the processes this governor suspended, once each
    try:        # started detached (scripts-alias background), stdout may be a dead handle: the message is optional
        print("asgslot: governing assetgen.exe, %d at a time (Ctrl+C resumes all)" % SLOTS, flush=True)
    except (OSError, ValueError, AttributeError):
        pass
    try:
        while True:
            procs = _assetgens()
            for n, (c, pid, h) in enumerate(procs):
                k, hh = (c, pid), wintypes.HANDLE(h)
                _k32.SetPriorityClass(hh, BELOW_NORMAL)
                if n < SLOTS and k in held:
                    nt.NtResumeProcess(hh); held.discard(k)
                elif n >= SLOTS and k not in held:
                    nt.NtSuspendProcess(hh); held.add(k)
                _k32.CloseHandle(hh)
            held &= {(c, pid) for c, pid, _ in procs}
            time.sleep(poll)
    except KeyboardInterrupt:
        pass
    finally:
        for c, pid, h in _assetgens():
            if (c, pid) in held:
                nt.NtResumeProcess(wintypes.HANDLE(h))
            _k32.CloseHandle(wintypes.HANDLE(h))


if __name__ == "__main__":
    if os.name != "nt": sys.exit("asgslot: Windows only")
    if "--govern" in sys.argv: sys.exit(govern())
    if "--resume" in sys.argv: sys.exit(_resume_all())
    free = []
    _k32.WaitForSingleObject.argtypes = [wintypes.HANDLE, wintypes.DWORD]
    for i in range(SLOTS):      # probe each on its own: take it if free, give it straight back
        h = _slots()[i]
        r = _k32.WaitForSingleObject(h, 0)
        if r in (0, _WAIT_ABANDONED):
            free.append(i)
            _k32.ReleaseMutex(h)
    print("%d slots (ASSETGEN_SLOTS), %d free now" % (SLOTS, len(free)))
