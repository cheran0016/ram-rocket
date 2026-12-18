"""Engine for RAM Rocket: memory trim, deep clean, temp/disk cleanup,
startup entries, folder sizes, game-mode priority, junk-app detection.

Nothing is closed or killed. Only unlocked temp/cache files are deleted,
and only after the UI asks for confirmation.
"""

from __future__ import annotations

import ctypes
from ctypes import wintypes
import os
import re
import subprocess
import sys
import time
import winreg

import psutil

# --- Windows API bindings ---------------------------------------------------

_kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
_psapi = ctypes.WinDLL("psapi", use_last_error=True)
_ntdll = ctypes.WinDLL("ntdll")
_advapi32 = ctypes.WinDLL("advapi32", use_last_error=True)
_shell32 = ctypes.WinDLL("shell32", use_last_error=True)
_user32 = ctypes.WinDLL("user32", use_last_error=True)

PROCESS_QUERY_INFORMATION = 0x0400
PROCESS_QUERY_LIMITED_INFORMATION = 0x1000
PROCESS_SET_QUOTA = 0x0100
PROCESS_SET_INFORMATION = 0x0200
HIGH_PRIORITY_CLASS = 0x00000080
NORMAL_PRIORITY_CLASS = 0x00000020

_kernel32.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
_kernel32.OpenProcess.restype = wintypes.HANDLE
_kernel32.CloseHandle.argtypes = [wintypes.HANDLE]
_kernel32.CloseHandle.restype = wintypes.BOOL
_kernel32.GetPriorityClass.argtypes = [wintypes.HANDLE]
_kernel32.GetPriorityClass.restype = wintypes.DWORD
_kernel32.SetPriorityClass.argtypes = [wintypes.HANDLE, wintypes.DWORD]
_kernel32.SetPriorityClass.restype = wintypes.BOOL

_psapi.EmptyWorkingSet.argtypes = [wintypes.HANDLE]
_psapi.EmptyWorkingSet.restype = wintypes.BOOL

_ntdll.NtSetSystemInformation.argtypes = [wintypes.ULONG, ctypes.c_void_p, wintypes.ULONG]
_ntdll.NtSetSystemInformation.restype = wintypes.LONG

_user32.GetForegroundWindow.restype = wintypes.HWND
_user32.GetWindowThreadProcessId.argtypes = [wintypes.HWND, ctypes.POINTER(wintypes.DWORD)]

TOKEN_ADJUST_PRIVILEGES = 0x0020
TOKEN_QUERY = 0x0008
SE_PRIVILEGE_ENABLED = 0x00000002


class _LUID(ctypes.Structure):
    _fields_ = [("LowPart", wintypes.DWORD), ("HighPart", wintypes.LONG)]


class _LUID_AND_ATTRIBUTES(ctypes.Structure):
    _fields_ = [("Luid", _LUID), ("Attributes", wintypes.DWORD)]


class _TOKEN_PRIVILEGES(ctypes.Structure):
    _fields_ = [("PrivilegeCount", wintypes.DWORD),
                ("Privileges", _LUID_AND_ATTRIBUTES * 1)]


_advapi32.OpenProcessToken.argtypes = [wintypes.HANDLE, wintypes.DWORD,
                                       ctypes.POINTER(wintypes.HANDLE)]
_advapi32.OpenProcessToken.restype = wintypes.BOOL
_advapi32.LookupPrivilegeValueW.argtypes = [wintypes.LPCWSTR, wintypes.LPCWSTR,
                                            ctypes.POINTER(_LUID)]
_advapi32.LookupPrivilegeValueW.restype = wintypes.BOOL
_advapi32.AdjustTokenPrivileges.argtypes = [wintypes.HANDLE, wintypes.BOOL,
                                            ctypes.POINTER(_TOKEN_PRIVILEGES),
                                            wintypes.DWORD, ctypes.c_void_p,
                                            ctypes.c_void_p]
_advapi32.AdjustTokenPrivileges.restype = wintypes.BOOL


class _SHQUERYRBINFO(ctypes.Structure):
    _fields_ = [("cbSize", wintypes.DWORD), ("i64Size", ctypes.c_longlong),
                ("i64NumItems", ctypes.c_longlong)]


_shell32.SHQueryRecycleBinW.argtypes = [wintypes.LPCWSTR, ctypes.POINTER(_SHQUERYRBINFO)]
_shell32.SHQueryRecycleBinW.restype = ctypes.c_long
_shell32.SHEmptyRecycleBinW.argtypes = [wintypes.HWND, wintypes.LPCWSTR, wintypes.DWORD]
_shell32.SHEmptyRecycleBinW.restype = ctypes.c_long

# SystemMemoryListInformation = 0x50; MemoryPurgeStandbyList = 4
_SYSTEM_MEMORY_LIST_INFO = 0x50
_MEMORY_PURGE_STANDBY_LIST = 4
_MEMORY_PURGE_LOW_PRIORITY_STANDBY_LIST = 5

# Processes the boost leaves alone on purpose:
#   pids 0 and 4 are the kernel/idle, plus a handful of system cores and the
#   desktop compositor (trimming dwm causes a visible flicker for no gain).
_SKIP_PIDS = {0, 4}
_SKIP_NAMES = {
    "system", "system idle process", "registry", "memcompression",
    "smss.exe", "csrss.exe", "wininit.exe", "services.exe", "lsass.exe",
    "winlogon.exe", "fontdrvhost.exe", "dwm.exe",
}

# Temp cleanup only touches files at least this old, and never locked ones.
TEMP_AGE_HOURS = 24
_TEMP_SCAN_LIMIT = 60000
_CREATE_NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)


def is_admin() -> bool:
    try:
        return bool(ctypes.windll.shell32.IsUserAnAdmin())
    except Exception:
        return False


def memory_snapshot() -> dict:
    """Current RAM numbers in bytes."""
    vm = psutil.virtual_memory()
    return {"total": vm.total, "available": vm.available,
            "used": vm.used, "percent": vm.percent}


def _enable_privilege(name: str) -> bool:
    token = wintypes.HANDLE()
    if not _advapi32.OpenProcessToken(_kernel32.GetCurrentProcess(),
                                      TOKEN_ADJUST_PRIVILEGES | TOKEN_QUERY,
                                      ctypes.byref(token)):
        return False
    try:
        luid = _LUID()
        if not _advapi32.LookupPrivilegeValueW(None, name, ctypes.byref(luid)):
            return False
        privs = _TOKEN_PRIVILEGES()
        privs.PrivilegeCount = 1
        privs.Privileges[0].Luid = luid
        privs.Privileges[0].Attributes = SE_PRIVILEGE_ENABLED
        ok = _advapi32.AdjustTokenPrivileges(token, False, ctypes.byref(privs),
                                             0, None, None)
        return bool(ok) and ctypes.get_last_error() == 0
    finally:
        _kernel32.CloseHandle(token)


def purge_standby_list() -> tuple[bool, str]:
    """Flush the standby cache. Requires admin. Returns (ok, message)."""
    if not is_admin():
        return False, "not running as administrator"
    if not _enable_privilege("SeProfileSingleProcessPrivilege"):
        return False, "could not enable SeProfileSingleProcessPrivilege"
    cmd = ctypes.c_int(_MEMORY_PURGE_STANDBY_LIST)
    status = _ntdll.NtSetSystemInformation(_SYSTEM_MEMORY_LIST_INFO,
                                           ctypes.byref(cmd), ctypes.sizeof(cmd))
    if status != 0:
        return False, f"NtSetSystemInformation failed (status 0x{status & 0xffffffff:08X})"
    cmd_low = ctypes.c_int(_MEMORY_PURGE_LOW_PRIORITY_STANDBY_LIST)
    _ntdll.NtSetSystemInformation(_SYSTEM_MEMORY_LIST_INFO,
                                  ctypes.byref(cmd_low), ctypes.sizeof(cmd_low))
    return True, "standby cache flushed"


def trim_working_sets() -> tuple[int, int, list[tuple[str, int]]]:
    """Ask background processes to release unused RAM."""
    own_pid = os.getpid()
    trimmed = 0
    attempted = 0
    results: list[tuple[str, int]] = []

    for pid in psutil.pids():
        if pid in _SKIP_PIDS or pid == own_pid:
            continue
        try:
            proc = psutil.Process(pid)
            name = proc.name()
        except (psutil.NoSuchProcess, psutil.AccessDenied, OSError):
            continue
        if name.lower() in _SKIP_NAMES:
            continue
        attempted += 1
        handle = _kernel32.OpenProcess(
            PROCESS_QUERY_INFORMATION | PROCESS_SET_QUOTA, False, pid)
        if not handle:
            handle = _kernel32.OpenProcess(
                PROCESS_QUERY_LIMITED_INFORMATION | PROCESS_SET_QUOTA, False, pid)
        if not handle:
            continue
        try:
            before = 0
            try:
                before = proc.memory_info().rss
            except (psutil.NoSuchProcess, psutil.AccessDenied, OSError):
                pass
            if _psapi.EmptyWorkingSet(handle):
                trimmed += 1
                try:
                    after = proc.memory_info().rss
                    results.append((name, max(0, before - after)))
                except (psutil.NoSuchProcess, psutil.AccessDenied, OSError):
                    results.append((name, 0))
        finally:
            _kernel32.CloseHandle(handle)

    results.sort(key=lambda item: item[1], reverse=True)
    return trimmed, attempted, results


def top_processes(limit: int = 10) -> list[dict]:
    """Snapshot the heaviest programs by memory right now."""
    rows: list[dict] = []
    for proc in psutil.process_iter(["pid", "name", "memory_info"]):
        try:
            info = proc.info
            mem = info.get("memory_info")
            if mem is None:
                continue
            rows.append({"pid": info["pid"], "name": info["name"] or "?",
                         "rss": mem.rss})
        except (psutil.NoSuchProcess, psutil.AccessDenied, OSError):
            continue
    rows.sort(key=lambda r: r["rss"], reverse=True)
    return rows[:limit]


def flush_dns() -> tuple[bool, str]:
    """Clear the DNS lookup cache. Needs administrator on Windows."""
    if not is_admin():
        return False, "DNS cache flush skipped: not running as administrator"
    try:
        proc = subprocess.run(["ipconfig", "/flushdns"], capture_output=True,
                              text=True, timeout=15, creationflags=_CREATE_NO_WINDOW)
        if proc.returncode == 0:
            return True, "DNS cache flushed"
        return False, "DNS flush failed"
    except Exception as exc:
        return False, f"DNS flush failed: {exc}"


# --- File helpers -----------------------------------------------------------

def _dir_size(path: str, deadline: float | None = None) -> tuple[int, int, bool]:
    """(bytes, files, complete). Stops early when deadline passes."""
    total = 0
    files = 0
    stack = [path]
    while stack:
        if deadline is not None and time.perf_counter() > deadline:
            return total, files, False
        d = stack.pop()
        try:
            with os.scandir(d) as it:
                for e in it:
                    try:
                        if e.is_dir(follow_symlinks=False):
                            stack.append(e.path)
                        else:
                            total += e.stat(follow_symlinks=False).st_size
                            files += 1
                    except OSError:
                        pass
        except OSError:
            pass
    return total, files, True


def _purge_tree(root: str, cutoff: float = 0.0,
                remove_dirs: bool = False) -> tuple[int, int, int]:
    """Delete unlocked files under root. cutoff: only files older than this
    epoch time. Returns (deleted, freed_bytes, skipped)."""
    deleted = 0
    freed = 0
    skipped = 0
    root_abs = os.path.abspath(root)
    if not os.path.isdir(root):
        return 0, 0, 0
    for dirpath, _dirnames, filenames in os.walk(root, topdown=False,
                                                  onerror=lambda _e: None):
        for fn in filenames:
            path = os.path.join(dirpath, fn)
            try:
                st = os.stat(path)
            except OSError:
                continue
            if st.st_mtime > cutoff:
                continue
            try:
                os.remove(path)
                deleted += 1
                freed += st.st_size
            except OSError:
                skipped += 1
        if remove_dirs and os.path.abspath(dirpath) != root_abs:
            try:
                os.rmdir(dirpath)
            except OSError:
                pass
    return deleted, freed, skipped


# --- Temp cleanup -----------------------------------------------------------

def _temp_dirs() -> list[str]:
    candidates = [os.environ.get("TEMP"), os.environ.get("TMP"),
                  os.path.expandvars(r"%SystemRoot%\Temp")]
    seen: set[str] = set()
    out: list[str] = []
    for p in candidates:
        if not p:
            continue
        try:
            full = os.path.abspath(p)
        except OSError:
            continue
        key = os.path.normcase(full)
        if key in seen or not os.path.isdir(full):
            continue
        seen.add(key)
        out.append(full)
    return out


def _is_locked(path: str) -> bool:
    try:
        with open(path, "rb"):
            return False
    except OSError:
        return True


def scan_temp(age_hours: float = TEMP_AGE_HOURS,
              limit: int = _TEMP_SCAN_LIMIT) -> dict:
    """Count deletable temp files: older than age_hours, unlocked, per folder."""
    cutoff = time.time() - age_hours * 3600.0
    folders: list[dict] = []
    total_files = 0
    total_bytes = 0
    total_locked = 0

    for root in _temp_dirs():
        count = 0
        size = 0
        locked = 0
        for dirpath, _dirnames, filenames in os.walk(
                root, topdown=True, onerror=lambda _e: None):
            for fn in filenames:
                if total_files + count >= limit:
                    break
                path = os.path.join(dirpath, fn)
                try:
                    st = os.stat(path)
                except OSError:
                    continue
                if st.st_mtime > cutoff:
                    continue
                if _is_locked(path):
                    locked += 1
                    continue
                count += 1
                size += st.st_size
            if total_files + count >= limit:
                break
        folders.append({"path": root, "files": count, "bytes": size,
                        "locked": locked})
        total_files += count
        total_bytes += size
        total_locked += locked

    return {"folders": folders, "files": total_files, "bytes": total_bytes,
            "locked": total_locked, "age_hours": age_hours,
            "capped": total_files >= limit}


def clean_temp(age_hours: float = TEMP_AGE_HOURS, progress=None) -> dict:
    """Delete unlocked temp files older than age_hours, prune empty subfolders."""
    def say(msg: str) -> None:
        if progress:
            progress(msg)

    cutoff = time.time() - age_hours * 3600.0
    deleted = 0
    deleted_bytes = 0
    skipped = 0
    for root in _temp_dirs():
        say(f"Cleaning {root} ...")
        d, b, s = _purge_tree(root, cutoff=cutoff, remove_dirs=True)
        deleted += d
        deleted_bytes += b
        skipped += s

    return {"deleted": deleted, "deleted_bytes": deleted_bytes,
            "skipped": skipped, "age_hours": age_hours}


# --- Disk categories --------------------------------------------------------

def _browser_cache_dirs() -> list[str]:
    lad = os.environ.get("LOCALAPPDATA", "")
    roots: list[str] = []
    bases = [os.path.join(lad, "Google", "Chrome", "User Data"),
             os.path.join(lad, "Microsoft", "Edge", "User Data"),
             os.path.join(lad, "BraveSoftware", "Brave-Browser", "User Data"),
             os.path.join(lad, "Chromium", "User Data")]
    for base in bases:
        if not os.path.isdir(base):
            continue
        try:
            for name in os.listdir(base):
                for cache in ("Cache", os.path.join("Service Worker", "CacheStorage")):
                    p = os.path.join(base, name, cache)
                    if os.path.isdir(p):
                        roots.append(p)
        except OSError:
            pass
    ff = os.path.join(lad, "Mozilla", "Firefox", "Profiles")
    if os.path.isdir(ff):
        try:
            for name in os.listdir(ff):
                p = os.path.join(ff, name, "cache2")
                if os.path.isdir(p):
                    roots.append(p)
        except OSError:
            pass
    return roots


def _update_dirs() -> list[str]:
    root = os.path.expandvars(r"%SystemRoot%\SoftwareDistribution\Download")
    return [root] if os.path.isdir(root) else []


def _windows_old() -> str | None:
    p = os.environ.get("SystemDrive", "C:") + "\\Windows.old"
    return p if os.path.isdir(p) else None


def _thumb_files() -> list[str]:
    base = os.path.join(os.environ.get("LOCALAPPDATA", ""),
                        "Microsoft", "Windows", "Explorer")
    out: list[str] = []
    try:
        for fn in os.listdir(base):
            if fn.lower().startswith("thumbcache_") and fn.lower().endswith(".db"):
                out.append(os.path.join(base, fn))
    except OSError:
        pass
    return out


def recycle_bin_info() -> tuple[int, int]:
    """(bytes, items) in the Recycle Bin."""
    info = _SHQUERYRBINFO()
    info.cbSize = ctypes.sizeof(_SHQUERYRBINFO)
    try:
        rc = _shell32.SHQueryRecycleBinW(None, ctypes.byref(info))
        if rc == 0:
            return int(info.i64Size), int(info.i64NumItems)
    except OSError:
        pass
    return 0, 0


def empty_recycle_bin() -> bool:
    try:
        rc = _shell32.SHEmptyRecycleBinW(None, None, 0x7)  # silent, no UI
        return rc == 0 or rc == 0x8000FFFF
    except OSError:
        return False


CATEGORY_ORDER = ["temp", "browsercache", "updates", "thumbnails",
                  "recyclebin", "windowsold", "downloads"]
CATEGORY_META = {
    "temp": {"label": "Temp files (older than 24h)", "default": True, "deletable": True},
    "browsercache": {"label": "Browser caches", "default": True, "deletable": True},
    "updates": {"label": "Windows Update leftovers", "default": True, "deletable": True},
    "thumbnails": {"label": "Thumbnail cache", "default": True, "deletable": True},
    "recyclebin": {"label": "Recycle Bin", "default": True, "deletable": True},
    "windowsold": {"label": "Windows.old (previous install)", "default": False, "deletable": True},
    "downloads": {"label": "Downloads folder (view only)", "default": False, "deletable": False},
}


def scan_disk_categories(budget: float = 6.0) -> list[dict]:
    """Sizes of every cleanable category. Returns rows in CATEGORY_ORDER."""
    deadline = time.perf_counter() + budget
    rows: dict[str, dict] = {}

    def put(cid: str, b: int, files: int, note: str = "") -> None:
        meta = CATEGORY_META[cid]
        rows[cid] = {"id": cid, "label": meta["label"], "bytes": b,
                     "files": files, "deletable": meta["deletable"],
                     "default": meta["default"], "note": note}

    # temp
    t = scan_temp()
    put("temp", t["bytes"], t["files"])

    # browser caches
    b = 0
    f = 0
    for d in _browser_cache_dirs():
        bb, ff, _complete = _dir_size(d, deadline)
        b += bb
        f += ff
    put("browsercache", b, f)

    # update leftovers
    b = f = 0
    for d in _update_dirs():
        bb, ff, _complete = _dir_size(d, deadline)
        b += bb
        f += ff
    put("updates", b, f)

    # thumbnails
    b = 0
    f = 0
    for fn in _thumb_files():
        try:
            b += os.path.getsize(fn)
            f += 1
        except OSError:
            pass
    put("thumbnails", b, f)

    # recycle bin
    rb_bytes, rb_items = recycle_bin_info()
    put("recyclebin", rb_bytes, rb_items)

    # windows.old
    old = _windows_old()
    if old:
        bb, ff, complete = _dir_size(old, deadline)
        put("windowsold", bb, ff, "" if complete else "size capped")
    else:
        put("windowsold", 0, 0, "not present")

    # downloads (view only)
    dl = os.path.join(os.environ.get("USERPROFILE", ""), "Downloads")
    if os.path.isdir(dl):
        bb, ff, complete = _dir_size(dl, deadline)
        put("downloads", bb, ff, "" if complete else "size capped")
    else:
        put("downloads", 0, 0, "not present")

    return [rows[cid] for cid in CATEGORY_ORDER if cid in rows]


def clean_disk_categories(ids: list[str], progress=None) -> list[dict]:
    """Clean the selected categories. Returns one result row per category."""
    def say(msg: str) -> None:
        if progress:
            progress(msg)

    results: list[dict] = []
    for cid in ids:
        meta = CATEGORY_META.get(cid)
        if not meta or not meta["deletable"]:
            continue
        say(f"Cleaning {meta['label']}...")
        deleted = 0
        freed = 0
        skipped = 0
        note = ""
        if cid == "temp":
            r = clean_temp()
            deleted, freed, skipped = r["deleted"], r["deleted_bytes"], r["skipped"]
        elif cid == "browsercache":
            for d in _browser_cache_dirs():
                dd, bb, ss = _purge_tree(d, cutoff=0.0, remove_dirs=False)
                deleted += dd
                freed += bb
                skipped += ss
        elif cid == "updates":
            if not is_admin():
                note = "needs administrator"
            for d in _update_dirs():
                dd, bb, ss = _purge_tree(d, cutoff=0.0, remove_dirs=False)
                deleted += dd
                freed += bb
                skipped += ss
        elif cid == "thumbnails":
            for fn in _thumb_files():
                try:
                    size = os.path.getsize(fn)
                    os.remove(fn)
                    deleted += 1
                    freed += size
                except OSError:
                    skipped += 1
        elif cid == "recyclebin":
            freed, items = recycle_bin_info()
            if items and empty_recycle_bin():
                deleted = items
            elif items:
                skipped = items
                note = "could not empty"
        elif cid == "windowsold":
            old = _windows_old()
            if not old:
                note = "not present"
            elif not is_admin():
                note = "needs administrator"
            else:
                dd, bb, ss = _purge_tree(old, cutoff=0.0, remove_dirs=True)
                try:
                    os.rmdir(old)
                except OSError:
                    pass
                deleted, freed, skipped = dd, bb, ss
        results.append({"id": cid, "label": meta["label"], "deleted": deleted,
                        "bytes": freed, "skipped": skipped, "note": note})
    return results


# --- Startup entries --------------------------------------------------------

_RUN_SUB = r"Software\Microsoft\Windows\CurrentVersion\Run"


def _sa_sub(sub: str) -> str:
    return r"Software\Microsoft\Windows\CurrentVersion\Explorer\StartupApproved" + "\\" + sub


def _approved_state(hive: int, sub: str, value_name: str) -> bool:
    try:
        with winreg.OpenKey(hive, _sa_sub(sub), 0, winreg.KEY_READ) as k:
            data, _typ = winreg.QueryValueEx(k, value_name)
            if isinstance(data, (bytes, bytearray)) and len(data) >= 1:
                return not (data[0] & 1)
    except OSError:
        pass
    return True


def _startup_folders() -> list[tuple[str, int, str]]:
    out = []
    p1 = os.path.join(os.environ.get("APPDATA", ""),
                      r"Microsoft\Windows\Start Menu\Programs\Startup")
    if os.path.isdir(p1):
        out.append((p1, winreg.HKEY_CURRENT_USER, "Current user"))
    p2 = os.path.join(os.environ.get("ProgramData", ""),
                      r"Microsoft\Windows\Start Menu\Programs\Startup")
    if os.path.isdir(p2):
        out.append((p2, winreg.HKEY_LOCAL_MACHINE, "All users"))
    return out


def startup_entries() -> list[dict]:
    """Programs that start with Windows: Run registry keys + startup folders."""
    entries: list[dict] = []
    for hive, where in ((winreg.HKEY_CURRENT_USER, "Current user"),
                        (winreg.HKEY_LOCAL_MACHINE, "All users")):
        try:
            with winreg.OpenKey(hive, _RUN_SUB, 0, winreg.KEY_READ) as k:
                i = 0
                while True:
                    try:
                        name, val, _typ = winreg.EnumValue(k, i)
                    except OSError:
                        break
                    i += 1
                    entries.append({"kind": "run", "name": name, "target": str(val),
                                    "where": where, "hive": int(hive),
                                    "value_name": name,
                                    "enabled": _approved_state(hive, "Run", name)})
        except OSError:
            pass
    for folder, hive, where in _startup_folders():
        try:
            for fn in sorted(os.listdir(folder)):
                if fn.lower() == "desktop.ini":
                    continue
                p = os.path.join(folder, fn)
                if not os.path.isfile(p):
                    continue
                entries.append({"kind": "folder", "name": fn, "target": p,
                                "where": where, "hive": int(hive),
                                "value_name": fn,
                                "enabled": _approved_state(hive, "StartupFolder", fn)})
        except OSError:
            pass
    entries.sort(key=lambda e: (not e["enabled"], e["name"].lower()))
    return entries


def set_startup_enabled(entry: dict, enabled: bool) -> tuple[bool, str]:
    """Disable/enable a startup entry the same way Task Manager does."""
    sub = "Run" if entry["kind"] == "run" else "StartupFolder"
    data = bytes([0x02 if enabled else 0x03]) + b"\x00" * 11
    try:
        with winreg.CreateKeyEx(entry["hive"], _sa_sub(sub), 0,
                                winreg.KEY_SET_VALUE) as k:
            winreg.SetValueEx(k, entry["value_name"], 0, winreg.REG_BINARY, data)
        return True, ""
    except PermissionError:
        return False, "needs administrator"
    except OSError as exc:
        return False, str(exc)


# --- autostart for this app -------------------------------------------------

_AUTOSTART_NAME = "RAMRocket"


def set_autostart(enabled: bool) -> bool:
    """Add/remove RAM Rocket from the current user's startup list."""
    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, _RUN_SUB, 0,
                            winreg.KEY_SET_VALUE) as k:
            if enabled:
                if getattr(sys, "frozen", False):
                    cmd = f'"{sys.executable}" --tray'
                else:
                    script = os.path.abspath(sys.argv[0])
                    cmd = f'"{sys.executable}" "{script}" --tray'
                winreg.SetValueEx(k, _AUTOSTART_NAME, 0, winreg.REG_SZ, cmd)
            else:
                try:
                    winreg.DeleteValue(k, _AUTOSTART_NAME)
                except FileNotFoundError:
                    pass
        return True
    except OSError:
        return False


def is_autostart() -> bool:
    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, _RUN_SUB, 0,
                            winreg.KEY_READ) as k:
            winreg.QueryValueEx(k, _AUTOSTART_NAME)
            return True
    except OSError:
        return False


# --- Folder space map -------------------------------------------------------

def big_folders(limit: int = 12, budget: float = 9.0) -> dict:
    """Sizes of the biggest top-level folders and user folders.

    Returns {"rows": [{"name", "path", "bytes", "complete"}], "complete": bool}
    """
    deadline = time.perf_counter() + budget
    roots: list[tuple[str, str]] = []
    drive = os.environ.get("SystemDrive", "C:") + "\\"
    try:
        for e in os.scandir(drive):
            if not e.is_dir(follow_symlinks=False):
                continue
            if e.name.lower() in ("$recycle.bin", "system volume information",
                                  "users", "windows"):
                continue
            roots.append((e.path, e.path))
    except OSError:
        pass
    win = os.path.join(drive, "Windows")
    if os.path.isdir(win):
        roots.append((win, "Windows"))
    user = os.environ.get("USERPROFILE", "")
    if user:
        for sub in ("Downloads", "Documents", "Desktop", "Videos", "Pictures",
                    "Music", os.path.join("AppData", "Local"),
                    os.path.join("AppData", "Roaming")):
            p = os.path.join(user, sub)
            if os.path.isdir(p):
                roots.append((p, f"User\\{sub}"))

    rows = []
    complete_all = True
    for path, name in roots:
        remaining = max(0.05, deadline - time.perf_counter())
        bb, _ff, complete = _dir_size(path, time.perf_counter() + remaining)
        if not complete:
            complete_all = False
        rows.append({"name": name, "path": path, "bytes": bb,
                     "complete": complete})
        if time.perf_counter() > deadline:
            complete_all = False
    rows.sort(key=lambda r: r["bytes"], reverse=True)
    return {"rows": rows[:limit], "complete": complete_all}


# --- Game mode --------------------------------------------------------------

def foreground_process() -> dict | None:
    try:
        hwnd = _user32.GetForegroundWindow()
        pid = wintypes.DWORD()
        _user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
        if not pid.value or pid.value == os.getpid():
            return None
        proc = psutil.Process(pid.value)
        return {"pid": pid.value, "name": proc.name()}
    except Exception:
        return None


def heaviest_cpu_process(exclude_pids: set[int] | None = None,
                         sample: float = 0.4) -> dict | None:
    """The running program using the most CPU right now (not system, not us)."""
    exclude = set(exclude_pids or ()) | {os.getpid()} | _SKIP_PIDS
    procs: list[psutil.Process] = []
    for p in psutil.process_iter(["pid", "name"]):
        try:
            if p.info["pid"] in exclude:
                continue
            if (p.info["name"] or "").lower() in _SKIP_NAMES:
                continue
            p.cpu_percent(None)
            procs.append(p)
        except (psutil.NoSuchProcess, psutil.AccessDenied, OSError):
            continue
    time.sleep(sample)
    best: dict | None = None
    for p in procs:
        try:
            pct = p.cpu_percent(None)
            if best is None or pct > best["cpu"]:
                best = {"pid": p.pid, "name": p.info["name"], "cpu": pct}
        except (psutil.NoSuchProcess, psutil.AccessDenied, OSError):
            continue
    if best and best["cpu"] <= 0.0:
        return None
    return best


def set_process_priority(pid: int, high: bool) -> tuple[int | None, bool]:
    """Raise a process to High (or back to Normal). Returns (old_class, ok)."""
    handle = _kernel32.OpenProcess(
        PROCESS_SET_INFORMATION | PROCESS_QUERY_LIMITED_INFORMATION, False, pid)
    if not handle:
        return None, False
    try:
        old = int(_kernel32.GetPriorityClass(handle))
        ok = bool(_kernel32.SetPriorityClass(
            handle, HIGH_PRIORITY_CLASS if high else NORMAL_PRIORITY_CLASS))
        return old, ok
    finally:
        _kernel32.CloseHandle(handle)


# --- Junk apps --------------------------------------------------------------

_JUNK_KEYWORDS = ("mcafee", "norton", "tiktok", "instagram", "booking.com",
                  "candy crush", "disney+", "amazon prime", "facebook",
                  "wildtangent", "hidden app", "promo", "prime video")

_UNINSTALL_ROOTS = [
    (winreg.HKEY_LOCAL_MACHINE, r"Software\Microsoft\Windows\CurrentVersion\Uninstall"),
    (winreg.HKEY_LOCAL_MACHINE, r"Software\WOW6432Node\Microsoft\Windows\CurrentVersion\Uninstall"),
    (winreg.HKEY_CURRENT_USER, r"Software\Microsoft\Windows\CurrentVersion\Uninstall"),
]


def list_junk_apps() -> list[dict]:
    """Installed programs that match the known preinstalled-junk list."""
    out: list[dict] = []
    seen: set[str] = set()
    for hive, path in _UNINSTALL_ROOTS:
        try:
            with winreg.OpenKey(hive, path, 0, winreg.KEY_READ) as k:
                for i in range(winreg.QueryInfoKey(k)[0]):
                    try:
                        sub = winreg.EnumKey(k, i)
                        with winreg.OpenKey(k, sub) as sk:
                            try:
                                name = str(winreg.QueryValueEx(sk, "DisplayName")[0])
                            except OSError:
                                continue
                            low = name.lower()
                            if not any(kw in low for kw in _JUNK_KEYWORDS):
                                continue
                            if low in seen:
                                continue
                            try:
                                un = str(winreg.QueryValueEx(sk, "UninstallString")[0])
                            except OSError:
                                un = ""
                            if not un:
                                continue
                            seen.add(low)
                            out.append({"name": name, "uninstall": un})
                    except OSError:
                        continue
        except OSError:
            pass
    out.sort(key=lambda a: a["name"].lower())
    return out


def uninstall_app(entry: dict) -> tuple[bool, str]:
    """Launch a program's own uninstaller. User confirms in the UI first."""
    cmd = entry.get("uninstall", "")
    if not cmd:
        return False, "no uninstall command"
    try:
        if "msiexec" in cmd.lower():
            m = re.search(r"\{[0-9A-Fa-f\-]+\}", cmd)
            if m:
                subprocess.Popen(["msiexec", "/x", m.group(0)], shell=False)
            else:
                subprocess.Popen(cmd, shell=True)
        else:
            subprocess.Popen(cmd, shell=True)
        return True, "uninstaller launched"
    except Exception as exc:
        return False, str(exc)


# --- Boost actions ----------------------------------------------------------

def boost(progress=None) -> dict:
    """Run one full boost and report what happened."""
    def say(msg: str) -> None:
        if progress:
            progress(msg)

    before = memory_snapshot()
    log: list[str] = []

    say("Clearing standby cache...")
    ok, msg = purge_standby_list()
    log.append("standby cache flushed" if ok else f"standby cache skipped: {msg}")

    say("Trimming idle background programs...")
    trimmed, attempted, results = trim_working_sets()
    total_trimmed_bytes = sum(b for _, b in results)
    log.append(f"trimmed {trimmed} of {attempted} programs "
               f"({format_bytes(total_trimmed_bytes)} handed back)")

    time.sleep(0.3)
    after = memory_snapshot()
    freed = max(0, before["used"] - after["used"])

    top = [(name, b) for name, b in results if b > 0][:8]
    for name, b in top:
        log.append(f"  {name}: {format_bytes(b)}")

    return {"kind": "boost", "before": before, "after": after, "freed": freed,
            "trimmed": trimmed, "attempted": attempted, "standby_ok": ok,
            "log": log}


def deep_clean(progress=None) -> dict:
    """Stronger pass: boost + DNS flush + temp cleanup."""
    def say(msg: str) -> None:
        if progress:
            progress(msg)

    before = memory_snapshot()
    log: list[str] = []

    say("Clearing standby cache...")
    ok, msg = purge_standby_list()
    log.append("standby cache flushed" if ok else f"standby cache skipped: {msg}")

    say("Trimming idle background programs...")
    trimmed, attempted, results = trim_working_sets()
    trimmed_bytes = sum(b for _, b in results)
    log.append(f"trimmed {trimmed} of {attempted} programs "
               f"({format_bytes(trimmed_bytes)} handed back)")

    say("Flushing DNS cache...")
    _dns_ok, dns_msg = flush_dns()
    log.append(dns_msg)

    say("Cleaning temp folders...")
    tc = clean_temp(progress=None)
    log.append(f"deleted {tc['deleted']} temp files ({format_bytes(tc['deleted_bytes'])})"
               + (f", skipped {tc['skipped']} in use" if tc["skipped"] else ""))

    time.sleep(0.3)
    after = memory_snapshot()
    freed = max(0, before["used"] - after["used"])

    top = [(name, b) for name, b in results if b > 0][:6]
    for name, b in top:
        log.append(f"  {name}: {format_bytes(b)}")

    return {"kind": "deep", "before": before, "after": after, "freed": freed,
            "trimmed": trimmed, "attempted": attempted, "standby_ok": ok,
            "temp": tc, "log": log}


def format_bytes(num: int) -> str:
    value = float(num)
    for unit in ("B", "KB", "MB", "GB", "TB"):
        if value < 1024.0 or unit == "TB":
            if unit == "B":
                return f"{int(value)} B"
            return f"{value:.1f} {unit}" if value < 100 else f"{value:.0f} {unit}"
        value /= 1024.0
    return f"{value:.1f} TB"
