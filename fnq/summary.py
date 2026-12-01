"""Periodic summary sent as a Telegram message.

The PC bot and the phone bot count events (matches, leaves, error dialogs,
alerts ...) and report which kind of screen they are on. Every
`summary_interval_sec` a background thread sends what happened since the last
summary, so the bot can be checked without a call. Counters are reset after
each summary.
"""

from __future__ import annotations

import threading
import time
from collections import Counter, defaultdict
from typing import Callable

# Event keys and how they are printed, per source, in this order.
EVENT_LABELS = {
    "match": ("match", "matches"),
    "leave": ("leave", "leaves"),
    "leave_failed": ("failed leave", "failed leaves"),
    "ready": ("READY click", "READY clicks"),
    "error_dialog": ("error dialog", "error dialogs"),
    "game_restart": ("game restart", "game restarts"),
}
TIME_ORDER = ("match", "lobby", "sitting out", "other")
MAX_ALERTS_LISTED = 5


def _duration(sec: float) -> str:
    m = int(sec // 60)
    return f"{m // 60}h {m % 60:02d}m" if m >= 60 else f"{m}m"


class Summary:
    def __init__(self, interval: float, send: Callable[[str], object],
                 sources: tuple[str, ...] = ("PC", "Phone")) -> None:
        self.interval = interval
        self.send = send
        self.sources = sources
        self.started = time.time()
        self._lock = threading.Lock()
        self._stop = threading.Event()
        self._reset(self.started)
        self._current: dict[str, tuple[str, float]] = {}  # source -> (category, since)
        self._thread = threading.Thread(target=self._loop, name="summary", daemon=True)

    def _reset(self, now: float) -> None:
        self.period_start = now
        self.events: dict[str, Counter] = defaultdict(Counter)
        self.times: dict[str, Counter] = defaultdict(Counter)
        self.alerts: list[str] = []

    # -- recording (any thread) -------------------------------------------
    def count(self, source: str, key: str, n: int = 1) -> None:
        with self._lock:
            self.events[source][key] += n

    def alert(self, text: str) -> None:
        with self._lock:
            self.alerts.append(text.splitlines()[0][:120] if text else "?")

    def screen(self, source: str, category: str, now: float | None = None) -> None:
        """The source is on this kind of screen from now on."""
        now = time.time() if now is None else now
        with self._lock:
            prev = self._current.get(source)
            if prev and prev[0] == category:
                return
            if prev:
                self.times[source][prev[0]] += now - max(prev[1], self.period_start)
            self._current[source] = (category, now)

    # -- report -------------------------------------------------------------
    def build(self, now: float | None = None, reset: bool = True) -> str:
        now = time.time() if now is None else now
        with self._lock:
            times = {s: Counter(c) for s, c in self.times.items()}
            for source, (category, since) in self._current.items():
                times.setdefault(source, Counter())[category] += now - max(since, self.period_start)
            lines = [f"fn-auto-queue: last {_duration(now - self.period_start)} "
                     f"(running {_duration(now - self.started)})"]
            for source in self.sources:
                ev, tm = self.events.get(source, Counter()), times.get(source, Counter())
                if not ev and not tm:
                    continue
                parts = [f"{ev[k]} {one if ev[k] == 1 else many}"
                         for k, (one, many) in EVENT_LABELS.items() if ev[k]]
                lines.append(f"{source}: {', '.join(parts) or 'no events'}")
                total = sum(tm.values())
                if total > 0:
                    shares = [f"{c} {tm[c] / total:.0%}" for c in TIME_ORDER if tm[c] / total >= 0.005]
                    lines.append("  time: " + ", ".join(shares))
            if self.alerts:
                lines.append(f"Alerts: {len(self.alerts)}")
                lines += [f"  - {a}" for a in self.alerts[:MAX_ALERTS_LISTED]]
                if len(self.alerts) > MAX_ALERTS_LISTED:
                    lines.append(f"  ... and {len(self.alerts) - MAX_ALERTS_LISTED} more")
            else:
                lines.append("Alerts: none")
            if reset:
                self._reset(now)
            return "\n".join(lines)

    # -- background sender ----------------------------------------------------
    def start(self) -> None:
        if self.interval > 0:
            self._thread.start()

    def stop(self) -> None:
        self._stop.set()

    def _loop(self) -> None:
        while not self._stop.wait(self.interval):
            try:
                self.send(self.build())
            except Exception:
                pass  # a failed message must never stop the bot


def pc_category(state_name: str) -> str:
    if state_name in ("INGAME", "PLACEMENT", "MATCH_RECAP", "REWARD"):
        return "match"
    if state_name.startswith("LOBBY_"):
        return "lobby"
    return "other"


def phone_category(state_name: str) -> str:
    if state_name in ("OTHER", "SPECTATING", "MENU", "RECAP", "REWARD", "TAP_CONTINUE"):
        return "match"
    if state_name == "LOBBY_SITTING_OUT":
        return "sitting out"
    if state_name.startswith("LOBBY") or state_name == "STILL_HERE":
        return "lobby"
    return "other"
