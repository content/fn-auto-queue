"""Coloured console UI (rich): banner, prompts, event log and a live status bar."""

from __future__ import annotations

import time

from rich import box
from rich.console import Console, Group
from rich.live import Live
from rich.panel import Panel
from rich.prompt import Prompt
from rich.table import Table
from rich.text import Text

from .vision import State

console = Console(highlight=False)

STATE_STYLE = {
    State.NO_WINDOW: "bold white on red",
    State.LOADING: "bold black on bright_cyan",
    State.LOBBY_NOT_READY: "bold black on yellow",
    State.LOBBY_PARTY_IN_MATCH: "bold white on dark_orange3",
    State.LOBBY_WAITING: "bold black on khaki1",
    State.LOBBY_MATCHMAKING: "bold white on blue",
    State.LOBBY_OTHER: "bold white on grey35",
    State.INGAME: "bold black on green3",
    State.UNKNOWN: "bold white on grey23",
}

LEVEL_STYLE = {
    "info": ("INFO", "cyan"),
    "state": ("STATE", "bright_blue"),
    "action": ("ACTION", "magenta"),
    "ok": ("OK", "green"),
    "warn": ("WARN", "yellow"),
    "alert": ("ALERT", "bold red"),
}

def banner() -> None:
    title = Text.assemble(("F N  ", "bold bright_magenta"), ("A U T O  ", "bold bright_cyan"),
                          ("Q U E U E", "bold bright_yellow"))
    sub = Text("Auto ready  •  watch target  •  return to lobby", style="italic bright_cyan")
    console.print(Panel(Group(title, sub), box=box.DOUBLE, border_style="magenta", padding=(0, 2)))


def ask_target(prev: str) -> str:
    if prev:
        console.print(f"[grey70]Previous target:[/] [bold bright_yellow]{prev}[/]")
        answer = Prompt.ask("[bold cyan]Press Enter to keep it, or type a new name[/]",
                            default="", show_default=False).strip()
        return answer or prev
    name = ""
    while not name:
        name = Prompt.ask("[bold cyan]Which teammate should the bot follow out of the match?[/]").strip()
    return name


def ask_room(prev: str, generate) -> str:
    """Relay room ID. "new" generates a random one, "-" turns the relay off.
    `generate` returns a fresh room ID."""
    hint = "[grey70](new = generate, - = no room)[/]"
    if prev:
        console.print(f"[grey70]Previous room:[/] [bold bright_magenta]{prev}[/]")
        answer = Prompt.ask(f"[bold cyan]Press Enter to keep it, or type a new room ID[/] {hint}",
                            default="", show_default=False).strip()
        answer = answer or prev
    else:
        answer = Prompt.ask(f"[bold cyan]Room ID for party invites (Enter = no room)[/] {hint}",
                            default="", show_default=False).strip()
    if answer.lower() == "new":
        answer = generate()
        console.print(f"[grey70]New room:[/] [bold bright_magenta]{answer}[/] "
                      "[grey70](enter this on the other bots)[/]")
    return "" if answer == "-" else answer


def info_panel(rows: list[tuple[str, str]]) -> None:
    t = Table.grid(padding=(0, 2))
    t.add_column(style="bold bright_cyan", justify="right")
    t.add_column(style="white")
    for k, v in rows:
        t.add_row(k, v)
    console.print(Panel(t, title="[bold]Settings[/]", border_style="cyan", box=box.ROUNDED))


def log(msg: str, level: str = "info") -> None:
    """Print one coloured log line. `msg` may contain rich markup."""
    label, style = LEVEL_STYLE.get(level, LEVEL_STYLE["info"])
    line = Text.assemble((time.strftime("%H:%M:%S "), "grey50"), (f"{label:<6} ", style))
    line.append_text(Text.from_markup(msg, style="white" if level not in ("alert", "warn") else style))
    console.print(line)


class StatusBar:
    """Live status line pinned to the bottom of the console."""

    def __init__(self, target: str) -> None:
        self.target = target
        self.state = State.UNKNOWN
        self.target_status = "not armed"
        self.check_ms = 0.0
        self.leaves = 0
        self.started = time.time()
        self._live = Live(self._render(), console=console, refresh_per_second=8, transient=True)

    def __enter__(self) -> "StatusBar":
        self._live.__enter__()
        return self

    def __exit__(self, *exc) -> None:
        self._live.__exit__(*exc)

    def update(self, **kw) -> None:
        for k, v in kw.items():
            setattr(self, k, v)
        self._live.update(self._render())

    def _render(self) -> Panel:
        up = int(time.time() - self.started)
        ts = self.target_status
        ts_style = ("bold red" if ts.startswith("MISSING")
                    else "bold green" if ts == "visible" else "grey62")
        t = Table.grid(padding=(0, 3))
        for _ in range(5):
            t.add_column()
        t.add_row(
            Text(f" {self.state.value} ", style=STATE_STYLE.get(self.state, "")),
            Text.assemble(("Target ", "grey62"), (self.target, "bold bright_yellow"),
                          ("  ", ""), (ts, ts_style)),
            Text.assemble(("Check ", "grey62"), (f"{self.check_ms:.0f} ms", "bright_cyan")),
            Text.assemble(("Leaves ", "grey62"), (str(self.leaves), "bold magenta")),
            Text.assemble(("Uptime ", "grey62"), (f"{up // 3600:02d}:{up % 3600 // 60:02d}:{up % 60:02d}", "white")),
        )
        return Panel(t, box=box.ROUNDED, border_style="bright_black",
                     subtitle="[grey50]F8 = stop[/]", subtitle_align="right")
