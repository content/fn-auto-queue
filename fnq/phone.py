"""Cloud phone stream in a browser window: lookup, capture and input.

The phone (for example a VMOS Cloud device running mobile Fortnite) is shown
as a video inside a browser tab. Nothing is at a fixed position: the browser
window is found by its title, and the stream rectangle inside it is found on
every relocation from its straight edges (a large landscape rectangle with
long, sharp vertical and horizontal borders). Every position used by the
mobile bot is relative to that rectangle.

Clicks use the real mouse, so every input runs under INPUT_LOCK, shared with
the PC game window. After a click the window that had the focus before (the
PC game) gets it back.
"""

from __future__ import annotations

import time
from dataclasses import dataclass

import mss
import numpy as np
import pydirectinput
import win32con
import win32gui
from PIL import Image

from .procs import window_process_name
from .window import INPUT_LOCK, input_paused

BROWSER_EXES = ("chrome.exe", "msedge.exe", "brave.exe", "opera.exe", "vivaldi.exe", "firefox.exe")
EDGE_STEP = 14          # min channel difference across 2 px that counts as an edge
EDGE_GAP = 6            # an edge may break for this many px (dark game pixels)
H_EDGE_FRACTION = 0.4   # share of the width a top / bottom border must cover
V_EDGE_COVER = 0.6      # share of the height each side border must cover
V_EDGE_END_SLACK = 0.15  # side borders start / end at most this share of the height from the corners
MIN_ASPECT, MAX_ASPECT = 1.3, 2.8  # landscape stream (phones are about 2.0 - 2.3)
MIN_WIDTH_SHARE = 0.25  # stream at least this share of the browser width
SAME_TOL = 3            # rectangles this close (px per side) are the same stream
INSIDE_CONFIRM = 4      # relocation checks a smaller rectangle inside the stream must pass


@dataclass(frozen=True)
class Rect:
    left: int
    top: int
    width: int
    height: int

    @property
    def box(self) -> tuple[int, int, int, int]:
        return self.left, self.top, self.left + self.width, self.top + self.height

    def __str__(self) -> str:
        return f"{self.width}x{self.height} at ({self.left}, {self.top})"

    def same(self, other: Rect | None, tol: int = SAME_TOL) -> bool:
        """Same rectangle, up to `tol` px of jitter on each side."""
        return other is not None and all(
            abs(a - b) <= tol for a, b in zip(self.box, other.box))

    def inside(self, other: Rect, tol: int = SAME_TOL) -> bool:
        """This rectangle lies within `other` (with `tol` px slack)."""
        l, t, r, b = self.box
        ol, ot, orr, ob = other.box
        return l >= ol - tol and t >= ot - tol and r <= orr + tol and b <= ob + tol


def _runs(mask: np.ndarray, min_len: int, gap: int = EDGE_GAP) -> list[tuple[int, int]]:
    """(start, end) of True runs at least min_len long; gaps up to `gap` are bridged."""
    idx = np.flatnonzero(mask)
    if idx.size == 0:
        return []
    breaks = np.flatnonzero(np.diff(idx) > gap)
    starts = np.concatenate(([idx[0]], idx[breaks + 1]))
    ends = np.concatenate((idx[breaks], [idx[-1]]))
    return [(int(s), int(e)) for s, e in zip(starts, ends) if e - s >= min_len]


def locate_stream(img: Image.Image) -> Rect | None:
    """Find the phone stream inside a browser screenshot, or None.

    1. Vertical borders: columns with a long run of sharp horizontal steps.
    2. For each pair of borders, the top and bottom: rows inside the pair
       where most of the width has a sharp vertical step.
    3. Keep landscape rectangles and return the largest.
    A dark frame (loading screen) has weak borders and gives None; the caller
    then keeps the last rectangle.
    """
    a = np.asarray(img.convert("RGB"), dtype=np.int16)
    h, w, _ = a.shape
    if w < 200 or h < 100:
        return None
    dx = np.abs(a[:, 2:] - a[:, :-2]).max(axis=2) > EDGE_STEP   # edge at x + 1
    dy = np.abs(a[2:] - a[:-2]).max(axis=2) > EDGE_STEP         # edge at y + 1
    min_side = max(60, h // 8)
    vert: list[tuple[int, int, int]] = []
    cols = np.flatnonzero(dx.sum(axis=0) >= min_side)
    for x in cols:
        for y0, y1 in _runs(dx[:, x], min_side):
            vert.append((int(x) + 1, y0 + 1, y1 + 1))
    best: Rect | None = None
    min_w = max(200, int(w * MIN_WIDTH_SHARE))
    for i, (xl, ly0, ly1) in enumerate(vert):
        for xr, ry0, ry1 in vert[i + 1:]:
            width = xr - xl
            if width < min_w:
                continue
            if min(ly1, ry1) - max(ly0, ry0) < min_side:
                continue
            # Rows near either border with a wide horizontal edge. A dark game
            # corner shortens one border, so the union of both spans is searched.
            u0, u1 = min(ly0, ry0), max(ly1, ry1)
            lo, hi = max(0, u0 - 2 * EDGE_GAP - 2), min(dy.shape[0], u1 + 2 * EDGE_GAP)
            frac = dy[lo:hi, xl + 3:xr - 3].mean(axis=1)
            rows = np.flatnonzero(frac >= H_EDGE_FRACTION) + lo + 1
            if rows.size < 2:
                continue
            top, bottom = int(rows[0]), int(rows[-1])
            height = bottom - top
            if height < min_side or not MIN_ASPECT <= width / height <= MAX_ASPECT:
                continue
            # Both side borders must run along most of the height.
            cover = min(min(ly1, bottom) - max(ly0, top), min(ry1, bottom) - max(ry0, top))
            if cover < V_EDGE_COVER * height:
                continue
            # ... and start and end near the corners: a long browser border
            # (tab strip, side panel) must not stretch the stream upwards.
            slack = V_EDGE_END_SLACK * height
            if max(ly0, ry0) - top > slack or bottom - min(ly1, ry1) > slack:
                continue
            if best is None or width * height > best.width * best.height:
                best = Rect(xl + 1, top + 1, width - 2, height - 2)
    return best


def has_borders(img: Image.Image, rect: Rect) -> bool:
    """Both side borders of `rect` are still sharp edges along most of its
    height. A blurry frame after a stream hiccup can show a smaller rectangle
    inside the stream (433x226 in its top-left corner); the stream itself
    still has its borders then and must stay."""
    a = np.asarray(img.convert("RGB"), dtype=np.int16)
    h, w, _ = a.shape
    x0, x1 = rect.left - 1, rect.left + rect.width  # border columns (edge at x + 1)
    y0, y1 = max(0, rect.top), min(h, rect.top + rect.height)
    if x0 < 1 or x1 + 1 >= w or y1 - y0 < 10:
        return False
    for x in (x0, x1):
        cols = a[y0:y1, x - 1:x + 3]
        step = np.abs(cols[:, 2:] - cols[:, :-2]).max(axis=2).max(axis=1) > EDGE_STEP
        if step.mean() < V_EDGE_COVER:
            return False
    return True


class PhoneWindow:
    """Browser window that shows the cloud phone stream."""

    def __init__(self, title_part: str, relocate_sec: float = 30.0) -> None:
        self.title_part = title_part.lower()
        self.relocate_sec = relocate_sec
        self.hwnd: int | None = None
        self.stream: Rect | None = None      # in client coordinates of the browser
        self.client_size: tuple[int, int] | None = None
        self.last_locate = 0.0
        self.candidate: Rect | None = None  # different rectangle seen once
        self.candidate_hits = 0
        self._sct = (getattr(mss, "MSS", None) or mss.mss)()

    # -- window -------------------------------------------------------------
    def find(self) -> bool:
        if (self.hwnd and win32gui.IsWindow(self.hwnd)
                and self.title_part in win32gui.GetWindowText(self.hwnd).lower()):
            return True
        found: list[int] = []

        def cb(hwnd, _):
            if not win32gui.IsWindowVisible(hwnd):
                return True
            if (self.title_part in win32gui.GetWindowText(hwnd).lower()
                    and window_process_name(hwnd).lower() in BROWSER_EXES):
                found.append(hwnd)
            return True

        win32gui.EnumWindows(cb, None)
        hwnd = found[0] if found else None
        if hwnd != self.hwnd:
            self.stream = None
        self.hwnd = hwnd
        return hwnd is not None

    def client_rect(self) -> tuple[int, int, int, int] | None:
        if not self.find() or win32gui.IsIconic(self.hwnd):
            return None
        _, _, w, h = win32gui.GetClientRect(self.hwnd)
        if w <= 0 or h <= 0:
            return None
        left, top = win32gui.ClientToScreen(self.hwnd, (0, 0))
        return left, top, w, h

    def capture_client(self) -> Image.Image | None:
        rect = self.client_rect()
        if rect is None:
            return None
        left, top, w, h = rect
        shot = self._sct.grab({"left": left, "top": top, "width": w, "height": h})
        return Image.frombytes("RGB", shot.size, shot.bgra, "raw", "BGRX")

    # -- stream -------------------------------------------------------------
    def capture(self) -> tuple[Image.Image | None, Image.Image | None]:
        """(stream frame, full browser frame). The stream is located again when
        the browser size changes or every relocate_sec; when that fails, the
        last rectangle is kept."""
        full = self.capture_client()
        if full is None:
            return None, None
        now = time.time()
        if (self.stream is None or full.size != self.client_size
                or now - self.last_locate > self.relocate_sec):
            if full.size != self.client_size:
                self.stream = None
            self.last_locate = now
            self.client_size = full.size
            self._update_stream(full, locate_stream(full))
        if self.stream is None:
            return None, full
        return full.crop(self.stream.box), full

    def _update_stream(self, full: Image.Image, found: Rect | None) -> None:
        """Decide whether a located rectangle replaces the known stream.

        - Nothing found (dark frame): keep the known stream.
        - Same rectangle (1-2 px jitter included): keep it.
        - A smaller rectangle inside the stream is usually game content with
          straight edges (match start: 476x202 in the middle of a 954x441
          stream). It replaces the stream only after INSIDE_CONFIRM checks in
          a row, one relocation apart, while the stream borders stay gone.
        - Another rectangle (larger, or elsewhere) replaces it when the next
          frame finds it again; one odd frame must not move it. A rectangle
          elsewhere is ignored while the stream borders are still sharp.
        """
        if found is None:
            return
        if self.stream is None or found.same(self.stream):
            if self.stream is None:
                self.stream = found
            self.candidate, self.candidate_hits = None, 0
            return
        inner = found.inside(self.stream)
        outer = self.stream.inside(found)
        if (inner or not outer) and has_borders(full, self.stream):
            self.candidate, self.candidate_hits = None, 0  # the known stream is still there
            return
        if found.same(self.candidate):
            self.candidate_hits += 1
        else:
            self.candidate, self.candidate_hits = found, 1
        needed = INSIDE_CONFIRM if inner else 2
        if self.candidate_hits >= needed:
            self.stream = found
            self.candidate, self.candidate_hits = None, 0
        elif not inner:
            self.last_locate = 0.0  # check again on the next frame

    def screen_point(self, x: float, y: float) -> tuple[int, int] | None:
        """Screen coordinates of stream point (x, y)."""
        rect = self.client_rect()
        if rect is None or self.stream is None:
            return None
        return (rect[0] + self.stream.left + int(x), rect[1] + self.stream.top + int(y))

    # -- input --------------------------------------------------------------
    def click(self, x: float, y: float) -> bool:
        """Click stream point (x, y) with the real mouse, then give the focus
        back to the window that had it."""
        with INPUT_LOCK:
            point = None if input_paused() else self.screen_point(x, y)
            if point is None:
                return False
            # The point must be on the browser window itself, not covered.
            if win32gui.GetAncestor(win32gui.WindowFromPoint(point), win32con.GA_ROOT) != self.hwnd:
                return False
            previous = win32gui.GetForegroundWindow()
            pydirectinput.moveTo(*point)
            time.sleep(0.08)
            pydirectinput.mouseDown()
            time.sleep(0.08)
            pydirectinput.mouseUp()
            time.sleep(0.1)
            # This process sent the last input, so Windows allows the switch back.
            # (No ALT trick here: a lone ALT focuses the browser menu.)
            if previous and previous != self.hwnd and win32gui.IsWindow(previous):
                try:
                    win32gui.SetForegroundWindow(previous)
                except Exception:
                    pass
            return True
