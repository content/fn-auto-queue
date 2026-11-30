"""Game window lookup, screen capture and input.

Coordinates passed to click() are client-area coordinates of the game window
(the same coordinates as the captured frame).
"""

from __future__ import annotations

import ctypes
import ctypes.wintypes
import threading
import time

import mss
import pydirectinput
import win32api
import win32con
import win32gui
from PIL import Image

from .procs import window_process_name

# Physical pixels everywhere, independent of Windows display scaling.
try:
    ctypes.windll.shcore.SetProcessDpiAwareness(2)
except (AttributeError, OSError):
    ctypes.windll.user32.SetProcessDPIAware()

pydirectinput.PAUSE = 0.05
# Moving the mouse to a screen corner aborts the script (pyautogui fail-safe).
pydirectinput.FAILSAFE = True

WINDOW_CLASS = "UnrealWindow"
WINDOW_TITLE = "Fortnite"
GAME_EXE = "FortniteClient-Win64-Shipping.exe"
# Held while sending mouse / keyboard input. The PC game and the cloud phone
# (fnq.phone) share the real mouse, so their inputs must not interleave.
INPUT_LOCK = threading.RLock()
# Set by the pause hotkey: no mouse / keyboard input and no focus change, so
# the PC can be used while the bot keeps watching the screen.
_input_paused = threading.Event()


def input_paused() -> bool:
    return _input_paused.is_set()


def set_input_paused(paused: bool) -> None:
    if paused:
        _input_paused.set()
    else:
        _input_paused.clear()


class GameWindow:
    def __init__(self, window_class: str = WINDOW_CLASS, window_title: str = WINDOW_TITLE) -> None:
        self.window_class = window_class
        self.window_title = window_title
        self.hwnd: int | None = None
        self._sct = (getattr(mss, "MSS", None) or mss.mss)()

    def find(self) -> bool:
        if self.hwnd and win32gui.IsWindow(self.hwnd):
            return True
        found: list[int] = []

        def cb(hwnd, _):
            if not win32gui.IsWindowVisible(hwnd):
                return True
            title = win32gui.GetWindowText(hwnd)
            # The owner check keeps out other Unreal windows with "Fortnite" in
            # the title, such as the crash reporter dialog.
            if (self.window_title.lower() in title.lower()
                    and win32gui.GetClassName(hwnd) == self.window_class
                    and window_process_name(hwnd).lower() == GAME_EXE.lower()):
                found.append(hwnd)
            return True

        win32gui.EnumWindows(cb, None)
        self.hwnd = found[0] if found else None
        return self.hwnd is not None

    def move_to_origin(self) -> bool:
        """Move the window so its visible top-left corner is at screen (0, 0).

        Windows 10/11 windows have an invisible resize border (about 7 px), so
        the visible frame (DWM extended frame bounds) is used, not the raw
        window rect. Size is not changed.
        """
        if not self.find() or win32gui.IsIconic(self.hwnd):
            return False
        wl, wt, _, _ = win32gui.GetWindowRect(self.hwnd)
        vl, vt = wl, wt
        rect = ctypes.wintypes.RECT()
        DWMWA_EXTENDED_FRAME_BOUNDS = 9
        if ctypes.windll.dwmapi.DwmGetWindowAttribute(
            self.hwnd, DWMWA_EXTENDED_FRAME_BOUNDS, ctypes.byref(rect), ctypes.sizeof(rect)
        ) == 0:
            vl, vt = rect.left, rect.top
        # Offset between the raw window rect and the visible frame.
        x, y = wl - vl, wt - vt
        if (vl, vt) == (0, 0):
            return True
        win32gui.SetWindowPos(
            self.hwnd, 0, x, y, 0, 0,
            win32con.SWP_NOSIZE | win32con.SWP_NOZORDER | win32con.SWP_NOACTIVATE,
        )
        return True

    def client_rect(self) -> tuple[int, int, int, int] | None:
        """(left, top, width, height) of the client area in screen pixels."""
        if not self.find() or win32gui.IsIconic(self.hwnd):
            return None
        _, _, w, h = win32gui.GetClientRect(self.hwnd)
        left, top = win32gui.ClientToScreen(self.hwnd, (0, 0))
        if w <= 0 or h <= 0:
            return None
        return left, top, w, h

    def capture(self) -> Image.Image | None:
        rect = self.client_rect()
        if rect is None:
            return None
        left, top, w, h = rect
        shot = self._sct.grab({"left": left, "top": top, "width": w, "height": h})
        return Image.frombytes("RGB", shot.size, shot.bgra, "raw", "BGRX")

    def focus(self) -> bool:
        """Bring the game to the foreground. Input is only sent when this
        succeeds, so clicks never land in another application."""
        if input_paused() or not self.find():
            return False
        if self._is_focused():
            return True
        try:
            # Windows only allows SetForegroundWindow after a recent key event.
            pydirectinput.keyDown("alt")
            pydirectinput.keyUp("alt")
            # Restore a minimized game, otherwise just show it.
            show = win32con.SW_RESTORE if win32gui.IsIconic(self.hwnd) else win32con.SW_SHOW
            win32gui.ShowWindow(self.hwnd, show)
            win32gui.SetForegroundWindow(self.hwnd)
        except Exception:
            pass
        time.sleep(0.3)
        return self._is_focused()

    def _is_focused(self) -> bool:
        # A minimized window can still be the foreground window.
        return (win32gui.GetForegroundWindow() == self.hwnd
                and not win32gui.IsIconic(self.hwnd))

    def click(self, x: int, y: int) -> bool:
        with INPUT_LOCK:
            rect = self.client_rect()
            if rect is None or not self.focus():
                return False
            left, top, _, _ = rect
            sx, sy = left + int(x), top + int(y)
            pydirectinput.moveTo(sx, sy)
            time.sleep(0.08)
            pydirectinput.mouseDown()
            time.sleep(0.06)
            pydirectinput.mouseUp()
            return True

    def scroll(self, x: int, y: int, notches: int) -> bool:
        """Mouse wheel at client point (x, y): positive = up, negative = down."""
        with INPUT_LOCK:
            rect = self.client_rect()
            if rect is None or not self.focus():
                return False
            left, top, _, _ = rect
            pydirectinput.moveTo(left + int(x), top + int(y))
            time.sleep(0.05)
            step = 1 if notches > 0 else -1
            for _ in range(abs(notches)):
                win32api.mouse_event(win32con.MOUSEEVENTF_WHEEL, 0, 0, step * win32con.WHEEL_DELTA, 0)
                time.sleep(0.02)
            return True

    def press(self, key: str) -> bool:
        with INPUT_LOCK:
            if not self.focus():
                return False
            pydirectinput.press(key)
            return True
