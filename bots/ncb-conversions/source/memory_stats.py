"""Live system + Chrome/chromedriver memory stats (Windows-focused)."""

from __future__ import annotations

import ctypes
import ctypes.wintypes
import math
import sys
from ctypes import byref, sizeof


def _system_memory() -> dict:
    """Return total/used GB and percent via GlobalMemoryStatusEx."""
    if sys.platform != "win32":
        return {
            "system_total_gb": 0.0,
            "system_avail_gb": 0.0,
            "system_used_gb": 0.0,
            "system_percent": 0,
        }

    class MEMORYSTATUSEX(ctypes.Structure):
        _fields_ = [
            ("dwLength", ctypes.wintypes.DWORD),
            ("dwMemoryLoad", ctypes.wintypes.DWORD),
            ("ullTotalPhys", ctypes.c_uint64),
            ("ullAvailPhys", ctypes.c_uint64),
            ("ullTotalPageFile", ctypes.c_uint64),
            ("ullAvailPageFile", ctypes.c_uint64),
            ("ullTotalVirtual", ctypes.c_uint64),
            ("ullAvailVirtual", ctypes.c_uint64),
            ("ullAvailExtendedVirtual", ctypes.c_uint64),
        ]

    stat = MEMORYSTATUSEX()
    stat.dwLength = sizeof(MEMORYSTATUSEX)
    if not ctypes.windll.kernel32.GlobalMemoryStatusEx(byref(stat)):
        raise OSError("GlobalMemoryStatusEx failed")
    total = float(stat.ullTotalPhys)
    avail = float(stat.ullAvailPhys)
    used = max(0.0, total - avail)
    return {
        "system_total_gb": round(total / (1024**3), 2),
        "system_avail_gb": round(avail / (1024**3), 2),
        "system_used_gb": round(used / (1024**3), 2),
        "system_percent": int(stat.dwMemoryLoad),
    }


def _process_working_sets(names: set[str]) -> dict[str, dict]:
    """
    Sum WorkingSetSize for processes whose image name is in `names` (lowercased).
    Returns {name: {mb, count}}.
    """
    out = {n: {"mb": 0.0, "count": 0} for n in names}
    if sys.platform != "win32":
        return out

    TH32CS_SNAPPROCESS = 0x00000002
    PROCESS_QUERY_LIMITED_INFORMATION = 0x1000
    PROCESS_VM_READ = 0x0010
    INVALID_HANDLE_VALUE = ctypes.c_void_p(-1).value

    class PROCESSENTRY32W(ctypes.Structure):
        _fields_ = [
            ("dwSize", ctypes.wintypes.DWORD),
            ("cntUsage", ctypes.wintypes.DWORD),
            ("th32ProcessID", ctypes.wintypes.DWORD),
            ("th32DefaultHeapID", ctypes.POINTER(ctypes.c_ulong)),
            ("th32ModuleID", ctypes.wintypes.DWORD),
            ("cntThreads", ctypes.wintypes.DWORD),
            ("th32ParentProcessID", ctypes.wintypes.DWORD),
            ("pcPriClassBase", ctypes.c_long),
            ("dwFlags", ctypes.wintypes.DWORD),
            ("szExeFile", ctypes.c_wchar * 260),
        ]

    class PROCESS_MEMORY_COUNTERS(ctypes.Structure):
        _fields_ = [
            ("cb", ctypes.wintypes.DWORD),
            ("PageFaultCount", ctypes.wintypes.DWORD),
            ("PeakWorkingSetSize", ctypes.c_size_t),
            ("WorkingSetSize", ctypes.c_size_t),
            ("QuotaPeakPagedPoolUsage", ctypes.c_size_t),
            ("QuotaPagedPoolUsage", ctypes.c_size_t),
            ("QuotaPeakNonPagedPoolUsage", ctypes.c_size_t),
            ("QuotaNonPagedPoolUsage", ctypes.c_size_t),
            ("PagefileUsage", ctypes.c_size_t),
            ("PeakPagefileUsage", ctypes.c_size_t),
        ]

    kernel32 = ctypes.windll.kernel32
    psapi = ctypes.windll.psapi

    snap = kernel32.CreateToolhelp32Snapshot(TH32CS_SNAPPROCESS, 0)
    if snap == INVALID_HANDLE_VALUE:
        return out

    try:
        entry = PROCESSENTRY32W()
        entry.dwSize = sizeof(PROCESSENTRY32W)
        if not kernel32.Process32FirstW(snap, byref(entry)):
            return out
        while True:
            exe = (entry.szExeFile or "").lower()
            if exe in names:
                access = PROCESS_QUERY_LIMITED_INFORMATION | PROCESS_VM_READ
                h = kernel32.OpenProcess(access, False, entry.th32ProcessID)
                if h:
                    try:
                        counters = PROCESS_MEMORY_COUNTERS()
                        counters.cb = sizeof(PROCESS_MEMORY_COUNTERS)
                        if psapi.GetProcessMemoryInfo(h, byref(counters), counters.cb):
                            out[exe]["mb"] += counters.WorkingSetSize / (1024 * 1024)
                            out[exe]["count"] += 1
                    finally:
                        kernel32.CloseHandle(h)
            if not kernel32.Process32NextW(snap, byref(entry)):
                break
    finally:
        kernel32.CloseHandle(snap)

    for n in out:
        out[n]["mb"] = round(out[n]["mb"], 1)
    return out


def get_memory_stats() -> dict:
    """Snapshot for the Command Center RAM strip."""
    try:
        system = _system_memory()
        procs = _process_working_sets({"chrome.exe", "chromedriver.exe"})
        chrome = procs.get("chrome.exe", {"mb": 0.0, "count": 0})
        driver = procs.get("chromedriver.exe", {"mb": 0.0, "count": 0})
        return {
            "ok": True,
            **system,
            "chrome_mb": chrome["mb"],
            "chrome_count": chrome["count"],
            "chromedriver_mb": driver["mb"],
            "chromedriver_count": driver["count"],
        }
    except Exception as exc:  # noqa: BLE001
        return {"ok": False, "error": str(exc)}

def is_sluggish(mem: dict, prev_chrome_mb: float | None) -> bool:
    if not mem or not mem.get("ok"):
        return False
    pct = int(mem.get("system_percent") or 0)
    chrome = float(mem.get("chrome_mb") or 0)
    if pct >= 85:
        return True
    if pct >= 78:
        return True
    if prev_chrome_mb is not None and (chrome - prev_chrome_mb) >= 1200:
        return True
    return False


def is_smooth(mem: dict) -> bool:
    if not mem or not mem.get("ok"):
        return False
    return int(mem.get("system_percent") or 0) <= 70


def recommended_max_workers(mem: dict | None = None, *, per_worker_gb: float = 1.2, os_reserve_gb: float = 2.0) -> int:
    import math as _math
    mem = mem or get_memory_stats()
    if not mem.get("ok"):
        return 1
    avail = float(mem.get("system_avail_gb") or 0)
    cap = _math.floor((avail - os_reserve_gb) / per_worker_gb)
    return max(1, min(12, int(cap)))


def format_ram_strip(mem: dict, active_workers: int = 0) -> str:
    if not mem.get("ok"):
        return "RAM —"
    pct = mem.get("system_percent", "?")
    chrome = mem.get("chrome_mb", 0)
    total = mem.get("system_total_gb", "?")
    parts = [f"RAM {pct}%", f"{total} GB total", f"Chrome {chrome} MB"]
    if active_workers:
        parts.append(str(active_workers) + " worker(s)")
    return " · ".join(parts)




_cpu_last: tuple[int, int] | None = None


def get_cpu_percent() -> float:
    """System-wide CPU usage percent (Windows). First call returns 0."""
    global _cpu_last
    if sys.platform != "win32":
        return 0.0

    class FILETIME(ctypes.Structure):
        _fields_ = [
            ("dwLowDateTime", ctypes.wintypes.DWORD),
            ("dwHighDateTime", ctypes.wintypes.DWORD),
        ]

    idle, kernel, user = FILETIME(), FILETIME(), FILETIME()
    if not ctypes.windll.kernel32.GetSystemTimes(byref(idle), byref(kernel), byref(user)):
        return 0.0

    def _to_int(ft: FILETIME) -> int:
        return (int(ft.dwHighDateTime) << 32) + int(ft.dwLowDateTime)

    idle_t = _to_int(idle)
    sys_t = _to_int(kernel) + _to_int(user)
    if _cpu_last is None:
        _cpu_last = (idle_t, sys_t)
        return 0.0
    idle_delta = idle_t - _cpu_last[0]
    sys_delta = sys_t - _cpu_last[1]
    _cpu_last = (idle_t, sys_t)
    if sys_delta <= 0:
        return 0.0
    usage = 100.0 * (1.0 - (idle_delta / sys_delta))
    return round(max(0.0, min(100.0, usage)), 1)


def format_system_dashboard(
    mem: dict,
    cpu_pct: float,
    *,
    active_workers: int = 0,
    max_workers: int = 0,
    running: bool = False,
) -> str:
    if not mem.get("ok"):
        return "System telemetry unavailable"
    parts = [
        f"RAM {mem.get('system_percent', '?')}%",
        f"CPU {cpu_pct:.0f}%",
        f"Chrome {mem.get('chrome_mb', 0):.0f} MB",
    ]
    if running and active_workers:
        parts.append(f"{active_workers} active worker(s)")
    elif max_workers:
        parts.append(f"up to {max_workers} shared worker(s)")
    return " · ".join(parts)


def startup_advisory(mem: dict | None = None) -> str:
    mem = mem or get_memory_stats()
    if not mem.get("ok"):
        return "Could not read system RAM — use 1 worker to be safe."
    total = mem.get("system_total_gb", "?")
    rec = recommended_max_workers(mem)
    return f"{total} GB RAM detected — recommended max {rec} worker(s)"
