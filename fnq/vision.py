"""Screen state detection.

All positions are defined for a 1280x720 game client area (the reference
screenshots) and scaled to the real client size, so any 16:9 window size works.
Detection uses OCR first and a pixel colour check as a second condition, so a
single misread does not trigger an action.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from enum import Enum
from typing import Callable

from PIL import Image

from .ocr import OcrLine, OcrReader, find_line

REF_W, REF_H = 1280, 720

# Regions as (left, top, right, bottom) in reference coordinates.
TOP_NAV = (100, 20, 920, 62)        # lobby top bar: PLAY, SHOP, LOCKER, ...
LOBBY_PANEL = (30, 360, 310, 645)   # "Waiting for Players" / "Finding Server" + button
LOADING_TEXT = (0, 560, 640, 720)   # "CONNECTING.." on the loading screen
SQUAD_LIST = (20, 470, 260, 660)    # bottom-left teammate names in a match
MENU_PANEL = (830, 0, 1280, 720)    # right side panel opened with ESC
RECAP_BUTTONS = (840, 220, 1260, 360)  # "RETURN TO LOBBY" / "PLAY AGAIN" after a match
ERROR_DIALOG = (240, 220, 1040, 560)   # centered "THERE WAS A PROBLEM" dialog + CONTINUE
PLACEMENT = (300, 0, 980, 220)      # "YOU PLACED #N" banner after the match ends
REWARD_BUTTONS = (240, 590, 1040, 715)  # "CLAIM" / "CLAIM ALL" under a reward ("TREASURE FOUND!")
# Key prompt right of the screen centre: "Space TO JUMP" on the battle bus,
# "Space ENTER FREE FALL" / "Space TO DEPLOY ..." while falling. The falling
# prompts also show on the pregame island (launch pads), "TO JUMP" does not.
BUS_PROMPT = (660, 355, 1060, 435)
# "YOU PLACED" sits around y=135 on the elimination screen and moves up to
# y=45 on the following XP screen. Below this line = first screen.
PLACEMENT_XP_MAX_Y = 90
# The italic banner font is read by Windows OCR as "VOVPUCED #20".
PLACEMENT_WORDS = ("YOU PLACED", "VOVPUCED")

# Points as (x, y) in reference coordinates.
READY_PIXEL = (260, 590)            # inside the READY / CANCEL / WATCH button
HAMBURGER = (1118, 46)              # hamburger tab in the ESC panel
MENU_DARK_POINTS = [(850, 250), (850, 640), (1230, 640), (1230, 690)]
# Gaps between the tab icons at the top of the ESC panel (Social, chat,
# settings, hamburger). Grey there (~(65, 60, 80)) means the tab bar is shown.
# In the lobby without the panel the V-bucks counter sits under the Social
# tab, so a tab click without this check can open the V-bucks page.
PANEL_TAB_GAPS = [(925, 46), (1000, 46), (1080, 46), (1150, 46)]
PANEL_TAB_GAP_MIN = 40              # every channel between these (dark lobby
PANEL_TAB_GAP_MAX = 110             # pages are near black) ...
PANEL_TAB_GAP_SPREAD = 40           # ... and channels this close (no colour)
PANEL_TAB_GAPS_MIN = 3
# PLAY tab of the lobby top bar: the party and the READY button are on it.
PLAY_TAB = (168, 45)
# Own health bar (bottom left): start of the green bar and the white "+" icon.
# Visible whenever the own in-match HUD is shown and the player is alive.
HEALTH_GREEN_POINTS = [(48, 668), (60, 668)]
HEALTH_PLUS_POINT = (34, 668)

READY_YELLOW = (247, 255, 26)
BUTTON_YELLOW = (255, 245, 0)       # CONTINUE button of the error dialog
CANCEL_CREAM = (255, 228, 173)
CLAIM_CREAM = (255, 235, 192)       # CLAIM / CLAIM ALL button of the reward screen
NOT_YET_CREAM = (255, 237, 205)     # NOT YET button of the "ARE YOU STILL HERE?" dialog
COLOR_TOLERANCE = 45
MENU_DARK_MAX = 60                  # every channel below this = panel background

NAV_WORDS = ("SHOP", "LOCKER", "QUESTS", "COMPETE", "CAREER", "TREASURE")
NAV_MIN_WORDS = 2
LOADING_WORDS = ("CONNECTING", "LOADING")
# Squad list OCR variants as (upscale, mode), in this order. The contrast
# variant (inverted, stretched) runs last: it only matters when the others
# missed a name.
SQUAD_PASSES = ((2, "gray"), (3, "gray"), (3, "color"), (3, "contrast"))


class State(Enum):
    NO_WINDOW = "No game window"
    LOADING = "Loading"
    LOBBY_NOT_READY = "Lobby - not ready"
    LOBBY_STILL_HERE = "Lobby - are you still here?"
    LOBBY_PARTY_IN_MATCH = "Lobby - party still in match"
    LOBBY_WAITING = "Lobby - waiting for party"
    LOBBY_MATCHMAKING = "Lobby - matchmaking"
    LOBBY_OTHER = "Lobby"
    INGAME = "In match"
    PLACEMENT = "Placement screen"
    MATCH_RECAP = "Match recap"
    REWARD = "Reward screen"
    ERROR_DIALOG = "Error dialog"
    UNKNOWN = "Transition"


LOBBY_STATES = {
    State.LOBBY_NOT_READY, State.LOBBY_STILL_HERE, State.LOBBY_PARTY_IN_MATCH, State.LOBBY_WAITING,
    State.LOBBY_MATCHMAKING, State.LOBBY_OTHER,
}


@dataclass
class Detection:
    state: State
    ready_click: tuple[int, int] | None = None   # client coords of READY button
    recap_click: tuple[int, int] | None = None   # client coords of RETURN TO LOBBY
    continue_click: tuple[int, int] | None = None  # client coords of error CONTINUE
    claim_click: tuple[int, int] | None = None   # client coords of reward CLAIM / CLAIM ALL
    not_yet_click: tuple[int, int] | None = None  # client coords of "still here?" NOT YET
    play_click: tuple[int, int] | None = None    # client coords of the lobby PLAY tab
    skip_presses: int = 0                        # SPACE presses to skip placement / XP
    squad_lines: list[OcrLine] = field(default_factory=list)
    debug: list[str] = field(default_factory=list)


def color_close(px, ref, tol=COLOR_TOLERANCE) -> bool:
    return all(abs(int(a) - int(b)) <= tol for a, b in zip(px[:3], ref))


class Vision:
    def __init__(self, ocr: OcrReader) -> None:
        self.ocr = ocr

    # -- coordinate helpers -------------------------------------------------
    @staticmethod
    def scale_y(frame: Image.Image) -> float:
        return frame.height / REF_H

    def point(self, frame: Image.Image, ref_xy) -> tuple[int, int]:
        return round(ref_xy[0] * frame.width / REF_W), round(ref_xy[1] * self.scale_y(frame))

    def region(self, frame: Image.Image, ref_box):
        l, t, r, b = ref_box
        sx, sy = frame.width / REF_W, self.scale_y(frame)
        return round(l * sx), round(t * sy), round(r * sx), round(b * sy)

    def pixel(self, frame: Image.Image, ref_xy):
        return frame.getpixel(self.point(frame, ref_xy))

    def ocr_region(self, frame: Image.Image, ref_box, scale: int = 1, gray: bool = False,
                   contrast: bool = False) -> list[OcrLine]:
        """OCR a region; returned boxes are in client (frame) coordinates.

        Small regions are upscaled so the text height stays roughly constant
        whatever the window size is.
        """
        box = self.region(frame, ref_box)
        crop = frame.crop(box)
        eff = max(1, round(scale / self.scale_y(frame)))
        lines = self.ocr.read(crop, scale=eff, gray=gray, contrast=contrast)
        for ln in lines:
            ln.x += box[0]
            ln.y += box[1]
        return lines

    # -- detection ----------------------------------------------------------
    def detect(self, frame: Image.Image,
               squad_done: Callable[[list[OcrLine]], bool] | None = None) -> Detection:
        """`squad_done`: early stop for the squad list OCR (see read_squad)."""
        dbg: list[str] = []

        # Error dialog ("THERE WAS A PROBLEM" / "Network Connection Lost") can
        # cover any screen, so it is checked first.
        dialog = self.ocr_region(frame, ERROR_DIALOG)
        dbg.append(f"dialog OCR: {[l.text for l in dialog]}")
        cont = find_line(dialog, "CONTINUE", threshold=0.85)
        if cont and len(cont.norm) <= len("continue") + 2:
            # Yellow button background just left of the word.
            sy = self.scale_y(frame)
            bx, by = round(cont.x - 10 * sy), round(cont.y + cont.h / 2)
            px = frame.getpixel((max(0, bx), by))
            dbg.append(f"continue button pixel: {px[:3]}")
            if color_close(px, BUTTON_YELLOW):
                cx, cy = cont.center
                return Detection(State.ERROR_DIALOG, continue_click=(round(cx), round(cy)), debug=dbg)

        # "ARE YOU STILL HERE?" ready check (READY / NOT YET). It shows when the
        # party leader starts a ready check while the bot is not ready, which
        # usually means the bot was stopped on purpose: answer NOT YET.
        not_yet = find_line(dialog, "NOT YET", threshold=0.8)
        if not_yet and find_line(dialog, "STILL HERE", threshold=0.75):
            sy = self.scale_y(frame)
            bx, by = round(not_yet.x - 10 * sy), round(not_yet.y + not_yet.h / 2)
            px = frame.getpixel((max(0, bx), by))
            dbg.append(f"not yet button pixel: {px[:3]}")
            if color_close(px, NOT_YET_CREAM):
                cx, cy = not_yet.center
                return Detection(State.LOBBY_STILL_HERE, not_yet_click=(round(cx), round(cy)), debug=dbg)

        nav = self.ocr_region(frame, TOP_NAV)
        nav_hits = [w for w in NAV_WORDS if find_line(nav, w, threshold=0.8)]
        dbg.append(f"nav OCR: {[l.text for l in nav]} -> {nav_hits}")
        if len(nav_hits) >= NAV_MIN_WORDS:
            det = self._detect_lobby(frame, dbg)
            det.play_click = self._play_tab(frame, nav)
            return det

        loading = self.ocr_region(frame, LOADING_TEXT)
        dbg.append(f"loading OCR: {[l.text for l in loading]}")
        if any(find_line(loading, w, threshold=0.8) for w in LOADING_WORDS):
            return Detection(State.LOADING, debug=dbg)

        # Reward screen ("TREASURE FOUND!"): any button with "CLAIM" in it
        # ("CLAIM" or "CLAIM ALL") closes the whole screen after a short
        # animation. The cream button background confirms the OCR hit.
        reward = self.ocr_region(frame, REWARD_BUTTONS)
        dbg.append(f"reward OCR: {[l.text for l in reward]}")
        claim = find_line(reward, "CLAIM", threshold=0.8)
        if claim:
            sy = self.scale_y(frame)
            bx, by = round(claim.x - 10 * sy), round(claim.y + claim.h / 2)
            px = frame.getpixel((max(0, bx), by))
            dbg.append(f"claim button pixel: {px[:3]}")
            if color_close(px, CLAIM_CREAM):
                cx, cy = claim.center
                return Detection(State.REWARD, claim_click=(round(cx), round(cy)), debug=dbg)

        # The match recap also shows "YOU PLACED #N" at the top, so its
        # buttons are checked before the placement banner.
        recap = self.ocr_region(frame, RECAP_BUTTONS)
        dbg.append(f"recap OCR: {[l.text for l in recap]}")
        ret = find_line(recap, "RETURN TO LOBBY", threshold=0.8)
        if ret and find_line(recap, "PLAY AGAIN", threshold=0.75):
            cx, cy = ret.center
            return Detection(State.MATCH_RECAP, recap_click=(round(cx), round(cy)), debug=dbg)

        # "YOU PLACED" screen: one SPACE only jumps to the XP screen, which
        # needs a second SPACE. On the XP screen itself one press is enough.
        banner = self.ocr_region(frame, PLACEMENT, scale=2)
        dbg.append(f"placement OCR: {[l.text for l in banner]}")
        placed = next((m for m in (find_line(banner, w, threshold=0.75) for w in PLACEMENT_WORDS) if m), None)
        if placed:
            ref_y = placed.center[1] / self.scale_y(frame)
            presses = 2 if ref_y > PLACEMENT_XP_MAX_Y else 1
            dbg.append(f"placement: {placed.text!r} at ref y={ref_y:.0f} -> {presses} SPACE")
            return Detection(State.PLACEMENT, skip_presses=presses, debug=dbg)

        squad = self.read_squad(frame, squad_done)
        hud =self.own_hud_visible(frame)
        dbg.append(f"squad OCR: {[l.text for l in squad]}")
        dbg.append(f"own HUD visible: {hud}")
        # The squad list collapses when teammates are far away or gone (in a
        # duo it is then empty), so the own health bar also means "in match".
        if hud or any(len(l.norm) >= 3 for l in squad):
            return Detection(State.INGAME, squad_lines=squad, debug=dbg)
        return Detection(State.UNKNOWN, debug=dbg)

    def _play_tab(self, frame: Image.Image, nav: list[OcrLine]) -> tuple[int, int]:
        """Client coords of the PLAY tab: the OCR hit left of the other tabs,
        else the fixed position (the selected tab's dark-on-white text is
        not always read).

        OCR can merge PLAY with the next tab into one line ("PLAY G'TREASURE");
        the centre of that line is on the other tab, so only a line that is
        PLAY alone is used."""
        limit = PLAY_TAB[0] * 2 * frame.width / REF_W
        hit = find_line([l for l in nav if l.x < limit], "PLAY", threshold=0.9)
        if hit and len(hit.norm) <= len("play") + 1:
            cx, cy = hit.center
            return round(cx), round(cy)
        return self.point(frame, PLAY_TAB)

    def _detect_lobby(self, frame: Image.Image, dbg: list[str]) -> Detection:
        panel = self.ocr_region(frame, LOBBY_PANEL)
        btn = self.pixel(frame, READY_PIXEL)
        dbg.append(f"lobby OCR: {[l.text for l in panel]}")
        dbg.append(f"button pixel: {btn[:3]}")

        if find_line(panel, "WATCH", threshold=0.8):
            return Detection(State.LOBBY_PARTY_IN_MATCH, debug=dbg)
        ready = find_line(panel, "READY", threshold=0.8)
        if ready and color_close(btn, READY_YELLOW):
            cx, cy = ready.center
            return Detection(State.LOBBY_NOT_READY, ready_click=(round(cx), round(cy)), debug=dbg)
        if find_line(panel, "CANCEL", threshold=0.8) and color_close(btn, CANCEL_CREAM):
            if find_line(panel, "Waiting for Players"):
                return Detection(State.LOBBY_WAITING, debug=dbg)
            return Detection(State.LOBBY_MATCHMAKING, debug=dbg)
        return Detection(State.LOBBY_OTHER, debug=dbg)

    def read_squad(self, frame: Image.Image,
                   done: Callable[[list[OcrLine]], bool] | None = None) -> list[OcrLine]:
        """OCR the squad list with several preprocessing variants, merged.

        Windows OCR sometimes drops a line in one variant; a name counts as
        read if any variant reads it. `done` stops early once the lines read
        so far hold everything the caller needs (each variant costs one OCR
        read); without it, every variant runs.
        """
        lines: list[OcrLine] = []
        for scale, mode in SQUAD_PASSES:
            lines += self.ocr_region(frame, SQUAD_LIST, scale=scale, gray=mode == "gray",
                                     contrast=mode == "contrast")
            if done is not None and done(lines):
                break
        return lines

    def own_hud_visible(self, frame: Image.Image) -> bool:
        """Own health bar visible: in a match, alive, HUD not covered by the
        map, inventory or a menu."""
        for p in HEALTH_GREEN_POINTS:
            r, g, b = self.pixel(frame, p)[:3]
            if not (g > 150 and r < 90 and b < 100):
                return False
        return min(self.pixel(frame, HEALTH_PLUS_POINT)[:3]) > 200

    def read_full(self, frame: Image.Image) -> list[OcrLine]:
        """OCR the whole frame (two scales, merged). Used to find a teammate
        name outside the squad list: the screen-edge marker shown when the
        teammate is far away, or the name above a visible teammate."""
        full = (0, 0, REF_W, REF_H)
        return (self.ocr_region(frame, full, scale=1, gray=True)
                + self.ocr_region(frame, full, scale=2, gray=True))

    def bus_prompt(self, frame: Image.Image) -> list[OcrLine]:
        """Key prompt near the screen centre ("Space TO JUMP", ...)."""
        return self.ocr_region(frame, BUS_PROMPT, scale=2, gray=True)

    def menu_lines(self, frame: Image.Image) -> list[OcrLine]:
        return self.ocr_region(frame, MENU_PANEL)

    def menu_open(self, frame: Image.Image, lines: list[OcrLine]) -> bool:
        """ESC panel visible: known panel text, or dark panel background."""
        for phrase in ("Social", "Team members", "Return to lobby", "Leave party"):
            if find_line(lines, phrase):
                return True
        return all(
            max(self.pixel(frame, p)[:3]) < MENU_DARK_MAX for p in MENU_DARK_POINTS
        )

    def panel_tabs_visible(self, frame: Image.Image) -> bool:
        """Tab bar of the ESC panel shown: grey gaps between the tab icons.
        Required before clicking a tab, so the click never lands on the
        lobby top bar (V-bucks) under it."""
        hits = 0
        for p in PANEL_TAB_GAPS:
            px = self.pixel(frame, p)[:3]
            if (PANEL_TAB_GAP_MIN <= min(px) and max(px) < PANEL_TAB_GAP_MAX
                    and max(px) - min(px) < PANEL_TAB_GAP_SPREAD):
                hits += 1
        return hits >= PANEL_TAB_GAPS_MIN
