"""Restart Fortnite after a crash.

Called once per bot loop with the current game window and state. It is a
small state machine, so the bot keeps running (and F8 keeps working) while the
game starts again:

    watch        crash check: window gone, crash reporter open, or not responding
    wait_window  game was killed and launched again, waiting for its window
    wait_lobby   window is back, waiting for the lobby (the bot clicks READY)
    gave_up      too many restarts, nothing more is tried until the game is back
"""

from __future__ import annotations

import os
import time
from collections import deque
from typing import Callable

from . import procs
from .ui import log
from .vision import LOBBY_STATES, State
from .window import GAME_EXE

CRASH_REPORTER_EXE = "CrashReportClient.exe"
# Killed before a restart. EasyAntiCheat_EOS is a service that stops by itself
# (killing it needs admin); the Epic Games Launcher is left running.
KILL_EXES = [CRASH_REPORTER_EXE, GAME_EXE, "FortniteClient-Win64-Shipping_EAC_EOS.exe",
             "FortniteLauncher.exe", "FortniteBootstrapper.exe"]
LAUNCH_URI = ("com.epicgames.launcher://apps/fn%3A4fe75bbc5a674f4f9b356b5c90567da5"
              "%3AFortnite?action=launch&silent=true")
KILL_WAIT_SEC = 15.0
CRASH_WINDOW_CHECK_SEC = 2.0
HUNG_CHECK_SEC = 2.0
HISTORY_SEC = 30 * 60

Alert = Callable[[str], None]


class GameRestarter:
    def __init__(self, cfg: dict, ring: Alert, message: Alert,
                 sleep: Callable[[float], None]) -> None:
        self.missing_sec = float(cfg["restart_after_missing_sec"])
        self.hung_sec = float(cfg["restart_after_hung_sec"])
        self.max_per_30min = int(cfg["restart_max_per_30min"])
        self.window_timeout = float(cfg["restart_window_timeout_sec"])
        self.lobby_timeout = float(cfg["restart_lobby_timeout_sec"])
        self.ring = ring
        self.message = message
        self.sleep = sleep
        self.phase = "watch"
        self.deadline = 0.0
        self.launched_at = 0.0
        self.window_seen = False  # the game ran during this bot session
        self.missing_since: float | None = None
        self.hung_since: float | None = None
        self.next_crash_check = 0.0
        self.next_hung_check = 0.0
        self.history: deque[float] = deque()

    @property
    def busy(self) -> bool:
        """True while a restart is in progress."""
        return self.phase in ("wait_window", "wait_lobby")

    def update(self, now: float, hwnd: int | None, state: State | None) -> None:
        if hwnd:
            self.window_seen = True
            self.missing_since = None
        getattr(self, f"_{self.phase}")(now, hwnd, state)

    # -- phases -----------------------------------------------------------
    def _watch(self, now: float, hwnd: int | None, state: State | None) -> None:
        if self._crash_reporter_open(now):
            self._crashed(now, "the crash reporter opened")
            return
        if hwnd is None:
            self.hung_since = None
            if self.missing_since is None:
                self.missing_since = now
            elif now - self.missing_since >= self.missing_sec:
                self._crashed(now, "the game window is gone" if self.window_seen
                              else "Fortnite is not running")
            return
        if now < self.next_hung_check:
            return
        self.next_hung_check = now + HUNG_CHECK_SEC
        if procs.is_hung(hwnd):
            if self.hung_since is None:
                self.hung_since = now
                log("Fortnite is not responding.", "warn")
            elif now - self.hung_since >= self.hung_sec:
                self._crashed(now, f"the game has not responded for {self.hung_sec:g} s")
        elif self.hung_since is not None:
            log("Fortnite responds again.", "ok")
            self.hung_since = None

    def _wait_window(self, now: float, hwnd: int | None, state: State | None) -> None:
        if hwnd:
            log(f"Fortnite window is back after {now - self.launched_at:.0f} s, "
                "waiting for the lobby.", "ok")
            self.phase = "wait_lobby"
            self.deadline = now + self.lobby_timeout
        elif now >= self.deadline:
            self._alert(self.ring, f"Fortnite restart failed: no game window "
                                   f"{self.window_timeout:g} s after the launch.")
            # Retry at once (the restart limit still applies).
            self.phase = "watch"
            self.missing_since = now - self.missing_sec

    def _wait_lobby(self, now: float, hwnd: int | None, state: State | None) -> None:
        if hwnd is None or self._crash_reporter_open(now):
            self.phase = "watch"  # crashed again while starting: the watch handles it
            return
        if state in LOBBY_STATES:
            self._alert(self.message, f"Fortnite is back in the lobby "
                                      f"({now - self.launched_at:.0f} s after the restart).")
            self.phase = "watch"
        elif now >= self.deadline:
            self._alert(self.ring, f"Fortnite started, but the lobby was not reached in "
                                   f"{self.lobby_timeout:g} s. Check the game.")
            self.phase = "watch"

    def _gave_up(self, now: float, hwnd: int | None, state: State | None) -> None:
        if hwnd and state in LOBBY_STATES:
            log("Fortnite is in the lobby again; auto restart is back on.", "ok")
            self.history.clear()
            self.phase = "watch"

    # -- actions ----------------------------------------------------------
    def _crashed(self, now: float, reason: str) -> None:
        while self.history and now - self.history[0] > HISTORY_SEC:
            self.history.popleft()
        if len(self.history) >= self.max_per_30min:
            self._alert(self.ring, f"Fortnite stopped ({reason}), but it was already restarted "
                                   f"{len(self.history)} times in 30 minutes. Giving up.")
            self.phase = "gave_up"
            return
        self.history.append(now)
        if self.window_seen:
            self._alert(self.ring, f"Fortnite crashed: {reason}. Restarting it.")
        else:
            self._alert(self.message, f"{reason[0].upper()}{reason[1:]}. Starting it.")
        self._restart()

    def _restart(self) -> None:
        log("Closing all Fortnite processes.", "action")
        procs.kill(KILL_EXES)
        end = time.time() + KILL_WAIT_SEC
        while (left := procs.running(KILL_EXES)) and time.time() < end:
            self.sleep(0.5)
        if left:
            log(f"Still running after {KILL_WAIT_SEC:g} s: {', '.join(sorted(left))}.", "warn")
        log("Launching Fortnite through the Epic Games Launcher.", "action")
        try:
            os.startfile(LAUNCH_URI)
        except OSError as e:
            self._alert(self.ring, f"Fortnite could not be launched: {e}")
        self.launched_at = time.time()
        self.deadline = self.launched_at + self.window_timeout
        self.missing_since = self.hung_since = None
        self.phase = "wait_window"

    def _crash_reporter_open(self, now: float) -> bool:
        # CrashReportClient also runs next to a healthy game, but with hidden
        # windows only; a visible window is the crash dialog.
        if now < self.next_crash_check:
            return False
        self.next_crash_check = now + CRASH_WINDOW_CHECK_SEC
        return procs.visible_window_of(CRASH_REPORTER_EXE) is not None

    def _alert(self, send: Alert, text: str) -> None:
        log(text, "alert")
        send(text)
