"""Party invites through the Social panel (ESC).

Panel layout (1280x720 reference, panel opened with ESC on the Social tab):

    Social
    [Party / N members] [Game / N members]      <- party tile
    Party members (lobby) / Team members (match)
        <name> ... YOU                           <- own row
        <name>
          <status line>
    Leave party
    Invites
        <name>
          Invited you to their party!
    Friends
        <name>
          Online / Joinable / Playing ...

Every row is a name line with a smaller status line right below it, both
starting at x ~ 908. The panel scrolls with the mouse wheel.

Clicking a name opens the profile page. For a friend it holds
"Invite to party" (after the click the game returns to the list by itself);
for a received invite it holds "Accept party invite".

This module reads the panel (`SocialReader`) and runs the click flows
(`PartyActions`): read the party, invite friends, accept an invite.
"""

from __future__ import annotations

import time
from dataclasses import dataclass, field
from typing import Callable

from PIL import Image

from .debug import DebugRecorder
from .ocr import OcrLine, find_line, normalize, similarity
from .ui import log
from .vision import MENU_PANEL, REF_W, Vision
from .window import GameWindow

# Reference coordinates.
SOCIAL_TAB = (881, 46)            # people icon, first tab of the panel
SCROLL_POINT = (1040, 450)        # mouse position for scrolling the panel
NAME_COL_X = (893, 945)           # left edge of name / status lines
STATUS_MAX_DY = 26                # status line starts at most this far below its name
PARTY_HEADERS = ("Party members", "Team members")
SECTION_ENDS = ("Leave party", "Invites", "Friends")
INVITED_TEXT = "Invited you to their party"
SITTING_OUT_TEXT = "Sitting Out"  # status line of a member who sits out
INVITE_BUTTON = "Invite to party"
ACCEPT_BUTTON = "Accept party invite"
BUTTON_THRESHOLD = 0.85           # "Invite to party" vs "Request to join party"
INVITE_NAME_THRESHOLD = 0.6       # sender name vs an Invites row (few rows, relay confirmed)
JUNK_MAX = 3                      # icon junk characters at a name's end
JUNK_COST = 0.03                  # score cost per cut character

SCROLL_STEP = 3                   # wheel notches per search step
SCROLL_TOP = 25                   # wheel notches that surely reach the top
MAX_SCROLL_STEPS = 15


def clean_name(text: str) -> str:
    """Player name from a name line: drops the "YOU" tag and one-character
    tokens (platform / crown icons read as letters)."""
    tokens = [t for t in text.split() if len(normalize(t)) > 1]
    if tokens and normalize(tokens[-1]) == normalize("YOU"):
        tokens.pop()
    return " ".join(tokens)


def name_score(name: str, text: str) -> tuple[float, int]:
    """Fuzzy name match score and length difference. The platform icon after
    a name is read as junk letters ("Killa1337_kl", "Killa1337_EzJ"), on
    either side, so the shorter text is searched inside the longer one."""
    a, b = normalize(name), normalize(text)
    short, long_ = sorted((a, b), key=len)
    if len(short) < 3:
        return 0.0, 99
    best = similarity(short, long_)
    # Junk on both sides ("tigiki" vs "tigiezj"): also compare with up to
    # JUNK_MAX trailing characters cut off each, at a small cost per character.
    for ta in range(JUNK_MAX + 1):
        for tb in range(JUNK_MAX + 1):
            x, y = a[:len(a) - ta], b[:len(b) - tb]
            if (ta or tb) and min(len(x), len(y)) >= 4:
                s, l = sorted((x, y), key=len)
                best = max(best, similarity(s, l) - JUNK_COST * (ta + tb))
    return best, len(long_) - len(short)


def name_matches(name: str, text: str, threshold: float) -> bool:
    return name_score(name, text)[0] >= threshold


def best_row(rows: list["Row"], name: str, threshold: float) -> "Row | None":
    """Best matching row: highest score, then the closest length."""
    scored = [(name_score(name, r.name.text), r) for r in rows]
    scored = [((s, -d), r) for (s, d), r in scored if s >= threshold]
    return max(scored, key=lambda x: x[0])[1] if scored else None


@dataclass
class Row:
    name: OcrLine
    status: OcrLine | None

    @property
    def text(self) -> str:
        return clean_name(self.name.text)

    @property
    def status_text(self) -> str:
        return self.status.text if self.status else ""


@dataclass
class PartyInfo:
    ok: bool                       # party section was found on the panel
    count: int = 0                 # members including the bot
    own: str = ""                  # own name (first row, the one with "YOU")
    own_status: str = ""           # status line under the own row ("Battle Royale", ...)
    others: list[str] = field(default_factory=list)
    debug: list[str] = field(default_factory=list)

    @property
    def sitting_out(self) -> bool:
        """The own status line says "Sitting Out"."""
        return bool(self.own_status) and similarity(normalize(SITTING_OUT_TEXT),
                                                    normalize(self.own_status)) >= 0.8


class SocialReader:
    def __init__(self, vision: Vision) -> None:
        self.vision = vision

    def lines(self, frame: Image.Image) -> list[OcrLine]:
        # 2x gray reads the section headers and the yellow "Invited you to
        # their party!" line, which the plain pass misses.
        return self.vision.ocr_region(frame, MENU_PANEL, scale=2, gray=True)

    def rows(self, frame: Image.Image, lines: list[OcrLine]) -> list[Row]:
        sx = frame.width / REF_W
        sy = self.vision.scale_y(frame)
        col = sorted((l for l in lines if NAME_COL_X[0] * sx <= l.x <= NAME_COL_X[1] * sx),
                     key=lambda l: l.y)
        rows: list[Row] = []
        i = 0
        while i < len(col):
            name = col[i]
            status = None
            if i + 1 < len(col) and col[i + 1].y - name.y <= STATUS_MAX_DY * sy:
                status = col[i + 1]
                i += 1
            i += 1
            if status and similarity(normalize("members"), status.norm) >= 0.6:
                continue  # "Party / 4 members" tile (OCR: "mombors")
            rows.append(Row(name, status))
        return rows

    def read_party(self, frame: Image.Image, lines: list[OcrLine], threshold: float) -> PartyInfo:
        dbg = [f"social OCR: {[l.text for l in lines]}"]
        if not find_line(lines, "Social", 0.85):
            dbg.append("not on the Social list")  # a profile page also has "Party Members"
            return PartyInfo(False, debug=dbg)
        header = next((h for h in (find_line(lines, p, 0.85) for p in PARTY_HEADERS) if h), None)
        if header is None:
            dbg.append("party header not found")
            return PartyInfo(False, debug=dbg)
        below = [l for l in lines if l.y > header.y]
        ends = [e.y for e in (find_line(below, p, 0.85) for p in SECTION_ENDS) if e]
        bottom = min(ends) if ends else frame.height
        members = [r for r in self.rows(frame, lines) if header.y < r.name.y < bottom]
        if not members:
            dbg.append("no member rows under the party header")
            return PartyInfo(False, debug=dbg)
        # The own row comes first. Its yellow "YOU" badge is not read by OCR.
        own = members[0]
        others = [r.text for r in members[1:] if r.text]
        info = PartyInfo(True, len(members), own.text, own.status_text, others, dbg)
        dbg.append(f"party: count={info.count} own={info.own!r} "
                   f"own status={info.own_status!r} others={others}")
        return info

    def friend_row(self, rows: list[Row], lines: list[OcrLine], name: str,
                   threshold: float) -> Row | None:
        """Row of `name` in the Friends section. Party and invite rows of the
        same name open other pages, so only rows under the "Friends" header
        count; with the header scrolled out of view, the whole screen is the
        friend list unless an earlier section is still visible."""
        header = find_line(lines, "Friends", 0.9)
        if header:
            top = header.y
        elif any(find_line(lines, p, 0.85) for p in PARTY_HEADERS + SECTION_ENDS):
            return None
        else:
            top = -1.0
        return best_row([r for r in rows if r.name.y > top], name, threshold)

    def invite_row(self, rows: list[Row], name: str, threshold: float) -> Row | None:
        """Received invite from `name` (name row with "Invited you to their party!").

        The sender's name comes from OCR on the sender's screen, with its own
        icon junk ("Tigikl"), and is read again here with other junk. So a
        weaker match counts too, and a single invite on the list is taken
        even without a name match: the relay message already says it comes."""
        invites = self.invite_rows(rows)
        if not name:
            return invites[0] if invites else None
        row = best_row(invites, name, min(threshold, INVITE_NAME_THRESHOLD))
        if row is None and len(invites) == 1:
            row = invites[0]
            log(f"Party: invite row {row.text!r} does not match {name!r}; "
                "it is the only invite, taking it.", "warn")
        return row

    @staticmethod
    def invite_rows(rows: list[Row]) -> list[Row]:
        return [r for r in rows if r.status and find_line([r.status], INVITED_TEXT)]


class PartyActions:
    """Click flows on the Social panel. Every flow opens the panel itself and
    closes it at the end, so the bot loop finds the normal screen again."""

    def __init__(self, win: GameWindow, vision: Vision, dbg: DebugRecorder,
                 sleep: Callable[[float], None], threshold: float) -> None:
        self.win = win
        self.vision = vision
        self.reader = SocialReader(vision)
        self.dbg = dbg
        self.sleep = sleep
        self.threshold = threshold

    # -- panel helpers ------------------------------------------------------
    def _capture(self) -> tuple[Image.Image | None, list[OcrLine]]:
        frame = self.win.capture()
        return frame, (self.reader.lines(frame) if frame is not None else [])

    def _click_ref(self, frame: Image.Image, ref_xy) -> None:
        self.win.click(*self.vision.point(frame, ref_xy))

    def _click_line(self, line: OcrLine) -> None:
        cx, cy = line.center
        self.win.click(round(cx), round(cy))

    def open_social(self, timeout: float = 6.0) -> bool:
        """ESC panel open on the Social tab. In the lobby an ESC press is
        sometimes lost, so ESC is pressed again while no panel shows up."""
        frame, lines = self._capture()
        if frame is None:
            return False
        if find_line(lines, "Social", 0.85):
            return True
        if not (self.vision.menu_open(frame, lines) and self.vision.panel_tabs_visible(frame)):
            if not self.win.press("esc"):
                return False
        esc_at = time.time()
        end = esc_at + timeout
        tab_clicked = 0.0
        while time.time() < end:
            self.sleep(0.25)
            frame, lines = self._capture()
            if frame is None:
                return False
            if find_line(lines, "Social", 0.85):
                return True
            now = time.time()
            # Only with the tab bar seen: without the panel the Social tab
            # position is the V-bucks button of the lobby top bar.
            if self.vision.menu_open(frame, lines) and self.vision.panel_tabs_visible(frame):
                if now - tab_clicked > 1.0:
                    self._click_ref(frame, SOCIAL_TAB)
                    tab_clicked = now
            elif now - esc_at > 1.5:
                log("Party: Social panel not open - pressing ESC again", "warn")
                self.win.press("esc")
                esc_at = now
        self.dbg.save(frame, "social_not_open", [f"menu OCR: {[l.text for l in lines]}"])
        return False

    def close_menu(self) -> None:
        """ESC until the panel is gone (a profile page needs one ESC more)."""
        for _ in range(4):
            frame, lines = self._capture()
            if frame is None or not self.vision.menu_open(frame, lines):
                return
            self.win.press("esc")
            self.sleep(0.6)

    def _scroll(self, frame: Image.Image, notches: int) -> None:
        self.win.scroll(*self.vision.point(frame, SCROLL_POINT), notches)

    def _scroll_top(self) -> None:
        frame = self.win.capture()
        if frame is not None:
            self._scroll(frame, SCROLL_TOP)
            self.sleep(0.4)

    def _search(self, pick: Callable[[list[Row], list[OcrLine]], Row | None]
                ) -> tuple[Image.Image | None, Row | None]:
        """Scroll from the top down until `pick` returns a row, or the list end."""
        self._scroll_top()
        prev = None
        frame = None
        for _ in range(MAX_SCROLL_STEPS):
            frame, lines = self._capture()
            if frame is None:
                return None, None
            row = pick(self.reader.rows(frame, lines), lines)
            if row:
                return frame, row
            texts = [l.text for l in lines]
            if texts == prev:
                break  # list end: scrolling changed nothing
            prev = texts
            self._scroll(frame, -SCROLL_STEP)
            self.sleep(0.35)
        return frame, None

    def _wait_button(self, label: str, timeout: float = 3.0) -> tuple[Image.Image | None, OcrLine | None]:
        end = time.time() + timeout
        frame = None
        while time.time() < end:
            self.sleep(0.25)
            frame, lines = self._capture()
            if frame is None:
                return None, None
            btn = find_line(lines, label, BUTTON_THRESHOLD)
            if btn:
                return frame, btn
        return frame, None

    # -- flows --------------------------------------------------------------
    def read_party(self) -> PartyInfo:
        """Open the panel, read the party section at the top, close the panel."""
        if not self.open_social():
            return PartyInfo(False, debug=["Social panel did not open"])
        try:
            self._scroll_top()
            frame, lines = self._capture()
            if frame is None:
                return PartyInfo(False)
            info = self.reader.read_party(frame, lines, self.threshold)
            self.dbg.save(frame, "party_read", info.debug)
            return info
        finally:
            self.close_menu()

    def invite(self, names: list[str]) -> list[str]:
        """Invite each friend from the Friends list. Returns the names invited."""
        if not self.open_social():
            log("Party: Social panel did not open; no invites sent.", "warn")
            return []
        done: list[str] = []
        try:
            for name in names:
                frame, row = self._search(
                    lambda rows, lines: self.reader.friend_row(rows, lines, name, self.threshold))
                if row is None:
                    log(f"Party: [bold]{name}[/] not found in the friend list.", "warn")
                    self.dbg.save(frame, "invite_friend_missing", [f"name: {name}"])
                    continue
                log(f"Party: opening [bold]{row.text}[/] ({row.status_text})", "action")
                self._click_line(row.name)
                frame, btn = self._wait_button(INVITE_BUTTON)
                if btn is None:
                    # Offline, or already in the party: no invite button.
                    log(f"Party: no 'Invite to party' for [bold]{name}[/]; skipped.", "warn")
                    self.dbg.save(frame, "invite_no_button", [f"name: {name}"])
                    self.win.press("esc")  # back to the list
                    self.sleep(0.6)
                    continue
                log(f"Party: inviting [bold]{name}[/]", "action")
                self.dbg.save(frame, "invite_click", [f"name: {name}"])
                self._click_line(btn)
                done.append(name)
                self.sleep(0.8)  # the game returns to the list by itself
        finally:
            self.close_menu()
        return done

    def accept(self, sender: str, timeout: float = 20.0) -> bool:
        """Accept the party invite from `sender`. The invite can show up a few
        seconds after the relay message, so the list is searched again until
        `timeout`."""
        if not self.open_social():
            log("Party: Social panel did not open; invite not accepted.", "warn")
            return False
        try:
            end = time.time() + timeout
            frame = None
            seen: list[str] = []  # every row read, for the debug file

            def pick(rows: list[Row], lines: list[OcrLine]) -> Row | None:
                seen.extend(f"{r.text!r} | {r.status_text!r}" for r in rows
                            if f"{r.text!r} | {r.status_text!r}" not in seen)
                return self.reader.invite_row(rows, sender, self.threshold)

            while time.time() < end:
                frame, row = self._search(pick)
                if row is None:
                    self.sleep(2.0)
                    continue
                log(f"Party: opening the invite from [bold]{row.text}[/]", "action")
                self._click_line(row.name)
                frame, btn = self._wait_button(ACCEPT_BUTTON)
                if btn is None:
                    self.dbg.save(frame, "accept_no_button", [f"sender: {sender}"])
                    self.win.press("esc")
                    self.sleep(0.6)
                    continue
                log(f"Party: accepting the invite from [bold]{sender}[/]", "ok")
                self.dbg.save(frame, "accept_click", [f"sender: {sender}"])
                self._click_line(btn)
                self.sleep(1.5)
                return True
            invites = [s for s in seen if "invited" in s.lower()]
            log(f"Party: no invite from [bold]{sender}[/] in {timeout:g} s "
                f"(invite rows read: {', '.join(invites) or 'none'}).", "warn")
            self.dbg.save(frame, "accept_missing", [f"sender: {sender}", "rows read:"] + seen)
            return False
        finally:
            self.close_menu()
