"""Small Windows process helpers: process names, window owners, kill."""

from __future__ import annotations

import ctypes
import ctypes.wintypes
import subprocess

import win32gui
import win32process

PROCESS_QUERY_LIMITED_INFORMATION = 0x1000
CREATE_NO_WINDOW = 0x08000000
_kernel32 = ctypes.windll.kernel32


def process_name(pid: int) -> str:
    """Executable name of a process, for example "CrashReportClient.exe",
    or "" when the process is gone or not accessible."""
    handle = _kernel32.OpenProcess(PROCESS_QUERY_LIMITED_INFORMATION, False, pid)
    if not handle:
        return ""
    try:
        buf = ctypes.create_unicode_buffer(1024)
        size = ctypes.wintypes.DWORD(len(buf))
        if not _kernel32.QueryFullProcessImageNameW(handle, 0, buf, ctypes.byref(size)):
            return ""
        return buf.value.rsplit("\\", 1)[-1]
    finally:
        _kernel32.CloseHandle(handle)


def window_process_name(hwnd: int) -> str:
    try:
        _, pid = win32process.GetWindowThreadProcessId(hwnd)
    except Exception:
        return ""
    return process_name(pid)


def visible_window_of(exe: str) -> int | None:
    """First visible window owned by a process named `exe` (any case)."""
    exe = exe.lower()
    found: list[int] = []

    def cb(hwnd, _):
        if win32gui.IsWindowVisible(hwnd) and window_process_name(hwnd).lower() == exe:
            found.append(hwnd)
            return False
        return True

    try:
        win32gui.EnumWindows(cb, None)
    except Exception:
        pass  # EnumWindows reports an error when the callback stops early
    return found[0] if found else None


def running(names: list[str]) -> set[str]:
    """The subset of `names` (executable names) that has a running process."""
    out = subprocess.run(["tasklist", "/FO", "CSV", "/NH"], capture_output=True, text=True,
                         creationflags=CREATE_NO_WINDOW).stdout
    alive = {line.split('","')[0].strip('"').lower() for line in out.splitlines() if line}
    return {n for n in names if n.lower() in alive}


def kill(names: list[str]) -> None:
    """Force-kill every process with one of these executable names (and its children)."""
    for name in names:
        subprocess.run(["taskkill", "/F", "/T", "/IM", name], capture_output=True,
                       creationflags=CREATE_NO_WINDOW)


def is_hung(hwnd: int, timeout_ms: int = 5000) -> bool:
    """True when the window does not answer a WM_NULL message in time.

    IsHungAppWindow is not used: it reports a healthy Fortnite window as hung
    whenever the game is in the background. Blocks up to `timeout_ms` when
    the game really hangs."""
    result = ctypes.c_size_t()
    ok = ctypes.windll.user32.SendMessageTimeoutW(hwnd, 0x0000, 0, 0, 0x0000,  # WM_NULL, SMTO_NORMAL
                                                  timeout_ms, ctypes.byref(result))
    return not ok and win32gui.IsWindow(hwnd)
