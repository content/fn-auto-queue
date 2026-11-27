"""Decides when the target teammate has left the match.

Two independent checks must both say "target is gone" before a check counts as
missing:

1. OCR: the target name is not read in the squad list (up to 4 OCR variants merged).
2. Pixel template: the target name image, saved the last time OCR read it,
   is not found at its row (or at a row shifted by whole row steps, because
   the list moves when someone above leaves).

Further guards:
- The tracker is armed only after OCR has read the target in this match.
- A check counts only when the own health bar is visible (when the own player
  is dead and spectating, the spectated player is dropped from the squad list,
  which would look exactly like the target leaving).
- It also needs another squad member to be visible (OCR or template), or,
  when no other member is visible (duo, or the list collapsed), a
  full-screen OCR that does not find the target
  name anywhere. (The list collapses into a screen-edge marker with the name
  when the teammate is far away.) A hidden HUD (map open, spectating,
  transitions, match recap) never counts.
- When the full-screen OCR finds the name tag, its image is saved as a
  marker template. Later checks without anchors first search that template
  near its last position (the tag moves with the camera), because OCR reads
  the small tag over a busy background only on some frames.
- Names that look like a misread of the target are never used as anchors.
- Leaving needs `min_missing_checks` counted checks in a row AND at least
  `min_missing_sec` seconds since the first one (`hud_only_sec` when the own
  health bar was the only reference). Any sighting resets both.

Every error biases toward staying in the match, never toward leaving.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Callable

import numpy as np
from numpy.lib.stride_tricks import sliding_window_view
from PIL import Image

from .ocr import OcrLine, normalize, similarity

ROW_PITCH_REF = 37        # distance between teammate rows at 720p
NEAR_RADIUS_REF = 6       # search radius around the saved position
NEAR_MIN_SCORE = 0.60     # template match at the same row
SHIFT_MIN_SCORE = 0.80    # template match at a row shifted by +-1..2 rows
TEMPLATE_PAD = 2
NOT_TARGET_MAX_SIM = 0.5   # an anchor name must be clearly different from the target
ELSEWHERE_MIN_SIM = 0.6    # target name found outside the squad list
ELSEWHERE_EXTRA_CHARS = 4  # longer lines (chat, kill feed) are not a name marker
ELSEWHERE_HOLD_SEC = 1.0   # skip the full-screen OCR this long after a sighting
MARKER_RADIUS_REF = 48     # marker template search radius at 720p (tag moves with camera)
MARKER_MIN_SCORE = 0.70    # marker template match


def _gray(img: Image.Image) -> np.ndarray:
    return np.asarray(img.convert("L"), dtype=np.float32)


def _ncc_locate(area: np.ndarray, tpl: np.ndarray) -> tuple[float, int, int]:
    """Best normalized cross-correlation of tpl inside area, with the (x, y)
    offset of the best window. Score -1 when there is no valid window."""
    th, tw = tpl.shape
    if area.shape[0] < th or area.shape[1] < tw:
        return -1.0, 0, 0
    t = tpl - tpl.mean()
    tn = np.sqrt((t * t).sum())
    if tn == 0:
        return -1.0, 0, 0
    win = sliding_window_view(area, (th, tw))
    wc = win - win.mean(axis=(2, 3), keepdims=True)
    num = (wc * t).sum(axis=(2, 3))
    den = np.sqrt((wc * wc).sum(axis=(2, 3))) * tn
    score = np.where(den > 0, num / np.maximum(den, 1e-6), -1.0)
    iy, ix = np.unravel_index(int(score.argmax()), score.shape)
    return float(score[iy, ix]), int(ix), int(iy)


def _ncc_best(area: np.ndarray, tpl: np.ndarray) -> float:
    """Best normalized cross-correlation of tpl anywhere inside area."""
    return _ncc_locate(area, tpl)[0]


@dataclass
class NameTemplate:
    image: np.ndarray
    x: int
    y: int

    @classmethod
    def from_line(cls, gray: np.ndarray, line: OcrLine) -> "NameTemplate":
        x = max(0, int(line.x) - TEMPLATE_PAD)
        y = max(0, int(line.y) - TEMPLATE_PAD)
        x1 = min(gray.shape[1], int(line.x + line.w) + TEMPLATE_PAD)
        y1 = min(gray.shape[0], int(line.y + line.h) + TEMPLATE_PAD)
        return cls(gray[y:y1, x:x1].copy(), x, y)

    def score_at(self, gray: np.ndarray, dy: int, radius: int) -> float:
        th, tw = self.image.shape
        x0, y0 = self.x - radius, self.y + dy - radius
        x1, y1 = self.x + tw + radius, self.y + dy + th + radius
        if x0 < 0 or y0 < 0 or x1 > gray.shape[1] or y1 > gray.shape[0]:
            return -1.0
        return _ncc_best(gray[y0:y1, x0:x1], self.image)

    def locate(self, gray: np.ndarray, radius: int) -> float:
        """Search around the saved position (clipped to the frame). On a match
        above MARKER_MIN_SCORE the saved position follows the match."""
        th, tw = self.image.shape
        x0, y0 = max(0, self.x - radius), max(0, self.y - radius)
        x1 = min(gray.shape[1], self.x + tw + radius)
        y1 = min(gray.shape[0], self.y + th + radius)
        score, dx, dy = _ncc_locate(gray[y0:y1, x0:x1], self.image)
        if score >= MARKER_MIN_SCORE:
            self.x, self.y = x0 + dx, y0 + dy
        return score

    def match(self, gray: np.ndarray, scale: float) -> tuple[bool, float, float]:
        """(present, same-row score, best shifted-row score).

        Shifted rows are only searched when the same row does not match, so
        the common case (name still in place) costs a single small search.
        """
        r = max(2, round(NEAR_RADIUS_REF * scale))
        near = self.score_at(gray, 0, r)
        if near >= NEAR_MIN_SCORE:
            return True, near, float("nan")
        pitch = round(ROW_PITCH_REF * scale)
        shifted = max(self.score_at(gray, k * pitch, r) for k in (-2, -1, 1, 2))
        return shifted >= SHIFT_MIN_SCORE, near, shifted


@dataclass
class Verdict:
    leave: bool = False
    counted_missing: bool = False
    event: str = ""                        # short label for logs / debug files
    info: list[str] = field(default_factory=list)


class MatchTracker:
    def __init__(self, target: str, threshold: float, min_missing_checks: int,
                 min_missing_sec: float, hud_only_sec: float) -> None:
        self.target = normalize(target)
        self.threshold = threshold
        self.min_missing_checks = min_missing_checks
        self.min_missing_sec = min_missing_sec
        self.hud_only_sec = hud_only_sec
        self.reset()

    def reset(self) -> None:
        self.armed = False
        self.frame_size: tuple[int, int] | None = None
        self.target_tpl: NameTemplate | None = None
        self.marker_tpl: NameTemplate | None = None  # name tag outside the squad list
        self.others: dict[str, NameTemplate] = {}
        self.missing = 0
        self.first_missing: float | None = None
        self.hud_only = False  # the current miss streak used the health bar reference
        self.elsewhere_until = 0.0

    def _clear_missing(self) -> None:
        self.missing, self.first_missing, self.hud_only = 0, None, False

    def _is_target(self, line: OcrLine) -> bool:
        return similarity(self.target, line.norm) >= self.threshold

    def _maybe_target(self, line: OcrLine) -> bool:
        """Too close to the target name to be another player (OCR misread)."""
        return similarity(self.target, line.norm) >= NOT_TARGET_MAX_SIM

    def _is_marker(self, line: OcrLine) -> bool:
        """Short line holding the target name (screen-edge marker, name tag)."""
        return (len(line.norm) <= len(self.target) + ELSEWHERE_EXTRA_CHARS
                and similarity(self.target, line.norm) >= ELSEWHERE_MIN_SIM)

    def _known_other(self, line: OcrLine) -> bool:
        return (not self._maybe_target(line)
                and any(similarity(o, line.norm) >= self.threshold for o in self.others))

    def squad_read_done(self, lines: list[OcrLine]) -> bool:
        """Early stop for the squad list OCR: True once `lines` hold the
        target and every other squad member read earlier in this match, so
        more OCR variants would add nothing. When anything is missing, every
        variant runs, so the "missing" decision always gets the full read."""
        if not any(self._is_target(l) for l in lines):
            return False
        return all(any(similarity(o, l.norm) >= self.threshold for l in lines)
                   for o in self.others)

    def quick_present(self, frame: Image.Image) -> bool:
        """Fast path (pixel template only, no OCR): True when the target name
        is still visible. False means "not sure": run the full update()."""
        if not self.armed or self.target_tpl is None or frame.size != self.frame_size:
            return False
        present, _, _ = self.target_tpl.match(_gray(frame), frame.height / 720)
        if present:
            self._clear_missing()
        return present

    @property
    def status(self) -> str:
        if not self.armed:
            return "not armed"
        if self.missing:
            return f"MISSING {self.missing}/{self.min_missing_checks}"
        return "visible"

    def update(self, frame: Image.Image, lines: list[OcrLine], now: float,
               own_hud: bool = False,
               find_elsewhere: Callable[[], list[OcrLine]] | None = None) -> Verdict:
        """`own_hud`: own health bar visible. `find_elsewhere`: full-screen
        OCR, called only when no other squad member can be used as anchor."""
        if self.frame_size not in (None, frame.size):
            self.reset()  # window resized: saved templates no longer valid
        self.frame_size = frame.size
        gray = _gray(frame)
        scale = frame.height / 720

        target_lines = [l for l in lines if self._is_target(l)]
        if target_lines:
            best = max(target_lines, key=lambda l: similarity(self.target, l.norm))
            v = Verdict(event="" if self.armed else "armed")
            self.armed = True
            self.target_tpl = NameTemplate.from_line(gray, best)
            for l in lines:
                if not self._maybe_target(l) and len(l.norm) >= 3:
                    self.others[l.norm] = NameTemplate.from_line(gray, l)
            self._clear_missing()
            v.info.append(f"OCR target: {best.text!r} @({best.x:.0f},{best.y:.0f})")
            return v

        if not self.armed:
            return Verdict(info=["not armed: target never read in this match"])

        present, near, shifted = self.target_tpl.match(gray, scale)
        info = [f"OCR lines: {[l.text for l in lines]}",
                f"target template: same row {near:.2f}, shifted {shifted:.2f} "
                f"(present if same >= {NEAR_MIN_SCORE} or shifted >= {SHIFT_MIN_SCORE})"]
        if present:
            self._clear_missing()
            return Verdict(event="ocr_miss_pixel_present", info=info)

        info.append(f"own HUD visible: {own_hud}")
        if not own_hud:
            # Own player dead / spectating: the spectated player (often the
            # target) is dropped from the squad list while the other names
            # stay, so visible anchors prove nothing here.
            return Verdict(event="hud_hidden", info=info)

        anchors = [n for n, t in self.others.items() if t.match(gray, scale)[0]]
        anchors += [l.text for l in lines if self._known_other(l)]
        info.append(f"anchors visible: {anchors}")
        if not anchors:
            if find_elsewhere is None:
                return Verdict(event="hud_hidden", info=info)
            # No other teammate to compare with: search the whole screen for
            # the target name (edge marker shown when the teammate is far).
            if now < self.elsewhere_until:
                return Verdict(event="target_elsewhere", info=info + ["recent sighting"])
            if self.marker_tpl is not None:
                score = self.marker_tpl.locate(gray, max(4, round(MARKER_RADIUS_REF * scale)))
                info.append(f"marker template: {score:.2f} (present if >= {MARKER_MIN_SCORE}) "
                            f"@({self.marker_tpl.x},{self.marker_tpl.y})")
                if score >= MARKER_MIN_SCORE:
                    self._clear_missing()
                    return Verdict(event="target_elsewhere", info=info)
            markers = [l for l in find_elsewhere() if self._is_marker(l)]
            info.append(f"full-screen target: {[f'{l.text} @({l.x:.0f},{l.y:.0f})' for l in markers]}")
            if markers:
                best = max(markers, key=lambda l: similarity(self.target, l.norm))
                self.marker_tpl = NameTemplate.from_line(gray, best)
                self._clear_missing()
                self.elsewhere_until = now + ELSEWHERE_HOLD_SEC
                return Verdict(event="target_elsewhere", info=info)
            self.hud_only = True

        self.missing += 1
        if self.first_missing is None:
            self.first_missing = now
        elapsed = now - self.first_missing
        need_sec = (max(self.min_missing_sec, self.hud_only_sec) if self.hud_only
                    else self.min_missing_sec)
        info.append(f"missing {self.missing}/{self.min_missing_checks}, {elapsed:.1f}/{need_sec:g}s"
                    + (" (health bar reference)" if self.hud_only else ""))
        leave = self.missing >= self.min_missing_checks and elapsed >= need_sec
        return Verdict(leave=leave, counted_missing=True,
                       event="leave" if leave else "missing", info=info)
