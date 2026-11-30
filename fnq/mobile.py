"""Cloud phone bot: watches mobile Fortnite streamed into a browser tab.

Optional and off by default (config "mobile_enabled"). It runs next to the PC
bot in its own thread (same process, so the real mouse is shared safely
through INPUT_LOCK), or alone with `auto_queue.py --mobile-only`.

Every frame is the phone stream found by fnq.phone. This first version only
records: it saves a stream frame with the OCR text of the whole frame every
"mobile_record_sec" seconds into debug/mobile/<run>/, so the mobile screens
can be studied before any action is added.
"""

from __future__ import annotations

import threading
import time
import traceback
from pathlib import Path
from typing import Callable

from PIL import Image

from . import ui
from .debug import DebugRecorder
from .ocr import OcrLine, OcrReader
from .phone import PhoneWindow

log = ui.log
TAG = "[bold bright_magenta]Mobile[/] "
STREAM_TARGET_H = 900  # OCR upscale so the stream is about this tall


def ocr_scale(frame: Image.Image) -> int:
    return max(1, min(4, round(STREAM_TARGET_H / frame.height)))


def read_frame(ocr: OcrReader, frame: Image.Image) -> list[OcrLine]:
    """OCR the whole stream; boxes are in stream coordinates."""
    return ocr.read(frame, scale=ocr_scale(frame))


def describe(lines: list[OcrLine]) -> list[str]:
    return [f"{l.text!r} at ({l.x:.0f},{l.y:.0f}) {l.w:.0f}x{l.h:.0f}" for l in lines]


class MobileBot:
    def __init__(self, cfg: dict, debug_dir: Path,
                 sleep: Callable[[float], None] = time.sleep) -> None:
        self.cfg = cfg
        self.sleep = sleep
        self.phone = PhoneWindow(cfg["mobile_window_title"], cfg["mobile_relocate_sec"])
        self.dbg = DebugRecorder(debug_dir / "mobile", True)
        self.ocr: OcrReader | None = None  # created in the bot's own thread
        self.last_record = 0.0
        self.seen_window: bool | None = None
        self.seen_stream: str | None = None

    def log(self, msg: str, level: str = "info") -> None:
        log(TAG + msg, level)

    # -- loop -------------------------------------------------------------
    def run(self, stop: threading.Event | None = None) -> None:
        self.ocr = OcrReader()
        self.log(f"Watching the browser tab with [bold]{self.cfg['mobile_window_title']}[/] "
                 f"in its title. Frames: {self.dbg.dir}", "info")
        while not (stop and stop.is_set()):
            try:
                self.step()
            except KeyboardInterrupt:
                raise
            except Exception:
                self.log(f"check failed:\n{traceback.format_exc()}", "warn")
            self.sleep(self.cfg["mobile_check_interval_sec"])

    def step(self) -> None:
        frame, full = self.phone.capture()
        self.report_lookup(full is not None, frame)
        if frame is None:
            return
        now = time.time()
        if self.cfg["mobile_record_sec"] > 0 and now - self.last_record >= self.cfg["mobile_record_sec"]:
            self.last_record = now
            lines = read_frame(self.ocr, frame)
            self.dbg.save(frame, "sample", [f"stream: {self.phone.stream}"] + describe(lines))

    def report_lookup(self, window: bool, frame: Image.Image | None) -> None:
        """Log when the browser window or the stream is found or lost."""
        if window != self.seen_window:
            self.seen_window = window
            if window:
                self.log("Browser window found.", "ok")
            else:
                self.log(f"No browser window with [bold]{self.cfg['mobile_window_title']}[/] "
                         "in its title (open the cloud phone tab).", "warn")
        stream = str(self.phone.stream) if frame is not None else None
        if window and stream != self.seen_stream:
            self.seen_stream = stream
            if stream:
                self.log(f"Phone stream found: {stream}.", "ok")
            else:
                self.log("Phone stream not found in the browser window.", "warn")


def start_thread(cfg: dict, debug_dir: Path) -> MobileBot:
    """Run the mobile bot in a daemon thread next to the PC bot."""
    bot = MobileBot(cfg, debug_dir)
    threading.Thread(target=bot.run, name="mobile", daemon=True).start()
    return bot
