"""Watchdog: rings the owner when the bot or the target stops queueing.

The target runs in another Fortnite instance, so its problems are inferred
from what this bot sees: the party going into a match without the bot, the
target missing from the bot's matches, or the lobby taking too long.

Each alert has a key and fires once; it can fire again only after the
condition was cleared (then a short "back to normal" message is sent).
"""

from __future__ import annotations

from collections import deque
from typing import Callable

from PIL import Image

from .ui import log
from .vision import LOBBY_STATES, State

# A state counts as left only after it has been away this long; detection
# flickers for single frames (OCR misses, menus, transitions).
GRACE_SEC = 10.0
# The party is "back in the lobby" once a lobby state other than "party
# still in match" has held this long.
PARTY_BACK_SEC = 10.0
# Longer gaps between updates (the leave menu blocks the loop) are not
# counted as lobby time.
MAX_STEP_SEC = 5.0

Ring = Callable[[str, "Image.Image | None"], None]
Message = Callable[[str], None]


class Dwell:
    """Time spent in a set of states, ignoring interruptions under GRACE_SEC."""

    def __init__(self, states: set[State], start: set[State] | None = None) -> None:
        self.states = states
        self.start = start or states  # states that can start the timer
        self.since: float | None = None
        self.last_in = 0.0

    def update(self, now: float, state: State | None) -> float:
        """Seconds in the states so far, 0 when not in them."""
        if state in self.states:
            if self.since is not None and now - self.last_in > GRACE_SEC:
                self.since = None
            if self.since is None:
                if state not in self.start:
                    return 0.0
                self.since = now
            self.last_in = now
        elif self.since is not None and now - self.last_in > GRACE_SEC:
            self.since = None
        return self.last_in - self.since if self.since is not None else 0.0

    def reset(self) -> None:
        self.since = None


class Watchdog:
    def __init__(self, cfg: dict, ring: Ring, message: Message, watch_no_window: bool) -> None:
        self.cfg = cfg
        self.ring = ring
        self.message = message
        self.frame: Image.Image | None = None
        self.active: set[str] = set()
        self.last_now: float | None = None
        stuck = {State.UNKNOWN, State.LOBBY_OTHER, State.LOADING}
        if watch_no_window:  # without auto restart nobody else watches it
            stuck.add(State.NO_WINDOW)
        self.dwells = {
            "waiting": Dwell({State.LOBBY_WAITING}),
            "matchmaking": Dwell({State.LOBBY_MATCHMAKING}),
            # Menus and spectating read as UNKNOWN inside a match.
            "match": Dwell({State.INGAME, State.UNKNOWN}, start={State.INGAME}),
            "stuck": Dwell(stuck),
        }
        # Lobby time without a match; paused while the party is still in a
        # match (the bot was eliminated first and waits for the target).
        self.lobby_time = 0.0
        self.party_back_since: float | None = None
        self.party_back = False
        self.left_behind = 0
        self.target_absent_count = 0
        self.error_dialogs: deque[float] = deque()

    # -- per loop ---------------------------------------------------------
    def update(self, now: float, state: State | None, frame: Image.Image | None,
               paused: bool = False) -> None:
        if frame is not None:
            self.frame = frame
        dt = min(now - self.last_now, MAX_STEP_SEC) if self.last_now is not None else 0.0
        self.last_now = now
        if paused:  # game restart in progress: the restarter alerts on its own
            for d in self.dwells.values():
                d.reset()
            return
        self._party(now, state)
        self._lobby_time(dt, state)
        self._dwell_alerts(now, state)

    def _party(self, now: float, state: State | None) -> None:
        if state in (State.INGAME, State.LOADING):
            self.party_back = False
            self.party_back_since = None
            if self.left_behind:
                self.left_behind = 0
                self.clear("left_behind", "The bot is in a match with the party again.")
            return
        if state in LOBBY_STATES and state != State.LOBBY_PARTY_IN_MATCH:
            if self.party_back_since is None:
                self.party_back_since = now
            elif now - self.party_back_since >= PARTY_BACK_SEC:
                self.party_back = True
            return
        self.party_back_since = None
        if state == State.LOBBY_PARTY_IN_MATCH and self.party_back:
            # The whole party was in the lobby, and now it is in a match
            # without the bot.
            self.party_back = False
            self.left_behind += 1
            log(f"The party went into a match without the bot ({self.left_behind}x in a row).", "warn")
            n = self.cfg["alert_left_behind_count"]
            if self.left_behind >= n:
                self.alert("left_behind", f"The party went into a match without the bot "
                                          f"{self.left_behind} times in a row.")

    def _lobby_time(self, dt: float, state: State | None) -> None:
        if state == State.INGAME:
            self.lobby_time = 0.0
            self.clear("no_match", "A match started again.")
        elif state in LOBBY_STATES and state != State.LOBBY_PARTY_IN_MATCH:
            self.lobby_time += dt
            limit = self.cfg["alert_no_match_sec"]
            if self.lobby_time >= limit:
                self.alert("no_match", f"No match for {self.lobby_time / 60:.0f} minutes "
                                       f"in the lobby. Check the bot and the target.")

    def _dwell_alerts(self, now: float, state: State | None) -> None:
        texts = {
            "waiting": ("alert_waiting_sec", "The lobby has waited for the party for {m} minutes. "
                                             "The target does not ready up."),
            "matchmaking": ("alert_matchmaking_sec", "Matchmaking has been running for {m} minutes."),
            "match": ("alert_match_sec", "The bot has been in the same match for {m} minutes. "
                                         "The target does not leave, or the bot does not see it."),
            "stuck": ("alert_stuck_sec", "The bot has been stuck on an unknown screen "
                                         "for {m} minutes."),
        }
        for key, dwell in self.dwells.items():
            seconds = dwell.update(now, state)
            cfg_key, text = texts[key]
            if seconds >= self.cfg[cfg_key]:
                self.alert(key, text.format(m=f"{seconds / 60:.0f}"))
            elif seconds == 0.0:
                self.clear(key, "The bot is moving on again.")

    # -- events from the bot ----------------------------------------------
    def target_seen(self) -> None:
        if self.target_absent_count:
            self.target_absent_count = 0
            self.clear("target_absent", "The target is in the bot's match again.")

    def target_absent(self) -> None:
        self.target_absent_count += 1
        n = self.cfg["alert_target_absent_count"]
        if self.target_absent_count >= n:
            self.alert("target_absent", f"The target was not in the bot's match "
                                        f"{self.target_absent_count} times in a row.")

    def leave_failed(self, frame: Image.Image | None) -> None:
        if frame is not None:
            self.frame = frame
        self.active.discard("leave_failed")  # ring on every failed leave
        self.alert("leave_failed", "The bot could not leave the match "
                                   "(Return to lobby not found).")

    def error_dialog(self, now: float) -> None:
        window = self.cfg["alert_error_window_sec"]
        self.error_dialogs.append(now)
        while self.error_dialogs and now - self.error_dialogs[0] > window:
            self.error_dialogs.popleft()
        n = self.cfg["alert_error_dialogs"]
        if len(self.error_dialogs) >= n:
            self.error_dialogs.clear()
            self.active.discard("error_dialog")
            self.alert("error_dialog", f"{n} error dialogs in {window / 60:.0f} minutes "
                                       f"(network or Epic servers?).")

    # -- alerts -----------------------------------------------------------
    def alert(self, key: str, text: str) -> None:
        if key in self.active:
            return
        self.active.add(key)
        log(text, "alert")
        self.ring(text, self.frame)

    def clear(self, key: str, text: str) -> None:
        if key in self.active:
            self.active.discard(key)
            log(text, "ok")
            self.message(text)
