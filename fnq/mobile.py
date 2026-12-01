"""Cloud phone bot: watches mobile Fortnite streamed into a browser tab.

Optional and off by default (config "mobile_enabled"). It runs next to the PC
bot in its own thread (same process, so the real mouse is shared safely
through INPUT_LOCK), or alone with `auto_queue.py --mobile-only`.

Every frame is the phone stream found by fnq.phone; screens are read by
fnq.mobile_vision. What the bot does:

- Error dialogs: taps the dialog button (RECONNECT / RETRY / CONTINUE / OK).
- Ready: mobile Fortnite readies up by itself, but that sometimes stops. When
  the READY button stays visible for "mobile_ready_delay_sec", the bot taps it.
  "Are you still here?" is answered with READY.
- Sitting out: logged; READY is tapped as soon as the lobby offers it, and a
  Telegram alert rings when it lasts too long.
- Spectating, or still in a match well after the PC bot left its match:
  opens the menu (the three-bar icon) and taps Return to lobby / Leave, then
  confirms.
- Match recap (RETURN TO LOBBY), reward (CLAIM) and "tap to continue" screens.

Frames: a sample with the OCR text every "mobile_record_sec" seconds and one on
every state change, in debug/mobile/<run>/.
"""

from __future__ import annotations

import threading
import time
import traceback
from collections import deque
from pathlib import Path
from typing import Callable

from PIL import Image
from rich.text import Text

from . import ui
from .debug import DebugRecorder
from .mobile_vision import LOBBY_MSTATES, MDetection, MState, detect, find_menu_icons
from .ocr import OcrLine, OcrReader
from .phone import PhoneWindow
from .summary import Summary, phone_category

log = ui.log
TAG = "[bold bright_magenta]Mobile[/] "
LOG_MAX_BYTES = 5_000_000  # mobile.log size before it is rotated
STREAM_TARGET_H = 900  # OCR upscale so the stream is about this tall
OCR_RETRY_BELOW = 2  # fewer OCR lines than this: read again one scale up
# Noisy readings ("Connecting." comes and goes on the loading screen, a lobby
# frame OCR misses): a change to one of these states is logged only after this
# many checks in a row.
QUIET_STATES = {"OTHER", "LOADING"}
STATE_CONFIRM_CHECKS = 2
LEAVE_TIMEOUT_SEC = 45.0  # give up one leave attempt after this long
MATCH_CHECKS_BEFORE_LEAVE = 2  # in-match checks in a row before the PC hint is used
# PC bot states (fnq.vision.State names) that mean "the PC bot is in a match".
PC_MATCH_STATES = {"INGAME", "PLACEMENT", "MATCH_RECAP", "REWARD"}
PC_LOBBY_PREFIX = "LOBBY"


def ocr_scale(frame: Image.Image) -> int:
    return max(1, min(4, round(STREAM_TARGET_H / frame.height)))


def read_frame(ocr: OcrReader, frame: Image.Image) -> list[OcrLine]:
    """OCR the whole stream; boxes are in stream coordinates.

    Windows OCR sometimes returns nothing for a clear frame at one size (a
    lobby with big CANCEL / BATTLE ROYALE text read as []), and the same frame
    one pixel smaller or one scale up reads fine. Grayscale fails less often;
    a nearly empty result is read again one scale up. On the debug frames of a
    1.5 h run this cut missed screens from 25 to 1 of 402."""
    scale = ocr_scale(frame)
    lines = ocr.read(frame, scale=scale, gray=True)
    if len(lines) < OCR_RETRY_BELOW and scale < 4:
        retry = ocr.read(frame, scale=scale + 1, gray=True)
        if len(retry) > len(lines):
            lines = retry
    return lines


def describe(lines: list[OcrLine]) -> list[str]:
    return [f"{l.text!r} at ({l.x:.0f},{l.y:.0f}) {l.w:.0f}x{l.h:.0f}" for l in lines]


class MobileBot:
    def __init__(self, cfg: dict, debug_dir: Path,
                 sleep: Callable[[float], None] = time.sleep,
                 pc_state: Callable[[], object] | None = None,
                 ring: Callable[..., object] | None = None,
                 summary: Summary | None = None) -> None:
        """`pc_state`: returns the PC bot's current fnq.vision.State (or None).
        `ring`: Telegram alert callback ring(text, image).
        `summary`: periodic summary that counts the phone's events."""
        self.cfg = cfg
        self.summary = summary
        self.last_place = ""  # last lobby / match screen kind, to count matches
        self.sleep = sleep
        self.pc_state = pc_state
        self.ring_cb = ring
        self.phone = PhoneWindow(cfg["mobile_window_title"], cfg["mobile_relocate_sec"])
        self.dbg = DebugRecorder(debug_dir / "mobile", cfg["mobile_debug_screenshots"],
                                 max_files=cfg["mobile_debug_max_files"],
                                 keep_runs=cfg["mobile_debug_keep_runs"])
        self.log_path = self.dbg.dir / "mobile.log" if self.dbg.enabled else None
        self.ocr: OcrReader | None = None  # created in the bot's own thread
        self.state: MState | None = None
        self.pending: MState | None = None  # quiet state waiting for confirmation
        self.pending_checks = 0
        self.last_record = 0.0
        self.last_click = 0.0
        self.seen_window: bool | None = None
        self.seen_stream: str | None = None
        self.not_ready_since: float | None = None
        self.sitting_out_since: float | None = None
        self.sitting_out_alerted = False
        self.match_checks = 0
        self.leave_until = 0.0
        self.leave_reason = ""
        self.last_menu_tap: tuple[int, int] | None = None
        self.pc_was_in_match = False
        self.pc_left_at: float | None = None
        self.errors: deque[float] = deque()

    def log(self, msg: str, level: str = "info") -> None:
        log(TAG + msg, level)
        self.write_log(msg, level)

    def write_log(self, msg: str, level: str) -> None:
        """Append the line to debug/mobile/<run>/mobile.log (plain text). Over
        LOG_MAX_BYTES the file moves to mobile.log.old and a new one starts."""
        if not self.log_path:
            return
        try:
            if self.log_path.exists() and self.log_path.stat().st_size > LOG_MAX_BYTES:
                self.log_path.replace(self.log_path.with_suffix(".log.old"))
            plain = Text.from_markup(msg).plain
            with self.log_path.open("a", encoding="utf-8") as f:
                f.write(f"{time.strftime('%Y-%m-%d %H:%M:%S')} {level.upper():<6} {plain}\n")
        except (OSError, ValueError):
            pass

    def ring(self, text: str, frame: Image.Image | None) -> None:
        self.log(text, "alert")
        if self.ring_cb:
            self.ring_cb("Mobile: " + text, frame)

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
        now = time.time()
        self.watch_pc(now)
        if frame is None:
            self.set_state(MState.NO_STREAM, None, [])
            return
        lines = read_frame(self.ocr, frame)
        det = detect(frame, lines)
        info = [f"stream: {self.phone.stream}"] + det.debug + describe(lines)
        self.set_state(det.state, frame, info)
        self.dbg.remember(frame, info)
        if self.cfg["mobile_record_sec"] > 0 and now - self.last_record >= self.cfg["mobile_record_sec"]:
            self.last_record = now
            self.dbg.save(frame, "sample", info)
        if self.cfg["mobile_actions"]:
            self.act(frame, det, now, info)

    # -- state ------------------------------------------------------------
    def set_state(self, state: MState, frame: Image.Image | None, info: list[str]) -> None:
        """Log and save a frame on a state change. Changes to OTHER / LOADING
        wait for STATE_CONFIRM_CHECKS readings in a row (see QUIET_STATES)."""
        if state == self.state:
            self.pending, self.pending_checks = None, 0
            return
        if state.name in QUIET_STATES:
            if state != self.pending:
                self.pending, self.pending_checks = state, 0
            self.pending_checks += 1
            if self.pending_checks < STATE_CONFIRM_CHECKS:
                return
        self.pending, self.pending_checks = None, 0
        self.log(state.value, "state")
        self.dbg.save(frame, f"state_{state.name}", info)
        self.state = state
        self.count_screen(state)

    def count(self, key: str) -> None:
        if self.summary:
            self.summary.count("Phone", key)

    def count_screen(self, state: MState) -> None:
        """Summary time per screen kind; a match starts on the first match
        screen after a lobby (loading screens and dialogs in between)."""
        if not self.summary:
            return
        place = phone_category(state.name)
        self.summary.screen("Phone", place)
        if place == "match" and self.last_place in ("lobby", "sitting out"):
            self.count("match")
        if place != "other":
            self.last_place = place

    def watch_pc(self, now: float) -> None:
        """Remember when the PC bot came back from a match to the lobby."""
        if self.pc_state is None:
            return
        st = self.pc_state()
        name = getattr(st, "name", "")
        if name in PC_MATCH_STATES:
            self.pc_was_in_match = True
            self.pc_left_at = None
        elif name.startswith(PC_LOBBY_PREFIX) and self.pc_was_in_match:
            self.pc_was_in_match = False
            self.pc_left_at = now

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

    # -- actions ----------------------------------------------------------
    def tap(self, frame: Image.Image, xy: tuple[int, int], label: str, info: list[str],
            now: float, cooldown: float | None = None) -> bool:
        if now - self.last_click < (cooldown or self.cfg["mobile_click_cooldown_sec"]):
            return False
        self.last_click = now
        self.log(f"Tapping {label}", "action")
        self.dbg.save(frame, "tap_" + "".join(c if c.isalnum() else "_" for c in label)[:30],
                      info + [f"tap {xy}"])
        if not self.phone.click(*xy):
            self.log("Tap not sent (input paused, browser covered or stream lost).", "warn")
            self.dbg.save(frame, "tap_not_sent", info + [f"tap {xy}"], min_interval=10.0)
            return False
        return True

    def act(self, frame: Image.Image, det: MDetection, now: float, info: list[str]) -> None:
        st = det.state
        self.track_ready(st, now)
        self.track_sitting_out(st, frame, now)
        in_match = st in (MState.OTHER, MState.SPECTATING, MState.MENU)
        self.match_checks = self.match_checks + 1 if in_match else 0
        if st in LOBBY_MSTATES or st == MState.LOADING:
            self.pc_left_at = None
        # Only a lobby ends a leave: LOADING also shows when the battle bus
        # starts, while the phone is still in the match.
        if st in LOBBY_MSTATES and self.leave_until:
            self.log("Back in the lobby.", "ok")
            self.leave_until = 0.0
            self.count("leave")

        if st == MState.ERROR_DIALOG:
            self.dbg.dump_ring("error_dialog")
            if self.tap(frame, det.click, det.label, info, now):
                self.count_error(frame, now)
                self.count("error_dialog")
        elif st in (MState.STILL_HERE, MState.REWARD, MState.TAP_CONTINUE, MState.RECAP,
                    MState.CONFIRM_LEAVE, MState.SURVEY) or (st == MState.LOBBY and det.click):
            self.tap(frame, det.click, det.label, info, now)
        elif st == MState.LOBBY_NOT_READY:
            delay = self.cfg["mobile_ready_delay_sec"]
            if (self.not_ready_since is not None and now - self.not_ready_since >= delay
                    and self.tap(frame, det.click, f"READY (not ready for {delay:g} s)", info, now,
                                 cooldown=max(5.0, self.cfg["mobile_click_cooldown_sec"]))):
                self.count("ready")
        elif in_match:
            self.check_leave(frame, det, now, info)

    def track_ready(self, st: MState, now: float) -> None:
        """Start of the current not-ready stretch. Other lobby readings (OCR
        flicker) keep it; queueing or leaving the lobby ends it."""
        if st == MState.LOBBY_NOT_READY:
            if self.not_ready_since is None:
                self.not_ready_since = now
        elif st not in (MState.LOBBY, MState.LOBBY_SITTING_OUT):
            self.not_ready_since = None

    def track_sitting_out(self, st: MState, frame: Image.Image, now: float) -> None:
        if st == MState.LOBBY_SITTING_OUT:
            if self.sitting_out_since is None:
                self.sitting_out_since = now
                self.log("Sitting out (party in a match without the phone) - "
                         "READY is tapped once the lobby offers it.", "warn")
            limit = self.cfg["mobile_alert_sitting_out_sec"]
            if limit > 0 and not self.sitting_out_alerted and now - self.sitting_out_since >= limit:
                self.sitting_out_alerted = True
                self.ring(f"sitting out for {limit / 60:.0f} minutes.", frame)
        elif st not in (MState.LOBBY, MState.NO_STREAM):
            if self.sitting_out_since is not None:
                self.log("No longer sitting out.", "ok")
            self.sitting_out_since = None
            self.sitting_out_alerted = False

    def count_error(self, frame: Image.Image, now: float) -> None:
        window = self.cfg["alert_error_window_sec"]
        self.errors.append(now)
        while self.errors and now - self.errors[0] > window:
            self.errors.popleft()
        if len(self.errors) >= self.cfg["alert_error_dialogs"]:
            self.errors.clear()
            self.ring(f"{self.cfg['alert_error_dialogs']} error dialogs in "
                      f"{window / 60:.0f} minutes.", frame)

    def check_leave(self, frame: Image.Image, det: MDetection, now: float, info: list[str]) -> None:
        """Start a leave when spectating or when the PC bot left its match long
        ago, then walk the menu: menu icon -> Return to lobby -> confirm."""
        if not self.leave_until:
            reason = ""
            if det.state == MState.SPECTATING and self.cfg["mobile_leave_spectating"]:
                reason = "spectating"
            delay = self.cfg["mobile_leave_after_pc_sec"]
            if (not reason and delay > 0 and self.pc_left_at is not None
                    and now - self.pc_left_at >= delay
                    and self.match_checks >= MATCH_CHECKS_BEFORE_LEAVE):
                reason = f"still in a match {delay:g} s after the PC bot left"
                self.pc_left_at = None
            if not reason:
                return
            self.leave_until = now + LEAVE_TIMEOUT_SEC
            self.leave_reason = reason
            self.last_menu_tap = None
            self.log(f"Leaving the match ({reason}).", "warn")
            self.dbg.save(frame, "leave_start", info + [reason])
            self.dbg.dump_ring("leave_start")
        if now > self.leave_until:
            self.leave_until = 0.0
            self.dbg.save(frame, "leave_failed", info)
            self.dbg.dump_ring("leave_failed")
            self.count("leave_failed")
            self.ring(f"could not leave the match ({self.leave_reason}).", frame)
            return
        if det.leave_click:
            self.tap(frame, det.leave_click, "Return to lobby", info, now)
            return
        icons = find_menu_icons(frame)
        info = info + [f"menu icons: {icons}"]
        if not icons:
            self.dbg.save(frame, "leave_no_menu_icon", info, min_interval=5.0)
            return
        # With the menu open, its own tab icon is the next step: prefer an icon
        # other than the one tapped last.
        pick = icons[0]
        if det.state == MState.MENU and self.last_menu_tap:
            others = [p for p in icons
                      if abs(p[0] - self.last_menu_tap[0]) > 6 or abs(p[1] - self.last_menu_tap[1]) > 6]
            pick = others[0] if others else icons[0]
        if self.tap(frame, pick, "menu icon", info, now):
            self.last_menu_tap = pick


def start_thread(cfg: dict, debug_dir: Path, pc_state: Callable[[], object] | None = None,
                 ring: Callable[..., object] | None = None,
                 summary: Summary | None = None) -> MobileBot:
    """Run the mobile bot in a daemon thread next to the PC bot."""
    bot = MobileBot(cfg, debug_dir, pc_state=pc_state, ring=ring, summary=summary)
    threading.Thread(target=bot.run, name="mobile", daemon=True).start()
    return bot


def test_images(paths: list[Path]) -> None:
    """Print the mobile detection for saved stream frames."""
    import sys
    sys.stdout.reconfigure(errors="replace")
    ocr = OcrReader()
    for path in paths:
        frame = Image.open(path).convert("RGB")
        det = detect(frame, read_frame(ocr, frame))
        print(f"{path}: {det.state.value}")
        for d in det.debug:
            print("   ", d)
        if det.click:
            print(f"    tap {det.label}: {det.click}")
        if det.leave_click:
            print(f"    Return to lobby: {det.leave_click}")
        print(f"    menu icons: {find_menu_icons(frame)}")
