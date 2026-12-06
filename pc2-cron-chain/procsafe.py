"""procsafe - bounded, windowless child processes that cannot pile up (2026-10-23, Owner: fix #4 after the 10/23 H: drive hang).

Why: on Fri 10/23 the Card Vault USB drive (H:) failed at 12:44 AM and jammed the PC. New PowerShell / cmd windows stalled, every
check that started one waited its full timeout, and a timed-out child was not always cleaned up, so stuck powershell.exe / conhost.exe
piled up. Everything in here is stdlib only and the same file is copied into the PC2 Cron Chain, the Contract Card Vault (ccvault\\)
and the Notes Scraper (nscrape\\).

  run(cmd, timeout)      like subprocess.run(capture_output=True): ALWAYS a timeout, ALWAYS CREATE_NO_WINDOW (no console flashes),
                         and on a timeout it kills THAT child and everything below it (its own process tree only), then raises
                         subprocess.TimeoutExpired like subprocess.run does.
  kill_tree(pid)         end ONE process id that THIS code started (the pid its own Popen / multiprocessing returned) and the
                         processes below it (found by parent-process-id links only). Owner, 10/23: "close only the process IDs it
                         started itself, never anything by name" - nothing here ever selects a process by its name or command
                         line, and nothing ends a process by its image name. As an extra brake it REFUSES (never ends) this process, its parents, and
                         Excel / Command Center / Grok Bot / Explorer / Windows itself even if one somehow sat below the child.
                         Uses the Windows process list directly (Toolhelp32 + ctypes), so it works when new processes cannot start.
  own_children()         pids whose parent is THIS process (started by it) - for a bot cleaning up after itself on an abort.
  probe_path(path, ...)  "is this drive there and readable?" in a background thread with a hard time limit, so a dead USB drive
                         cannot hang the caller.
  process_list()         [(pid, parent pid, exe name)] without starting any process.
"""
from __future__ import annotations

import os
import subprocess
import threading
import time

VERSION = "1.0.0"
NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0x08000000 if os.name == "nt" else 0)

# Never ended by kill_tree, whatever their parent is (lower-case exe names).
PROTECTED = frozenset({
    "excel.exe", "command center.exe", "grok bot.exe", "explorer.exe", "system", "system idle process", "smss.exe",
    "csrss.exe", "wininit.exe", "winlogon.exe", "services.exe", "lsass.exe", "svchost.exe", "dwm.exe", "taskhostw.exe",
    "onedrive.exe", "msmpeng.exe",
})


# ----------------------------------------------------------------------------- Windows process list (no child process needed)
def process_list() -> list[tuple[int, int, str]]:
    """[(pid, parent_pid, exe_name)] for every process; [] off Windows or when the list cannot be read. Never raises."""
    if os.name != "nt":
        return []
    try:
        import ctypes
        from ctypes import wintypes

        class PROCESSENTRY32W(ctypes.Structure):
            _fields_ = [("dwSize", wintypes.DWORD), ("cntUsage", wintypes.DWORD), ("th32ProcessID", wintypes.DWORD),
                        ("th32DefaultHeapID", ctypes.c_size_t), ("th32ModuleID", wintypes.DWORD),
                        ("cntThreads", wintypes.DWORD), ("th32ParentProcessID", wintypes.DWORD),
                        ("pcPriClassBase", ctypes.c_long), ("dwFlags", wintypes.DWORD), ("szExeFile", ctypes.c_wchar * 260)]

        k32 = ctypes.WinDLL("kernel32", use_last_error=True)
        k32.CreateToolhelp32Snapshot.restype = wintypes.HANDLE
        k32.CreateToolhelp32Snapshot.argtypes = [wintypes.DWORD, wintypes.DWORD]
        k32.Process32FirstW.argtypes = [wintypes.HANDLE, ctypes.POINTER(PROCESSENTRY32W)]
        k32.Process32NextW.argtypes = [wintypes.HANDLE, ctypes.POINTER(PROCESSENTRY32W)]
        k32.CloseHandle.argtypes = [wintypes.HANDLE]
        snap = k32.CreateToolhelp32Snapshot(0x00000002, 0)  # TH32CS_SNAPPROCESS
        if not snap or snap == ctypes.c_void_p(-1).value:
            return []
        out = []
        try:
            e = PROCESSENTRY32W()
            e.dwSize = ctypes.sizeof(PROCESSENTRY32W)
            ok = k32.Process32FirstW(snap, ctypes.byref(e))
            while ok:
                out.append((int(e.th32ProcessID), int(e.th32ParentProcessID), str(e.szExeFile)))
                ok = k32.Process32NextW(snap, ctypes.byref(e))
        finally:
            k32.CloseHandle(snap)
        return out
    except Exception:  # noqa: BLE001
        return []


def _k32():
    import ctypes
    from ctypes import wintypes

    k32 = ctypes.WinDLL("kernel32", use_last_error=True)
    k32.OpenProcess.restype = wintypes.HANDLE
    k32.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
    k32.CloseHandle.argtypes = [wintypes.HANDLE]
    k32.TerminateProcess.argtypes = [wintypes.HANDLE, wintypes.UINT]
    k32.GetProcessTimes.argtypes = [wintypes.HANDLE] + [ctypes.POINTER(wintypes.FILETIME)] * 4
    return k32


def created_at(pid: int) -> float | None:
    """Process start time (epoch seconds) or None. Read-only."""
    if os.name != "nt" or pid <= 0:
        return None
    try:
        import ctypes
        from ctypes import wintypes

        k32 = _k32()
        h = k32.OpenProcess(0x1000, False, int(pid))  # PROCESS_QUERY_LIMITED_INFORMATION
        if not h:
            return None
        try:
            c, e, k, u = (wintypes.FILETIME() for _ in range(4))
            if not k32.GetProcessTimes(h, ctypes.byref(c), ctypes.byref(e), ctypes.byref(k), ctypes.byref(u)):
                return None
            ft = (c.dwHighDateTime << 32) | c.dwLowDateTime
            return ft / 1e7 - 11644473600.0
        finally:
            k32.CloseHandle(h)
    except Exception:  # noqa: BLE001
        return None


def _terminate(pid: int) -> bool:
    if os.name != "nt":
        try:
            import signal

            os.kill(pid, signal.SIGKILL)
            return True
        except OSError:
            return False
    try:
        k32 = _k32()
        h = k32.OpenProcess(0x0001 | 0x1000, False, int(pid))  # PROCESS_TERMINATE | QUERY_LIMITED
        if not h:
            return False
        try:
            return bool(k32.TerminateProcess(h, 1))
        finally:
            k32.CloseHandle(h)
    except Exception:  # noqa: BLE001
        return False


def _ancestors(procs: list[tuple[int, int, str]], pid: int) -> set[int]:
    parent = {p: pp for p, pp, _ in procs}
    out, cur = set(), pid
    while cur and cur not in out:
        out.add(cur)
        cur = parent.get(cur, 0)
    return out


def tree_of(pid: int, procs: list[tuple[int, int, str]] | None = None, started=created_at) -> list[tuple[int, str]]:
    """[(pid, exe)] of `pid` and its descendants, deepest first (children are ended before their parent). A 'child' that started
    BEFORE its parent is a recycled process id, not a real child, and is left out."""
    procs = process_list() if procs is None else procs
    names = {p: n for p, _, n in procs}
    kids: dict[int, list[int]] = {}
    for p, pp, _ in procs:
        if p != pp:
            kids.setdefault(pp, []).append(p)
    order, seen, stack = [], set(), [int(pid)]
    while stack:
        cur = stack.pop()
        if cur in seen:
            continue
        seen.add(cur)
        order.append(cur)
        t_parent = started(cur)
        for k in kids.get(cur, []):
            t_kid = started(k)
            if t_parent is not None and t_kid is not None and t_kid + 1.0 < t_parent:
                continue
            stack.append(k)
    return [(p, names.get(p, "")) for p in reversed(order)]


def kill_tree(pid: int, procs: list[tuple[int, int, str]] | None = None, *, include_root: bool = True, terminate=_terminate,
              started=created_at) -> list[int]:
    """End `pid` (a process THIS code started and recorded) and its descendants. include_root=False ends only what is below it
    (a worker that already exited). Returns the pids ended. Selection is by pid / parent pid only - never by name. Never raises."""
    try:
        pid = int(pid)
        if pid <= 0:
            return []
        procs = process_list() if procs is None else procs
        mine = _ancestors(procs, os.getpid()) | {os.getpid()}
        if pid in mine:   # never this process or one of its parents (that would end the caller itself)
            return []
        if not procs:   # no list (not Windows / list failed): the child itself only
            return [pid] if include_root and terminate(pid) else []
        ended = []
        for p, name in tree_of(pid, procs, started):
            if p in mine or name.lower() in PROTECTED or (p == pid and not include_root):
                continue   # PROTECTED is a refusal list only: it can stop a kill, it never selects one
            if terminate(p):
                ended.append(p)
        return ended
    except Exception:  # noqa: BLE001
        return []


def own_children(procs: list[tuple[int, int, str]] | None = None, started=created_at) -> list[int]:
    """Pids started by THIS process (parent pid == ours, and not older than us - an older one is a recycled pid)."""
    procs = process_list() if procs is None else procs
    me = os.getpid()
    t_me = started(me)
    out = []
    for p, pp, _ in procs:
        if pp == me and p != me:
            t = started(p)
            if t_me is not None and t is not None and t + 1.0 < t_me:
                continue
            out.append(p)
    return out


# ----------------------------------------------------------------------------- bounded child processes
def run(cmd, timeout: float, *, cwd=None, env=None, input=None, text: bool = True, encoding=None, errors=None,
        creationflags: int = 0, stdout=subprocess.PIPE, stderr=subprocess.PIPE) -> subprocess.CompletedProcess:
    """subprocess.run(cmd, capture_output=True, timeout=timeout) that never opens a window and never leaves its child behind:
    on a timeout the child's whole tree is ended (kill_tree) before TimeoutExpired is raised. stdin is closed (DEVNULL) unless
    `input` is given, so a child can never sit waiting for keyboard input."""
    if timeout is None or float(timeout) <= 0:
        raise ValueError("procsafe.run needs a timeout")
    kw = {"cwd": cwd, "env": env, "stdout": stdout, "stderr": stderr,
          "stdin": subprocess.PIPE if input is not None else subprocess.DEVNULL,
          "creationflags": int(creationflags) | NO_WINDOW}
    if text or encoding or errors:
        kw.update(text=True, encoding=encoding, errors=errors)
    p = subprocess.Popen(cmd, **kw)
    try:
        out, err = p.communicate(input, timeout=timeout)
    except subprocess.TimeoutExpired:
        kill_tree(p.pid)
        try:
            p.kill()
        except Exception:  # noqa: BLE001
            pass
        try:
            out, err = p.communicate(timeout=5)
        except Exception:  # noqa: BLE001  a grandchild may still hold the pipe - do not wait on it
            out, err = None, None
        raise subprocess.TimeoutExpired(cmd, timeout, output=out, stderr=err) from None
    except BaseException:
        kill_tree(p.pid)
        raise
    return subprocess.CompletedProcess(cmd, p.returncode, out, err)


# ----------------------------------------------------------------------------- drive probe that cannot hang the caller
def probe_path(path: str, timeout: float = 20.0, read_file: str | None = None, list_dir: bool = True) -> tuple[bool, str]:
    """(ok, plain-English detail). Checks in a daemon thread: the folder exists, can be listed, and (optional) `read_file` gives
    its first bytes. If the drive does not answer within `timeout` seconds the answer is (False, 'did not answer ...') and the
    caller carries on - the stuck thread is abandoned (it is a daemon, it cannot keep the program alive)."""
    box: dict = {}

    def work():
        t0 = time.time()
        try:
            if not os.path.isdir(path):
                box["r"] = (False, f"{path} is not there (drive not connected or not readable)")
                return
            if list_dir:
                n = len(os.listdir(path))
            else:
                n = -1
            if read_file:
                with open(read_file, "rb") as fh:
                    fh.read(512)
            box["r"] = (True, f"{path} readable in {time.time() - t0:.1f}s" + (f" ({n} entries)" if n >= 0 else "")
                        + (f", read {os.path.basename(read_file)}" if read_file else ""))
        except OSError as exc:
            box["r"] = (False, f"{path} gave an error: {type(exc).__name__}: {exc}"[:240])
        except Exception as exc:  # noqa: BLE001
            box["r"] = (False, f"{path} check failed: {type(exc).__name__}: {exc}"[:240])

    th = threading.Thread(target=work, name=f"probe {path}", daemon=True)
    th.start()
    th.join(timeout)
    if th.is_alive():
        return False, f"{path} did not answer within {timeout:g}s (the drive is hung or failing)"
    return box.get("r", (False, f"{path} check gave no answer"))


# ----------------------------------------------------------------------------- mid-run stall watch (a dead drive blocks the main thread)
class StallWatch:
    """Background thread for a bot's nightly run. The run calls tick() from its main loop (every update). If no tick arrives for
    `stall_s` seconds the main thread is stuck - on 10/23 it sat in a write to the dying H: drive from 12:44 to 2:00 AM. Then the
    drive is probed (with its own time limit): if the drive does not answer, on_stall(reason) is called ONCE, from this thread,
    to stop the run cleanly (the bot's own callback: C: log, release its lock, alert, end its OWN child processes, exit).
    A stall while the drive answers is only reported through on_note(reason) (once) - something else is slow."""

    def __init__(self, drive_root: str, stall_s: float, on_stall, on_note=None, probe=None, poll_s: float = 15.0,
                 clock=time.time):
        self.root, self.stall_s, self.on_stall, self.on_note = drive_root, float(stall_s), on_stall, on_note
        self.probe = probe or (lambda: probe_path(drive_root, 20.0))
        self.poll_s, self.clock = float(poll_s), clock
        self.last = clock()
        self.fired = self.noted = False
        self._stop = threading.Event()
        self._t: threading.Thread | None = None

    def tick(self, *_a) -> None:
        self.last = self.clock()
        self.noted = False

    def check_once(self) -> str:
        """One look (the thread calls this every poll_s). Returns '' / 'noted' / 'fired'. Tests call it directly."""
        if self.fired:
            return "fired"
        idle = self.clock() - self.last
        if idle < self.stall_s:
            return ""
        ok, detail = self.probe()
        if ok:
            if not self.noted and self.on_note:
                self.noted = True
                self.on_note(f"no progress for {idle / 60:.0f} min but {self.root} still answers ({detail})")
            return "noted"
        self.fired = True
        self.on_stall(f"no progress for {idle / 60:.0f} min and {detail}")
        return "fired"

    def _loop(self) -> None:
        while not self._stop.wait(self.poll_s):
            try:
                if self.check_once() == "fired":
                    return
            except Exception:  # noqa: BLE001  a watch must never crash the run
                pass

    def __enter__(self):
        self._t = threading.Thread(target=self._loop, name="stall-watch", daemon=True)
        self._t.start()
        return self

    def __exit__(self, *exc):
        self._stop.set()
