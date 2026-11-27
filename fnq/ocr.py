"""Thin wrapper around the Windows built-in OCR engine (Windows.Media.Ocr).

No external OCR install is needed: Windows 10/11 ships the engine. The engine
needs an OCR language pack; English is preferred because all game UI text is
English. If English is missing, the first available language is used.
"""

from __future__ import annotations

import asyncio
import difflib
import re
import unicodedata
from dataclasses import dataclass

from PIL import Image, ImageOps
from winrt.windows.globalization import Language
from winrt.windows.graphics.imaging import BitmapPixelFormat, SoftwareBitmap
from winrt.windows.media.ocr import OcrEngine
from winrt.windows.storage.streams import DataWriter


@dataclass
class OcrLine:
    text: str
    # Bounding box in the coordinates of the image passed to OcrReader.read()
    x: float
    y: float
    w: float
    h: float

    @property
    def norm(self) -> str:
        return normalize(self.text)

    @property
    def center(self) -> tuple[float, float]:
        return self.x + self.w / 2, self.y + self.h / 2


# Letters that NFKD does not split into base letter + accent, and Cyrillic
# lookalikes used in player names, mapped to the Latin letter OCR reads.
_LOOKALIKES = str.maketrans({
    "ø": "o", "ł": "l", "đ": "d", "ħ": "h", "ı": "i", "ß": "ss", "æ": "ae", "œ": "oe",
    "|": "l",
    "а": "a", "в": "b", "е": "e", "ё": "e", "к": "k", "м": "m", "н": "h", "о": "o",
    "р": "p", "с": "c", "т": "t", "у": "y", "х": "x", "і": "i", "ї": "i", "ј": "j",
    "ѕ": "s", "ԁ": "d", "ɡ": "g", "ո": "n", "ս": "u",
})
# Characters Windows OCR swaps in the Fortnite font ("READY" -> "READV",
# "Tiggentyű" -> "Tiggentvü"). Both sides of every comparison are folded the
# same way, so only these swaps are forgiven.
_OCR_FOLD = str.maketrans("y015lu", "voisiv")


def normalize(text: str) -> str:
    """Lowercase, map lookalike letters, strip accents, keep only letters and
    digits, then fold characters OCR often swaps.

    "Tiggentyű" -> "tiggentvv". OCR often drops or mangles accented letters,
    so names and UI words are always compared in this form.
    """
    text = text.lower().translate(_LOOKALIKES)
    text = unicodedata.normalize("NFKD", text)
    text = "".join(c for c in text if not unicodedata.combining(c))
    return re.sub(r"[^a-z0-9]", "", text).translate(_OCR_FOLD)


def similarity(needle: str, haystack: str) -> float:
    """Best fuzzy match of `needle` inside `haystack` (both normalized), 0..1.

    Slides a window of len(needle) over haystack so that OCR noise before or
    after the name (icons read as "&", "EJ", ...) does not lower the score.
    """
    if not needle or not haystack:
        return 0.0
    n = len(needle)
    if len(haystack) <= n:
        return difflib.SequenceMatcher(None, needle, haystack).ratio()
    best = 0.0
    for i in range(len(haystack) - n + 1):
        r = difflib.SequenceMatcher(None, needle, haystack[i : i + n]).ratio()
        if r > best:
            best = r
    return best


class OcrReader:
    def __init__(self) -> None:
        self.engine, self.language = self._create_engine()
        # One event loop for every read: asyncio.run() creates and closes a
        # new loop on each call (about 0.5 ms, several reads per check).
        self._loop = asyncio.new_event_loop()

    @staticmethod
    def _create_engine():
        langs = [l.language_tag for l in OcrEngine.available_recognizer_languages]
        if not langs:
            raise RuntimeError(
                "No Windows OCR language is installed. Run in an admin PowerShell:\n"
                '  Add-WindowsCapability -Online -Name "Language.OCR~~~en-US~0.0.1.0"'
            )
        tag = next((t for t in langs if t.lower().startswith("en")), langs[0])
        engine = OcrEngine.try_create_from_language(Language(tag))
        if engine is None:
            raise RuntimeError(f"Could not create OCR engine for language {tag!r}")
        return engine, tag

    def read(self, img: Image.Image, scale: int = 1, gray: bool = False,
             contrast: bool = False) -> list[OcrLine]:
        """OCR an image. Returned boxes are in the coordinates of `img`
        (scaling is undone), so callers never deal with the upscale factor.

        `contrast`: grayscale, stretch the contrast and invert, so white HUD
        text over a busy background becomes dark text on a light background.
        """
        work = img
        if scale != 1:
            work = work.resize((img.width * scale, img.height * scale), Image.LANCZOS)
        if contrast:
            work = ImageOps.invert(ImageOps.autocontrast(ImageOps.grayscale(work), cutoff=2))
        elif gray:
            work = ImageOps.grayscale(work)
        work = work.convert("RGBA")

        writer = DataWriter()
        writer.write_bytes(work.tobytes())
        bitmap = SoftwareBitmap.create_copy_from_buffer(
            writer.detach_buffer(), BitmapPixelFormat.RGBA8, work.width, work.height
        )
        result = self._loop.run_until_complete(self._recognize(bitmap))

        lines: list[OcrLine] = []
        for line in result.lines:
            words = list(line.words)
            if not words:
                continue
            x0 = min(w.bounding_rect.x for w in words)
            y0 = min(w.bounding_rect.y for w in words)
            x1 = max(w.bounding_rect.x + w.bounding_rect.width for w in words)
            y1 = max(w.bounding_rect.y + w.bounding_rect.height for w in words)
            lines.append(
                OcrLine(line.text, x0 / scale, y0 / scale, (x1 - x0) / scale, (y1 - y0) / scale)
            )
        return lines

    async def _recognize(self, bitmap):
        return await self.engine.recognize_async(bitmap)


def find_line(lines: list[OcrLine], phrase: str, threshold: float = 0.75) -> OcrLine | None:
    """Return the line that best contains `phrase` (fuzzy), or None."""
    target = normalize(phrase)
    best, best_score = None, 0.0
    for line in lines:
        s = similarity(target, line.norm)
        if s > best_score:
            best, best_score = line, s
    return best if best_score >= threshold else None
