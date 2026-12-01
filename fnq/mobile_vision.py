"""Screen detection for mobile Fortnite on the cloud phone stream.

No fixed positions: every decision comes from the OCR text of the whole
stream (words and where they are) plus a colour check around the found text.
The only non-text target, the menu icon (three white bars), is found by its
shape (find_menu_icons).
"""

from __future__ import annotations

from dataclasses import dataclass, field
from enum import Enum

import numpy as np
from PIL import Image

from .ocr import OcrLine, find_line, normalize, similarity


class MState(Enum):
    NO_STREAM = "No phone stream"
    ERROR_DIALOG = "Error dialog"
    STILL_HERE = "Lobby - are you still here?"
    CONFIRM_LEAVE = "Leave - confirm"
    LOBBY_NOT_READY = "Lobby - not ready"
    LOBBY_QUEUED = "Lobby - ready / matchmaking"
    LOBBY_SITTING_OUT = "Lobby - sitting out"
    LOBBY = "Lobby"
    LOADING = "Loading"
    RECAP = "Match recap"
    REWARD = "Reward screen"
    TAP_CONTINUE = "Tap to continue"
    MENU = "Menu open"
    SURVEY = "Survey"
    SPECTATING = "Spectating"
    OTHER = "In match / other"


LOBBY_MSTATES = {MState.LOBBY_NOT_READY, MState.LOBBY_QUEUED, MState.LOBBY_SITTING_OUT,
                 MState.LOBBY, MState.STILL_HERE}

# The mobile lobby top bar is icons only; its text buttons are bottom right
# (CHAT, EMOTE, BACK) plus PLAY under the first tab icon.
LOBBY_WORDS = ("CHAT", "EMOTE", "BACK", "PLAY")
LOBBY_MIN_WORDS = 2
MODE_WORDS = ("BATTLE ROYALE", "ZERO BUILD", "SQUAD", "WAITING FOR PLAYERS", "FINDING SERVER")
DISMISS_BUTTONS = ("GOT IT",)  # notices over the lobby ("New Gizmo Available")
LOADING_WORDS = ("CONNECTING", "LOADING")  # anywhere, strict match
LOADING_TAIL = "NECTING"  # "Connecting." bottom left, start often cut
LOADING_MAX_X, LOADING_MIN_Y = 0.3, 0.5  # its area, as shares of the stream
LOADING_MAX_LINES = 5  # loading screens hold little text besides it
# Error / problem dialogs, and the Android "app isn't responding" dialog.
ERROR_WORDS = ("THERE WAS A PROBLEM", "PROBLEM", "ERROR", "DISCONNECTED", "CONNECTION LOST",
               "UNABLE TO", "FAILED", "TIMED OUT", "KICKED", "SERVERS", "TRY AGAIN LATER",
               "SERVER REQUESTED THAT YOU LEAVE", "ROADBLOCK", "REMOVED FROM THE MATCH")
# The yellow dialog button (CONTINUE) under the error text, found by colour
# when OCR misses its label: only under these dialog lines (title often read
# as "WERE WASAPROBLfM"; "We hit a roadblock - You were removed from the
# match due to internet lag ..." read as "WE NITA ROADBLOCK"), in this band below them, with this size (shares of
# the stream).
ERROR_DIALOG_WORDS = ("THERE WAS A PROBLEM", "SERVER REQUESTED THAT YOU LEAVE", "ROADBLOCK",
                      "REMOVED FROM THE MATCH")
ERROR_BUTTON_BAND = 0.3
ERROR_BUTTON_MAX_DX = 0.25
ERROR_BUTTON_MIN_W, ERROR_BUTTON_MAX_W = 0.04, 0.4
ERROR_BUTTON_MIN_H, ERROR_BUTTON_MAX_H = 0.02, 0.15
ERROR_BUTTON_MAX_GAP = 0.04  # label rows inside the button
ERROR_BUTTONS = ("RECONNECT", "RETRY", "TRY AGAIN", "CONTINUE", "OK", "CLOSE")
ANR_WORDS = ("ISN'T RESPONDING", "NOT RESPONDING")
SPECTATE_WORD = "SPECTATING"
SPECTATE_MAX_Y = 0.15  # the banner's top, as a share of the stream height
# After an elimination the phone spectates with RETURN TO LOBBY bottom left and
# READY UP FOR NEXT MATCH bottom right, often without a readable SPECTATING.
NEXT_MATCH_WORDS = "NEXT MATCH"
# The Social panel (menu) lists party members with CHAT / EMOTE words, so it
# must not read as the lobby.
SOCIAL_PANEL_WORDS = ("PARTY MEMBERS", "GAME MEMBERS", "ALLOW MICROPHONE")
SITTING_OUT_WORDS = ("SITTING OUT",)
PARTY_IN_MATCH_WORDS = ("WATCH", "SPECTATE")
LEAVE_ITEMS = ("RETURN TO LOBBY", "LEAVE MATCH", "LEAVE GAME", "QUIT MATCH")
CONFIRM_WORDS = ("ARE YOU SURE", "LEAVE MATCH?", "LEAVE THE MATCH", "QUIT")
CONFIRM_BUTTONS = ("CONFIRM", "YES", "LEAVE")
# "WE WANT TO HEAR FROM YOU!" rating survey after a match: tap SKIP.
SURVEY_WORDS = ("WE WANT TO HEAR FROM YOU", "SELECT A RATING", "PROVIDING FEEDBACK IS OPTIONAL")
SURVEY_BUTTON = "SKIP"
MENU_WORDS = ("SOCIAL", "PARTY", "SETTINGS", "REPORT", "EMOTE", "FRIENDS")

# Colours of buttons (stream compression shifts them, so a wide tolerance).
YELLOW_MIN_RG, YELLOW_MAX_B = 170, 120      # READY button
MENU_ICON_TOP_SHARE = 0.15  # the menu icon sits in the top part of the stream
BUTTON_TOL = 70


@dataclass
class MDetection:
    state: MState
    click: tuple[int, int] | None = None   # stream coords to tap for this state
    label: str = ""                        # what the click is
    leave_click: tuple[int, int] | None = None  # "Return to lobby" item when visible
    debug: list[str] = field(default_factory=list)


def _button(lines: list[OcrLine], phrase: str, threshold: float = 0.8,
            slack: int = 3) -> OcrLine | None:
    """A line that is (almost only) `phrase`: a button label, not a sentence."""
    target = normalize(phrase)
    cands = [l for l in lines if len(l.norm) <= len(target) + slack]
    return find_line(cands, phrase, threshold)


def _any(lines: list[OcrLine], phrases, threshold: float = 0.8) -> OcrLine | None:
    for p in phrases:
        hit = find_line(lines, p, threshold)
        if hit:
            return hit
    return None


def _center(line: OcrLine) -> tuple[int, int]:
    cx, cy = line.center
    return round(cx), round(cy)


def _around(frame: Image.Image, line: OcrLine) -> list[tuple[int, int, int]]:
    """Pixels just outside the text box (left, right, above, below): the
    button background when the text is a button label."""
    cx, cy = line.center
    d = max(3.0, line.h * 0.45)
    pts = [(line.x - d, cy), (line.x + line.w + d, cy), (cx, line.y - d * 0.7),
           (cx, line.y + line.h + d * 0.7), (line.x - d, line.y + line.h)]
    out = []
    for x, y in pts:
        x = min(max(0, round(x)), frame.width - 1)
        y = min(max(0, round(y)), frame.height - 1)
        out.append(frame.getpixel((x, y))[:3])
    return out


def _spectating(frame: Image.Image, lines: list[OcrLine]) -> OcrLine | None:
    """The spectating banner "SPECTATING: <name>" top left, on a dark blue bar.
    The line must start with the whole word: a short line such as "Seating"
    (OCR of "Searching") scores 0.82 against SPECTATING, and the kill feed
    "<name> is now spectating you" (often read as "is now spectating pu" or
    "spec tatyg you") is a teammate watching the phone, not the phone
    spectating. The banner is also in the top band of the stream; the kill
    feed is in the lower half."""
    target = normalize(SPECTATE_WORD)
    max_y = frame.size[1] * SPECTATE_MAX_Y
    for line in lines:
        head = line.norm[:len(target) + 1]  # one junk character before it
        if (line.y <= max_y and len(head) >= len(target) - 1
                and similarity(target, head) >= 0.8):
            return line
    return None


def _loading(frame: Image.Image, lines: list[OcrLine]) -> OcrLine | None:
    """"Connecting." bottom left of the loading screens. Its start is often
    cut ("nectin", "myecting"), so the tail is matched loosely, but only as a
    short line in the lower-left part of a nearly empty screen: in a match the
    quest "Collect Map" reads as "0 Conect Map" among many HUD lines. The area
    is wide because Windows OCR sometimes reports boxes at 2/3 of their place."""
    w, h = frame.size
    tail = normalize(LOADING_TAIL)
    if len(lines) <= LOADING_MAX_LINES:
        for line in lines:
            cx, cy = line.center
            if (cx < w * LOADING_MAX_X and cy > h * LOADING_MIN_Y
                    and 4 <= len(line.norm) <= len(tail) + 6
                    and similarity(tail, line.norm) >= 0.6):
                return line
    return _any(lines, LOADING_WORDS, 0.9)


def is_yellow(px) -> bool:
    r, g, b = px
    return r >= YELLOW_MIN_RG and g >= YELLOW_MIN_RG and b <= YELLOW_MAX_B


def _yellow_button_below(frame: Image.Image, anchor: OcrLine) -> tuple[int, int] | None:
    """Centre of the first yellow button under `anchor` (the lowest dialog
    text line), near the middle of the stream. Only the first block of
    yellow rows counts: the blurred lobby behind can hold yellow further down."""
    w, h = frame.size
    y0 = min(h, round(anchor.y + anchor.h))
    y1 = min(h, round(y0 + h * ERROR_BUTTON_BAND))
    x0 = max(0, round(w / 2 - w * ERROR_BUTTON_MAX_DX))
    x1 = min(w, round(w / 2 + w * ERROR_BUTTON_MAX_DX))
    if y1 - y0 < 3 or x1 - x0 < 3:
        return None
    a = np.asarray(frame.crop((x0, y0, x1, y1)).convert("RGB"), dtype=np.int16)
    mask = ((a[..., 0] >= YELLOW_MIN_RG) & (a[..., 1] >= YELLOW_MIN_RG)
            & (a[..., 2] <= YELLOW_MAX_B))
    rows = np.flatnonzero(mask.sum(axis=1) >= w * ERROR_BUTTON_MIN_W)
    if not len(rows):
        return None
    # First run of yellow rows; the black label rows inside the button have
    # too little yellow, so a gap up to the text height is allowed.
    gap = max(2, round(h * ERROR_BUTTON_MAX_GAP))
    end = 0
    while end + 1 < len(rows) and rows[end + 1] - rows[end] <= gap:
        end += 1
    top, bottom = int(rows[0]), int(rows[end])
    if not h * ERROR_BUTTON_MIN_H <= bottom - top + 1 <= h * ERROR_BUTTON_MAX_H:
        return None
    cols = np.flatnonzero(mask[top:bottom + 1].any(axis=0))
    left, right = int(cols[0]), int(cols[-1])
    if not w * ERROR_BUTTON_MIN_W <= right - left + 1 <= w * ERROR_BUTTON_MAX_W:
        return None
    return x0 + (left + right) // 2, y0 + (top + bottom) // 2


def find_menu_icons(frame: Image.Image) -> list[tuple[int, int]]:
    """Centres of "hamburger" icons (three equal white bars stacked with equal
    gaps) in the top part of the stream, right side first.

    Works on the shape, so the icon is found wherever the layout puts it.
    """
    w, h = frame.size
    x0, y_end = w // 2, max(1, int(h * MENU_ICON_TOP_SHARE))
    a = np.asarray(frame.crop((x0, 0, w, y_end)).convert("RGB"), dtype=np.int16)
    white = a.min(axis=2) >= 185
    min_len, max_len = max(6, round(w * 0.010)), max(12, round(w * 0.05))
    # Horizontal white runs per row -> bars (runs with the same x extent on
    # consecutive rows).
    bars: list[list[int]] = []  # [x_start, x_end, y_top, y_bottom]
    open_bars: list[list[int]] = []
    for y in range(white.shape[0]):
        row = white[y]
        edges = np.flatnonzero(np.diff(np.concatenate(([0], row.astype(np.int8), [0]))))
        runs = [(int(s), int(e) - 1) for s, e in zip(edges[::2], edges[1::2])
                if min_len <= e - s <= max_len]
        still_open = []
        for s, e in runs:
            for bar in open_bars:
                if abs(bar[0] - s) <= 2 and abs(bar[1] - e) <= 2 and bar[3] == y - 1:
                    bar[3] = y
                    still_open.append(bar)
                    break
            else:
                bar = [s, e, y, y]
                bars.append(bar)
                still_open.append(bar)
        open_bars = still_open
    # Bars: much wider than tall, at least 2 px thick.
    bars = [b for b in bars
            if 2 <= b[3] - b[2] + 1 and (b[3] - b[2] + 1) * 2.5 <= (b[1] - b[0] + 1)]
    icons: list[tuple[int, int]] = []
    bars.sort(key=lambda b: (b[0], b[2]))
    for i, a1 in enumerate(bars):
        same = [b for b in bars[i:] if abs(b[0] - a1[0]) <= 2 and abs(b[1] - a1[1]) <= 2]
        same.sort(key=lambda b: b[2])
        for j in range(len(same) - 2):
            b1, b2, b3 = same[j], same[j + 1], same[j + 2]
            g1, g2 = b2[2] - b1[2], b3[2] - b2[2]
            width = b1[1] - b1[0] + 1
            if (0 < g1 <= width * 0.6 and abs(g1 - g2) <= 2
                    and _isolated(white, b1[0], b1[1], b1[2], b3[3])):
                cx = x0 + (b1[0] + b1[1]) // 2
                cy = (b1[2] + b3[3]) // 2
                if all(abs(cx - x) > 4 or abs(cy - y) > 4 for x, y in icons):
                    icons.append((cx, cy))
                break
    icons.sort(key=lambda p: (-p[0], p[1]))
    return icons


def _isolated(white: np.ndarray, xl: int, xr: int, yt: int, yb: int) -> bool:
    """The icon stands alone: little white just outside its box (a stripe
    pattern in the game world continues past it)."""
    h, w = white.shape
    pad = max(3, (xr - xl) // 4)
    strips = []
    if xl - pad >= 0:
        strips.append(white[yt:yb + 1, xl - pad])
    if xr + pad < w:
        strips.append(white[yt:yb + 1, xr + pad])
    if yt - pad >= 0:
        strips.append(white[yt - pad, xl:xr + 1])
    if yb + pad < h:
        strips.append(white[yb + pad, xl:xr + 1])
    return len(strips) >= 3 and all(st.mean() < 0.2 for st in strips)


def detect(frame: Image.Image, lines: list[OcrLine]) -> MDetection:
    """Mobile screen state from one stream frame and its OCR lines."""
    dbg = [f"OCR: {[l.text for l in lines]}"]

    # Dialogs cover every screen, so they come first.
    if _any(lines, ANR_WORDS):
        wait = _button(lines, "WAIT", 0.85)
        if wait:
            return MDetection(MState.ERROR_DIALOG, _center(wait), "WAIT (app not responding)", debug=dbg)
    err = _any(lines, ERROR_WORDS, 0.85)
    if err:
        for b in ERROR_BUTTONS:
            btn = _button(lines, b, 0.9 if len(b) <= 3 else 0.8, slack=1 if len(b) <= 3 else 3)
            if btn and btn is not err:
                dbg.append(f"error: {err.text!r}, button {btn.text!r}")
                return MDetection(MState.ERROR_DIALOG, _center(btn), b, debug=dbg)
        # OCR often misses the black-on-yellow CONTINUE ("There was a problem
        # - The server requested that you leave the match.").
        # Only for the dialog's own words: short ones such as ERROR or FAILED
        # also show in a match, with yellow HUD below them.
        texts = [l for l in lines if _any([l], ERROR_DIALOG_WORDS, 0.75)]
        yellow = _yellow_button_below(frame, max(texts, key=lambda l: l.y)) if texts else None
        dbg.append(f"error: {err.text!r}, no button text, yellow button: {yellow}")
        if yellow:
            return MDetection(MState.ERROR_DIALOG, yellow, "CONTINUE (yellow button)", debug=dbg)

    # The survey covers the lobby, and its "Ready up" party toast holds a READY.
    survey = _any(lines, SURVEY_WORDS, 0.8)
    if survey:
        skip = _button(lines, SURVEY_BUTTON, 0.9, slack=1)
        dbg.append(f"survey: {survey.text!r}, skip: {skip.text if skip else None}")
        if skip:
            return MDetection(MState.SURVEY, _center(skip), "SKIP (survey)", debug=dbg)

    if find_line(lines, "STILL HERE", 0.75):
        ready = _button(lines, "READY", 0.8)
        if ready:
            return MDetection(MState.STILL_HERE, _center(ready), "READY (still here?)", debug=dbg)

    if _any(lines, CONFIRM_WORDS, 0.85):
        for b in CONFIRM_BUTTONS:
            btn = _button(lines, b, 0.85, slack=2)
            if btn:
                return MDetection(MState.CONFIRM_LEAVE, _center(btn), b, debug=dbg)

    social = _any(lines, SOCIAL_PANEL_WORDS, 0.8)
    if social:
        leave = _any(lines, LEAVE_ITEMS, 0.8)
        dbg.append(f"social panel: {social.text!r}")
        return MDetection(MState.MENU, leave_click=_center(leave) if leave else None, debug=dbg)

    lobby_hits = [w for w in LOBBY_WORDS if _button(lines, w, 0.75, slack=2)]
    button = _button(lines, "READY", 0.8, slack=2) or _button(lines, "CANCEL", 0.8, slack=2)
    mode = _any(lines, MODE_WORDS, 0.8)
    dbg.append(f"lobby words: {lobby_hits}, button: {button.text if button else None}, "
               f"mode: {mode.text if mode else None}")
    if len(lobby_hits) >= LOBBY_MIN_WORDS or (button and mode):
        return _detect_lobby(frame, lines, dbg)

    loading = _loading(frame, lines)
    if loading:
        dbg.append(f"loading: {loading.text!r}")
        return MDetection(MState.LOADING, debug=dbg)

    claim = _button(lines, "CLAIM", 0.85, slack=4)  # "CLAIM" / "CLAIM ALL"
    if claim:
        return MDetection(MState.REWARD, _center(claim), "CLAIM", debug=dbg)

    leave = _any(lines, LEAVE_ITEMS, 0.8)
    leave_click = _center(leave) if leave else None
    if leave and find_line(lines, "PLAY AGAIN", 0.75):
        return MDetection(MState.RECAP, leave_click, leave.text, leave_click, debug=dbg)
    if leave and find_line(lines, NEXT_MATCH_WORDS, 0.8):
        dbg.append(f"spectating buttons: {leave.text!r}")
        return MDetection(MState.SPECTATING, leave_click=leave_click, debug=dbg)

    tap = find_line(lines, "TAP TO CONTINUE", 0.8) or find_line(lines, "TAP ANYWHERE", 0.8)
    if tap:
        return MDetection(MState.TAP_CONTINUE, _center(tap), "tap to continue", debug=dbg)

    menu_hits = [w for w in MENU_WORDS if _button(lines, w, 0.85, slack=6)]
    if leave or len(menu_hits) >= 2:
        dbg.append(f"menu words: {menu_hits}")
        return MDetection(MState.MENU, leave_click=leave_click, debug=dbg)

    if _spectating(frame, lines):
        return MDetection(MState.SPECTATING, debug=dbg)

    # A lone centred CONTINUE (match end screens, notices).
    cont = _button(lines, "CONTINUE", 0.85, slack=2)
    if cont and abs(cont.center[0] - frame.width / 2) < frame.width * 0.25:
        return MDetection(MState.TAP_CONTINUE, _center(cont), "CONTINUE", debug=dbg)
    return MDetection(MState.OTHER, debug=dbg)


def _detect_lobby(frame: Image.Image, lines: list[OcrLine], dbg: list[str]) -> MDetection:
    ready = _button(lines, "READY", 0.8, slack=2)
    if ready:
        around = _around(frame, ready)
        # The READY button is under the mode panel ("BATTLE ROYALE", "Squad").
        mode = _any(lines, MODE_WORDS, 0.8)
        under_mode = bool(mode and ready.y > mode.y and abs(ready.center[0] - mode.center[0])
                          < max(mode.w, ready.w) * 1.5)
        dbg.append(f"READY {ready.text!r} button pixels: {around}, under mode panel: {under_mode}")
        if sum(is_yellow(p) for p in around) >= 2 or under_mode:
            return MDetection(MState.LOBBY_NOT_READY, _center(ready), "READY", debug=dbg)
    for b in DISMISS_BUTTONS:
        btn = _button(lines, b, 0.75, slack=2)
        if btn:
            return MDetection(MState.LOBBY, _center(btn), b, debug=dbg)
    if _any(lines, SITTING_OUT_WORDS, 0.8):
        return MDetection(MState.LOBBY_SITTING_OUT, debug=dbg)
    if any(_button(lines, w, 0.85, slack=1) for w in PARTY_IN_MATCH_WORDS):
        return MDetection(MState.LOBBY_SITTING_OUT, debug=dbg + ["party in a match (WATCH)"])
    if _button(lines, "CANCEL", 0.85, slack=2):
        return MDetection(MState.LOBBY_QUEUED, debug=dbg)
    return MDetection(MState.LOBBY, debug=dbg)
