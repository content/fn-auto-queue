"""fn-auto-queue: readies up in the lobby and leaves the match when the
chosen teammate leaves.

Run:   python auto_queue.py
Stop:  F8 (or Ctrl+C in the console)
Pause: F9 toggles all mouse / keyboard input of the bot
Test detection on screenshots of the game client area (or debug frames):
       python auto_queue.py --test images/Ingame.png --region 640,336,1280,720
       python auto_queue.py --test debug/20261126_201300 --target Ivakaa
"""

from __future__ import annotations

import argparse
import json
import sys
import time
from pathlib import Path

import win32api
from PIL import Image

from fnq import ui
from fnq import mobile
from fnq.debug import DebugRecorder
from fnq.notify import TelegramCaller, make_caller
from fnq.party import PartyActions, PartyInfo, SocialReader, name_matches
from fnq.relay import Relay, make_relay
from fnq.restart import GameRestarter
from fnq.summary import Summary, pc_category
from fnq.watchdog import Watchdog
from fnq.ocr import OcrReader, find_line, normalize
from fnq.tracker import MatchTracker, Verdict
from fnq.updater import RESTART_EXIT_CODE, UpdateChecker
from fnq.vision import HAMBURGER, LOBBY_STATES, Detection, State, Vision
from fnq.window import GameWindow, input_paused, set_input_paused

ROOT = Path(__file__).parent
CONFIG_PATH = ROOT / "config.json"
DEBUG_DIR = ROOT / "debug"
TELEGRAM_SESSION = ROOT / "telegram.session"  # login of the caller account: keep private
DEFAULT_CONFIG = {
    "target_player": "",
    # Time between checks outside the fast in-match loop.
    "check_interval_sec": 0.5,
    # Time between checks in a match while the target is being watched.
    "fast_check_interval_sec": 0.05,
    # Re-read the squad list with OCR this often while the target is visible,
    # to refresh the name templates.
    "ocr_refresh_sec": 3.0,
    # The target must be missing this many checks in a row ...
    "missing_checks_to_leave": 5,
    # ... and for at least this many seconds before the bot leaves.
    "missing_seconds_to_leave": 1.5,
    # Seconds needed instead when no other teammate is visible as reference
    # (duo, or collapsed squad list) and only the own health bar is used.
    "missing_seconds_hud_only": 4.0,
    # Target eliminated (red name, reboot timer) but still in the match:
    # true = leave anyway, false = stay until the target's row disappears.
    "leave_when_target_dead": True,
    # The target is watched only once the battle bus is seen (on the pregame
    # island players load in and out of the squad list). If the bus is never
    # seen, watching starts anyway this many seconds after the match loaded.
    "bus_gate_timeout_sec": 300.0,
    # Leave when the target is still not read in the squad list this many
    # seconds after the battle bus: the target can no longer join the match.
    "target_absent_after_bus_sec": 5.0,
    "name_match_threshold": 0.75,
    "ready_click_cooldown_sec": 4.0,
    # Minimum time between SPACE rounds on the placement / XP screen.
    "skip_press_cooldown_sec": 1.5,
    # Move the game window to the top-left corner of the screen when found.
    "move_window_to_origin": True,
    # Save screenshots of important events into debug/<run>/.
    "debug_screenshots": True,
    # Keep only the newest this many run folders in debug/ (0 = keep all).
    "debug_keep_runs": 5,
    # Telegram alerts: a second account (the caller) messages and rings the
    # callee. api_id / api_hash come from https://my.telegram.org.
    "telegram_enabled": False,
    "telegram_api_id": 0,
    "telegram_api_hash": "",
    "telegram_phone": "",  # caller account, e.g. "+36301234567"; asked at login when empty
    "telegram_callee": "",  # @username of the account to ring
    "telegram_ring_seconds": 45,  # hang up an unanswered call after this long
    # Kill and relaunch Fortnite when it crashes: window gone this long, crash
    # reporter dialog open, or not responding this long.
    "auto_restart": True,
    "restart_after_missing_sec": 20.0,
    "restart_after_hung_sec": 30.0,
    "restart_max_per_30min": 3,  # then give up and ring
    "restart_window_timeout_sec": 180.0,  # launch -> game window
    "restart_lobby_timeout_sec": 180.0,  # game window -> lobby
    # Watchdog: ring (with a screenshot) when the bot or the target stops queueing.
    "alert_left_behind_count": 2,  # party went into a match without the bot, in a row
    "alert_target_absent_count": 2,  # target not in the bot's match, in a row
    "alert_waiting_sec": 180.0,  # lobby "Waiting for Players": target not ready
    "alert_no_match_sec": 480.0,  # lobby time without a match
    "alert_matchmaking_sec": 300.0,
    "alert_match_sec": 2100.0,  # one match lasting this long: target does not leave
    "alert_stuck_sec": 300.0,  # unknown screen / loading
    "alert_error_dialogs": 3,  # this many error dialogs ...
    "alert_error_window_sec": 600.0,  # ... within this window
    # Party invite relay: bots that follow the same target message each other
    # through a public ntfy server (no account needed). The room is the target name.
    "relay_enabled": True,
    "relay_server": "https://ntfy.sh",
    "relay_max_age_sec": 120.0,  # drop messages older than this (ntfy server clock)
    # Shared secret, the same on every bot of the room (empty = off). Hides the
    # room from anyone who only knows the target name and signs every message.
    "relay_secret": "",
    # Party invites (relay on): before READY the bot opens the Social panel. If
    # it is alone, it invites the last known party members from the friend
    # list and tells the room. Bots that get the message accept the invite.
    "relay_party_members": [],  # last seen party members (without the bot), kept up to date
    "relay_own_name": "",  # own name as read from the party list
    "relay_party_check_sec": 60.0,  # min time between party checks before READY
    "relay_invite_wait_sec": 60.0,  # no READY this long after sending invites
    "relay_accept_timeout_sec": 20.0,  # look this long for the received invite
    "relay_invite_pending_sec": 300.0,  # an invite received in a match waits this long for the lobby
    "relay_invite_retries": 1,  # invite a member again this often after a failed reply
    # Lobby without READY / party panel (another tab, e.g. V-bucks): click the
    # PLAY tab at most this often.
    "play_tab_cooldown_sec": 10.0,
    # After leaving a match the game returns to the party view by itself; a
    # PLAY tab click while the lobby still loads only costs time. No PLAY tab
    # click for this long after a leave (READY is clicked directly).
    "play_tab_after_leave_sec": 15.0,
    # Cloud phone (mobile Fortnite streamed in a browser tab, e.g. VMOS Cloud).
    # Off by default; `auto_queue.py --mobile-only` runs it without the PC bot.
    "mobile_enabled": False,
    "mobile_window_title": "VMOS",  # part of the browser window title (the active tab)
    "mobile_check_interval_sec": 1.0,
    "mobile_relocate_sec": 30.0,  # find the stream in the browser again this often
    "mobile_record_sec": 20.0,  # save a stream frame with its OCR text this often (0 = off)
    "mobile_actions": True,  # false = only watch and record, never tap
    "mobile_click_cooldown_sec": 2.5,  # min time between two taps
    # Mobile Fortnite readies up by itself; tap READY only when the button
    # stayed visible this long.
    "mobile_ready_delay_sec": 15.0,
    "mobile_leave_spectating": True,  # leave the match when the phone spectates
    # Leave when the phone is still in a match this long after the PC bot left
    # its match (0 = off; needs the PC bot in the same process).
    "mobile_leave_after_pc_sec": 45.0,
    "mobile_alert_sitting_out_sec": 900.0,  # ring when sitting out this long (0 = off)
    # Mobile debug: frames (PNG + .txt) and mobile.log in debug/mobile/<run>/.
    "mobile_debug_screenshots": True,
    "mobile_debug_max_files": 2000,  # frames kept; the oldest are deleted first
    "mobile_debug_keep_runs": 5,  # newest run folders kept in debug/mobile/ (0 = all)
    # Look for a new version on GitHub this often while running. When one is
    # found, the bot restarts outside a match (run.bat pulls and starts it).
    "auto_update": True,
    "auto_update_check_sec": 15.0,
    # Telegram message with what happened (matches, leaves, errors, alerts,
    # time in match / lobby) this often; 0 = off. Needs telegram_enabled.
    "summary_interval_sec": 3600.0,
}
STOP_KEY = 0x77  # VK_F8
INVITE_KEY = 0x76  # VK_F7: invite the saved party members now
PAUSE_KEY = 0x78  # VK_F9: toggle the bot's mouse / keyboard input
SKIP_PRESS_GAP_SEC = 0.3  # pause between SPACE presses in one round
JUMP_WORD = normalize("JUMP")  # "Space TO JUMP" on the battle bus
log = ui.log


def stop_requested() -> bool:
    return bool(win32api.GetAsyncKeyState(STOP_KEY) & 0x8000)


def invite_requested() -> bool:
    """F7 pressed since the last call (bit 0) or held now (bit 15)."""
    return bool(win32api.GetAsyncKeyState(INVITE_KEY) & 0x8001)


_pause_key_down = False


def check_pause_key() -> None:
    """Toggle the input pause on each F9 press (key-down edge)."""
    global _pause_key_down
    down = bool(win32api.GetAsyncKeyState(PAUSE_KEY) & 0x8000)
    if down and not _pause_key_down:
        paused = not input_paused()
        set_input_paused(paused)
        if paused:
            log("F9 - mouse / keyboard input PAUSED (the bot only watches). F9 again to resume.",
                "warn")
        else:
            log("F9 - mouse / keyboard input resumed.", "ok")
    _pause_key_down = down


def sleep_checked(seconds: float) -> None:
    end = time.time() + seconds
    while True:
        if stop_requested():
            raise KeyboardInterrupt
        check_pause_key()
        left = end - time.time()
        if left <= 0:
            return
        time.sleep(min(0.02, left))


# -- config -------------------------------------------------------------------
def load_config() -> dict:
    cfg = dict(DEFAULT_CONFIG)
    if CONFIG_PATH.exists():
        try:
            cfg.update(json.loads(CONFIG_PATH.read_text(encoding="utf-8")))
        except (OSError, json.JSONDecodeError) as e:
            log(f"config.json could not be read ({e}), using defaults.", "warn")
    return cfg


def save_config(cfg: dict) -> None:
    CONFIG_PATH.write_text(json.dumps(cfg, indent=2, ensure_ascii=False), encoding="utf-8")


def make_tracker(cfg: dict, target: str) -> MatchTracker:
    return MatchTracker(target, cfg["name_match_threshold"],
                        cfg["missing_checks_to_leave"], cfg["missing_seconds_to_leave"],
                        cfg["missing_seconds_hud_only"], cfg["leave_when_target_dead"])


# -- bot ----------------------------------------------------------------------
class Bot:
    def __init__(self, cfg: dict, target: str) -> None:
        self.cfg = cfg
        self.target = target
        self.ocr = OcrReader()
        self.vision = Vision(self.ocr)
        self.win = GameWindow()
        self.tracker = make_tracker(cfg, target)
        self.dbg = DebugRecorder(DEBUG_DIR, cfg["debug_screenshots"],
                                 keep_runs=cfg["debug_keep_runs"])
        self.state: State | None = None
        self.last_ready_click = 0.0
        self.last_recap_click = 0.0
        self.last_skip_press = 0.0
        self.next_ocr_refresh = 0.0
        self.warned_size = False
        self.prepared_hwnd = None
        self.status: ui.StatusBar | None = None
        self.caller: TelegramCaller | None = None  # Telegram alerts, None when off
        self.relay: Relay | None = None  # party invite room, None when off
        self.summary: Summary | None = None  # periodic Telegram summary, None when off
        self.party = PartyActions(self.win, self.vision, self.dbg, sleep_checked,
                                  cfg["name_match_threshold"])
        self.last_party_check = 0.0
        self.hold_ready_until = 0.0
        self.last_invite_sent = 0.0
        self.pending_invite: tuple[str, float, str] | None = None  # (sender, received at, invite id)
        # Invites this bot sent and still waits a reply for: invite ids,
        # names without a reply, retries left.
        self.invite_round: dict | None = None
        self.sitting_out = False  # reported "sitting_out" to the room
        self.restart_busy = False  # reported "restarting" to the room
        self.last_play_click = 0.0
        self.last_leave_at = 0.0  # time of the last successful match leave
        self.updater: UpdateChecker | None = None  # GitHub update check, None when off
        self.restarter = (GameRestarter(cfg, self.ring, self.message, sleep_checked)
                          if cfg["auto_restart"] else None)
        self.watchdog = Watchdog(cfg, self.ring, self.message,
                                 watch_no_window=not cfg["auto_restart"])
        self.reset_bus_gate()

    def ring(self, text: str, image: Image.Image | None = None):
        """Telegram message (with an optional screenshot) and call. Returns the
        pending Future, or None when Telegram is off."""
        if self.summary:
            self.summary.alert(text)
        if self.caller:
            return self.caller.ring(text, image)
        return None

    def message(self, text: str) -> None:
        """Telegram message only; no-op when Telegram is off."""
        if self.caller:
            self.caller.message(text)

    def reset_bus_gate(self) -> None:
        self.bus_seen = False
        self.bus_seen_at = 0.0
        self.match_seen_at: float | None = None

    @property
    def target_status(self) -> str:
        if self.state == State.INGAME and not self.bus_seen:
            return "waiting for bus"
        return self.tracker.status

    def bus_gate(self, frame: Image.Image, now: float) -> bool:
        """True once the battle bus was seen in this match. Before that the
        target is not watched: on the pregame island players load in late and
        drop out of the squad list. By the bus everyone is in. "Space TO JUMP"
        marks the bus; the falling prompts ("ENTER FREE FALL", "TO DEPLOY")
        also show on pregame launch pads, so they are not used."""
        if self.bus_seen:
            return True
        if self.match_seen_at is None:
            self.match_seen_at = now
        lines = self.vision.bus_prompt(frame)
        info = [f"bus prompt OCR: {[l.text for l in lines]}"]
        reason = ""
        if any(JUMP_WORD in l.norm for l in lines):
            reason = "battle bus"
        elif now - self.match_seen_at > self.cfg["bus_gate_timeout_sec"]:
            reason = f"bus not seen in {self.cfg['bus_gate_timeout_sec']:g} s"
        if not reason:
            return False
        log(f"{reason[0].upper() + reason[1:]} - watching target.", "ok")
        self.dbg.save(frame, "battle_bus", info + [reason])
        self.bus_seen = True
        self.bus_seen_at = now
        self.count("match")
        self.tracker.reset()  # forget anything seen on the pregame island
        return True

    # -- helpers ----------------------------------------------------------
    def prepare_window(self) -> None:
        """Once per game window (again after a game restart): focus, then move."""
        if input_paused() or not self.win.find() or self.win.hwnd == self.prepared_hwnd:
            return
        if self.win.focus():
            log("Fortnite window focused.", "ok")
        else:
            log("Could not focus the Fortnite window; will retry before each input.", "warn")
        if self.cfg["move_window_to_origin"] and self.win.move_to_origin():
            log("Game window moved to the top-left corner (0, 0).", "ok")
        self.prepared_hwnd = self.win.hwnd
        sleep_checked(0.5)

    def set_state(self, state: State, frame: Image.Image | None, debug: list[str]) -> None:
        if state == self.state:
            return
        log(state.value, "state")
        self.dbg.save(frame, f"state_{state.name}", debug)
        self.state = state
        self.count_screen(state)
        if state != State.INGAME and state not in (State.UNKNOWN,):
            if self.tracker.armed:
                log("Match over / back in lobby: target watch reset.", "info")
            self.tracker.reset()
            self.reset_bus_gate()
            self.dbg.clear_ring()

    def count(self, key: str) -> None:
        """Count an event for the periodic summary."""
        if self.summary:
            self.summary.count("PC", key)

    def count_screen(self, state: State) -> None:
        if self.summary:
            self.summary.screen("PC", pc_category(state.name))

    # -- main loop --------------------------------------------------------
    def run(self) -> bool:
        """Runs until F8 / Ctrl+C or an error. Returns True to restart for an update."""
        with ui.StatusBar(self.target) as status:
            self.status = status
            invite_requested()  # forget F7 presses made before the start
            while True:
                t0 = time.perf_counter()
                self.prepare_window()
                frame = self.win.capture()
                fast = self.step(frame)
                if invite_requested():
                    self.manual_invite()
                self.handle_relay()
                if self.restarter:
                    self.restarter.update(time.time(), self.win.hwnd, self.state)
                    self.report_restart()
                self.watchdog.update(time.time(), self.state, frame,
                                     paused=bool(self.restarter and self.restarter.busy))
                status.update(state=self.state or State.UNKNOWN,
                              target_status=self.target_status,
                              input_paused=input_paused(),
                              check_ms=(time.perf_counter() - t0) * 1000)
                if self.update_now():
                    return True
                sleep_checked(self.cfg["fast_check_interval_sec"] if fast
                              else self.cfg["check_interval_sec"])

    def update_now(self) -> bool:
        """An update is waiting and nothing would be lost by a restart now:
        not in a match (the target watch), no game restart, no invite open."""
        if not (self.updater and self.updater.ready):
            return False
        if self.state == State.INGAME or (self.restarter and self.restarter.busy):
            return False
        if self.pending_invite or self.invite_round:
            return False
        log("Restarting to install the update...", "action")
        return True

    # -- party invites (relay) ----------------------------------------------
    def handle_relay(self) -> None:
        """Messages from the other bots in the room. A party invite is
        accepted in the lobby; one received in a match waits for the lobby."""
        if not self.relay:
            return
        for msg in self.relay.poll():
            kind = msg.get("type")
            if kind == "invite":
                self.on_invite_message(msg)
            elif kind == "invite_reply":
                self.on_invite_reply(msg)
            elif kind == "status":
                self.on_status(msg)
        if not self.pending_invite:
            return
        sender, received, invite_id = self.pending_invite
        if time.time() - received > self.cfg["relay_invite_pending_sec"]:
            log(f"Party: invite from [bold]{sender}[/] expired before the lobby.", "warn")
            self.pending_invite = None
            self.reply_invite(invite_id, False, "expired before the lobby")
            return
        if self.state not in LOBBY_STATES:
            return
        self.pending_invite = None
        self.answer_invite(sender, invite_id)

    def own_name(self) -> str:
        return str(self.cfg.get("relay_own_name") or "")

    def reply_invite(self, invite_id: str, ok: bool, reason: str = "") -> None:
        """Tell the inviting bot the result (old senders send no invite id)."""
        if self.relay and invite_id:
            self.relay.send_reply(invite_id, self.own_name(), ok, reason)

    def answer_invite(self, sender: str, invite_id: str = "") -> None:
        """Always accept the invite, unless the sender is already in the
        party (checked on a fresh read of the party list). The sender gets
        the result as a reply."""
        info = self.party.read_party()
        if info.ok:
            self.remember_party(info)
            thr = self.cfg["name_match_threshold"]
            if any(name_matches(sender, o, thr) for o in info.others):
                log(f"Party: [bold]{sender}[/] is already in the party.", "ok")
                self.reply_invite(invite_id, True, "already in the party")
                return
        log(f"Party: accepting the invite from [bold]{sender}[/]", "info")
        if self.party.accept(sender, self.cfg["relay_accept_timeout_sec"]):
            self.last_party_check = 0.0  # read the new party before READY
            self.reply_invite(invite_id, True)
        else:
            self.reply_invite(invite_id, False, "invite not found or not accepted")

    def on_invite_reply(self, msg: dict) -> None:
        """Reply to an invite of this bot. Accepted by everyone: stop holding
        READY. Not accepted: invite that member again while retries are left."""
        rnd = self.invite_round
        name = str(msg.get("from") or "?")
        if not rnd or msg.get("re") not in rnd["ids"]:
            return  # reply to another bot's invite
        thr = min(self.cfg["name_match_threshold"], 0.6)  # names read by two OCRs
        match = next((n for n in rnd["pending"] if name_matches(n, name, thr)), None)
        if match is None:
            log(f"Relay: reply from [bold]{name}[/], who was not invited.", "info")
            return
        rnd["pending"].remove(match)
        if msg.get("ok"):
            log(f"Party: [bold]{name}[/] accepted the invite.", "ok")
        else:
            reason = str(msg.get("reason") or "no reason")
            log(f"Party: [bold]{name}[/] did not accept the invite ({reason}).", "warn")
            if rnd["retries"] > 0 and self.state in LOBBY_STATES:
                rnd["retries"] -= 1
                log(f"Party: inviting [bold]{match}[/] again.", "action")
                if self.party.invite([match]):
                    # Still pending without a relay message: the READY hold
                    # then ends by its timeout.
                    rnd["pending"].append(match)
                    invite_id = self.relay and self.relay.send_invite(self.own_name(), [match])
                    if invite_id:
                        rnd["ids"].add(invite_id)
                self.hold_ready_until = time.time() + self.cfg["relay_invite_wait_sec"]
        if not rnd["pending"]:
            log("Party: every invite answered - READY no longer held.", "ok")
            self.invite_round = None
            self.hold_ready_until = 0.0
            self.last_party_check = 0.0  # read the new party before READY

    def on_status(self, msg: dict) -> None:
        name = str(msg.get("from") or "?")
        event = str(msg.get("event") or "")
        detail = str(msg.get("detail") or "")
        text = {"sitting_out": "is sitting out", "restarting": "is restarting Fortnite",
                "back": "is back"}.get(event, event)
        log(f"Relay: [bold]{name}[/] {text}" + (f" ({detail})" if detail else ""),
            "ok" if event == "back" else "warn")

    def report_status(self, event: str, detail: str = "") -> None:
        if self.relay:
            self.relay.send_status(self.own_name(), event, detail)

    def set_sitting_out(self, sitting: bool, detail: str) -> None:
        """Tell the room once when this bot starts or stops sitting out."""
        if sitting == self.sitting_out:
            return
        self.sitting_out = sitting
        log(f"Party: {'sitting out' if sitting else 'no longer sitting out'} ({detail}).",
            "warn" if sitting else "ok")
        self.report_status("sitting_out" if sitting else "back", detail)

    def report_restart(self) -> None:
        """Tell the room when a game restart starts and ends."""
        busy = bool(self.restarter and self.restarter.busy)
        if busy == self.restart_busy:
            return
        self.restart_busy = busy
        if busy:
            self.count("game_restart")
            self.report_status("restarting", "Fortnite crashed")
        else:
            self.report_status("back", "Fortnite restarted")

    def on_invite_message(self, msg: dict) -> None:
        sender = str(msg.get("from") or "")
        to = [str(t) for t in msg.get("to") or []]
        own = self.cfg.get("relay_own_name", "")
        thr = self.cfg["name_match_threshold"]
        log(f"Relay: party invite from [bold]{sender or '?'}[/]"
            + (f" to {', '.join(to)}" if to else ""), "action")
        if not sender:
            return
        if own and name_matches(own, sender, thr):
            return  # another bot with this name
        if own and to and not any(name_matches(own, t, thr) for t in to):
            log("Party: the invite is not for this bot.", "info")
            return
        log(f"Party: will accept the invite from [bold]{sender}[/] in the lobby.", "info")
        self.pending_invite = (sender, time.time(), str(msg.get("id") or ""))

    def ready_allowed(self) -> bool:
        """Party check before READY (relay on). Alone with known teammates:
        invite them, tell the room and hold READY while they join."""
        now = time.time()
        if not self.relay:
            return True
        if now < self.hold_ready_until or self.pending_invite:
            return False
        if now - self.last_party_check < self.cfg["relay_party_check_sec"]:
            return True
        self.last_party_check = now
        info = self.party.read_party()
        if not info.ok:
            log("Party: party list not readable; clicking READY anyway.", "warn")
            return True
        self.remember_party(info)
        if info.others:
            return True
        known = self.cfg.get("relay_party_members") or []
        if not known:
            log("Party: alone and no earlier party members known.", "warn")
            return True
        log(f"Party: alone - inviting {', '.join(known)}", "action")
        self.send_invites(info.own, known)
        self.last_party_check = 0.0  # check again once the hold is over
        self.hold_ready_until = time.time() + self.cfg["relay_invite_wait_sec"]
        return False

    def remember_party(self, info: PartyInfo) -> None:
        """Save the own name and the other members in config.json. A smaller
        party than the saved one only adds names, so a member who is missing
        for a moment (crash, left for a game) is not forgotten."""
        thr = self.cfg["name_match_threshold"]
        saved = list(self.cfg.get("relay_party_members") or [])
        if len(info.others) >= len(saved):
            members = list(info.others)
        else:
            members = saved + [n for n in info.others
                               if not any(name_matches(n, s, thr) for s in saved)]
        changed = False
        if info.own and info.own != self.cfg.get("relay_own_name"):
            self.cfg["relay_own_name"] = info.own
            changed = True
        if members != saved:
            self.cfg["relay_party_members"] = members
            log(f"Party: members saved: {', '.join(members)}", "info")
            changed = True
        if changed:
            save_config(self.cfg)
        if info.sitting_out:
            self.set_sitting_out(True, f"party list status: {info.own_status}")

    def send_invites(self, own: str, names: list[str]) -> list[str]:
        """Invite `names` from the friend list, then tell the room."""
        invited = self.party.invite(names)
        self.last_invite_sent = time.time()
        if invited and self.relay:
            invite_id = self.relay.send_invite(own or self.own_name(), invited)
            if invite_id:
                # Replies end the READY hold early or trigger a new invite.
                self.invite_round = {"ids": {invite_id}, "pending": list(invited),
                                     "retries": int(self.cfg["relay_invite_retries"])}
        return invited

    def manual_invite(self) -> None:
        """F7: invite every saved member who is not in the party now."""
        log("F7 - inviting the party", "action")
        info = self.party.read_party()
        if not info.ok:
            # Without the party list the bot cannot tell who is already in.
            log("Party: party list not readable; nobody invited. Try F7 again.", "warn")
            return
        self.remember_party(info)
        known = self.cfg.get("relay_party_members") or []
        if not known:
            log("Party: no saved party members yet. Play once together, or set "
                "relay_party_members in config.json.", "warn")
            return
        thr = self.cfg["name_match_threshold"]
        missing = [n for n in known
                   if not any(name_matches(n, o, thr) for o in info.others)]
        if not missing:
            log("Party: everyone is already in the party.", "ok")
            return
        invited = self.send_invites(info.own, missing)
        log(f"Party: invited {', '.join(invited) or 'nobody'}"
            + ("" if self.relay else " (relay off: the others must accept by hand)"), "ok")
        invite_requested()  # drop F7 presses made during the flow

    def step(self, frame: Image.Image | None) -> bool:
        """One check. Returns True when the fast in-match interval applies."""
        if frame is None:
            self.set_state(State.NO_WINDOW, None, [])
            return False
        if not self.warned_size and abs(frame.width / frame.height - 16 / 9) > 0.02:
            log(f"Window is {frame.width}x{frame.height}, not 16:9; detection may be inaccurate.", "warn")
            self.warned_size = True

        now = time.time()
        # Fast path: in a match with the target armed. Pixel template only
        # (about 15 ms); OCR runs only when the template does not match.
        if self.state == State.INGAME and self.tracker.armed:
            if self.tracker.quick_present(frame) and now < self.next_ocr_refresh:
                return True
            lines = self.vision.read_squad(frame, self.tracker.squad_read_done)
            v = self.track(frame, lines, now)
            self.next_ocr_refresh = now + self.cfg["ocr_refresh_sec"]
            self.handle_verdict(frame, v, [f"squad OCR: {[l.text for l in lines]}"])
            if v.event != "hud_hidden":
                return True
            # HUD not readable: maybe the match ended. Fall through to full detection.

        det = self.vision.detect(frame, self.tracker.squad_read_done)
        self.set_state(det.state, frame, det.debug)

        if det.state in (State.INGAME, State.LOBBY_MATCHMAKING, State.LOBBY_WAITING):
            self.set_sitting_out(False, "queueing with the party")

        if det.state == State.LOBBY_NOT_READY:
            if (time.time() - self.last_ready_click >= self.cfg["ready_click_cooldown_sec"]
                    and self.ready_allowed()):
                self.click_ready(det)
        elif det.state == State.LOBBY_OTHER and det.play_click:
            # Lobby, but no READY / party panel: another tab (V-bucks, shop, ...).
            if (time.time() - self.last_play_click >= self.cfg["play_tab_cooldown_sec"]
                    and not self.play_tab_held()):
                log("Lobby without the party view - clicking the PLAY tab", "action")
                self.dbg.save(frame, "click_play_tab", det.debug + [f"click {det.play_click}"])
                self.win.click(*det.play_click)
                self.last_play_click = time.time()
        elif det.state == State.LOBBY_STILL_HERE:
            if time.time() - self.last_ready_click >= self.cfg["ready_click_cooldown_sec"]:
                log("'Are you still here?' - clicking NOT YET", "action")
                self.dbg.save(frame, "click_not_yet", det.debug + [f"click {det.not_yet_click}"])
                self.win.click(*det.not_yet_click)
                self.last_ready_click = time.time()
                self.set_sitting_out(True, "answered NOT YET on 'Are you still here?'")
        elif det.state == State.ERROR_DIALOG:
            if time.time() - self.last_recap_click >= self.cfg["ready_click_cooldown_sec"]:
                log("Error dialog - clicking CONTINUE", "action")
                self.dbg.save(frame, "click_error_continue", det.debug + [f"click {det.continue_click}"])
                self.win.click(*det.continue_click)
                self.last_recap_click = time.time()
                self.watchdog.error_dialog(self.last_recap_click)
                self.count("error_dialog")
        elif det.state == State.PLACEMENT:
            if time.time() - self.last_skip_press >= self.cfg["skip_press_cooldown_sec"]:
                log(f"Placement screen - pressing SPACE x{det.skip_presses}", "action")
                self.dbg.save(frame, "press_skip_placement", det.debug)
                for i in range(det.skip_presses):
                    if i:
                        sleep_checked(SKIP_PRESS_GAP_SEC)
                    self.win.press("space")
                self.last_skip_press = time.time()
        elif det.state == State.REWARD:
            if time.time() - self.last_recap_click >= self.cfg["ready_click_cooldown_sec"]:
                log("Reward screen - clicking CLAIM", "action")
                self.dbg.save(frame, "click_claim", det.debug + [f"click {det.claim_click}"])
                self.win.click(*det.claim_click)
                self.last_recap_click = time.time()
        elif det.state == State.MATCH_RECAP:
            if time.time() - self.last_recap_click >= self.cfg["ready_click_cooldown_sec"]:
                log("Match recap - clicking Return to lobby", "action")
                self.dbg.save(frame, "click_recap_return", det.debug + [f"click {det.recap_click}"])
                self.win.click(*det.recap_click)
                self.last_recap_click = time.time()
        elif det.state == State.INGAME:
            if not self.bus_gate(frame, now):
                return False
            v = self.track(frame, det.squad_lines, now)
            self.next_ocr_refresh = now + self.cfg["ocr_refresh_sec"]
            self.handle_verdict(frame, v, det.debug)
            if not self.tracker.armed:
                self.check_target_absent(frame, now, det.debug + v.info)
            return self.tracker.armed
        return False

    def play_tab_held(self) -> bool:
        """True shortly after a match leave: the game opens the party view by
        itself, so the PLAY tab is not clicked."""
        return time.time() - self.last_leave_at < self.cfg["play_tab_after_leave_sec"]

    def click_ready(self, det: Detection) -> None:
        """Click the PLAY tab first, so READY is clicked on the party view and
        never on another tab; then READY, if the fresh frame still shows it.
        Shortly after a match leave the PLAY tab click is skipped."""
        if det.play_click and not self.play_tab_held():
            self.win.click(*det.play_click)
            sleep_checked(0.6)
            frame = self.win.capture()
            if frame is None:
                return
            det = self.vision.detect(frame)
            if det.state != State.LOBBY_NOT_READY:
                log(f"After the PLAY tab: {det.state.value} - READY not clicked.", "info")
                self.set_state(det.state, frame, det.debug)
                return
        else:
            frame = self.win.capture()
        log("Clicking READY", "action")
        self.dbg.save(frame, "click_ready", det.debug + [f"click {det.ready_click}"])
        self.win.click(*det.ready_click)
        self.last_ready_click = time.time()
        self.count("ready")
        self.set_sitting_out(False, "clicked READY")

    def track(self, frame: Image.Image, lines, now: float) -> Verdict:
        return self.tracker.update(frame, lines, now,
                                   own_hud=self.vision.own_hud_visible(frame),
                                   find_elsewhere=lambda: self.vision.read_full(frame))

    def handle_verdict(self, frame: Image.Image, v: Verdict, debug: list[str]) -> None:
        info = debug + v.info
        self.dbg.remember(frame, info)
        if v.event == "armed":
            log(f"Target [bold bright_yellow]{self.target}[/] spotted in squad list - watching.", "ok")
            self.dbg.save(frame, "armed", info)
            self.watchdog.target_seen()
        elif v.event == "ocr_miss_pixel_present":
            self.dbg.save(frame, "ocr_miss_pixel_present", info, min_interval=5.0)
        elif v.event == "hud_hidden":
            self.dbg.save(frame, "hud_hidden", info, min_interval=10.0)
        elif v.event == "target_elsewhere":
            self.dbg.save(frame, "target_elsewhere", info, min_interval=10.0)
        elif v.event in ("target_row_present", "target_row_dead"):
            # Name unreadable, but the target's row (portrait) is still there.
            self.dbg.save(frame, v.event, info, min_interval=10.0)
        elif v.counted_missing:
            # Log only the first miss; the status bar shows the running count.
            if self.tracker.missing == 1:
                log("Target not visible - confirming...", "warn")
            self.dbg.save(frame, v.event, info)
        if v.leave:
            log(f"Target [bold bright_yellow]{self.target}[/] LEFT - leaving the match!", "alert")
            self.leave()

    def check_target_absent(self, frame: Image.Image, now: float, debug: list[str]) -> None:
        """Target never read in the squad list although the bus was seen a
        while ago: the target is not in this match and cannot join any more."""
        waited = now - self.bus_seen_at
        if waited < self.cfg["target_absent_after_bus_sec"]:
            return
        if not self.vision.own_hud_visible(frame):
            return  # squad list may not be shown (spectating, menu open)
        log(f"Target [bold bright_yellow]{self.target}[/] not in the squad list "
            f"{waited:.0f} s after the bus - leaving the match!", "alert")
        self.dbg.save(frame, "target_absent", debug + [f"{waited:.1f} s after the bus"])
        self.watchdog.target_absent()
        self.leave()

    def leave(self) -> None:
        self.dbg.dump_ring("before_leave")
        if self.leave_match():
            self.last_leave_at = time.time()
            self.count("leave")
            if self.status:
                self.status.update(leaves=self.status.leaves + 1)
            # Wait for the next bus again, so the frames shown until the match
            # closes do not trigger another leave.
            self.reset_bus_gate()
        else:
            frame = self.win.capture()
            self.dbg.save(frame, "leave_failed", [])
            self.count("leave_failed")
            self.watchdog.leave_failed(frame)
        self.tracker.reset()

    def leave_match(self, timeout: float = 12.0) -> bool:
        """ESC -> hamburger -> Return to lobby, polling the screen instead of
        fixed waits so each step fires as soon as the UI is ready."""
        log("Pressing ESC", "action")
        if not self.win.press("esc"):
            log("Could not focus the game window; leave aborted.", "alert")
            return False
        esc_at, hamburger_at = time.time(), 0.0
        end = time.time() + timeout
        while time.time() < end:
            frame = self.win.capture()
            if frame is None:
                return False
            lines = self.vision.menu_lines(frame)
            info = [f"menu OCR: {[l.text for l in lines]}"]
            btn = find_line(lines, "Return to lobby")
            now = time.time()
            if btn:
                cx, cy = btn.center
                log("Clicking Return to lobby", "action")
                self.dbg.save(frame, "menu_return_to_lobby", info + [f"click ({cx:.0f},{cy:.0f})"])
                self.win.click(round(cx), round(cy))
                return True
            if self.vision.menu_open(frame, lines):
                if now - hamburger_at > 1.5:
                    log("Clicking hamburger menu", "action")
                    self.dbg.save(frame, "menu_hamburger", info)
                    self.win.click(*self.vision.point(frame, HAMBURGER))
                    hamburger_at = now
            elif now - esc_at > 1.5:
                log("Menu not visible - pressing ESC again", "warn")
                self.dbg.save(frame, "menu_not_visible", info)
                self.win.press("esc")
                esc_at = now
            sleep_checked(0.05)
        log("Return to lobby not found.", "alert")
        return False


def run(cfg: dict, resume: bool = False) -> bool:
    """Returns True when the bot stopped to restart for an update."""
    ui.banner()
    prev = cfg.get("target_player", "").strip()
    target = prev if resume and prev else ui.ask_target(prev)
    cfg["target_player"] = target
    save_config(cfg)
    bot = Bot(cfg, target)
    bot.caller = make_caller(cfg, TELEGRAM_SESSION)
    bot.relay = make_relay(cfg, target)
    bot.updater = UpdateChecker.create(ROOT, cfg, log)
    bot.summary = make_summary(cfg, bot.caller)
    phone = (mobile.start_thread(cfg, DEBUG_DIR, pc_state=lambda: bot.state, ring=bot.ring,
                                 summary=bot.summary)
             if cfg["mobile_enabled"] else None)
    ui.info_panel([
        ("Target", f"[bold bright_yellow]{target}[/]"),
        ("OCR language", bot.ocr.language),
        ("Leave after", f"{cfg['missing_checks_to_leave']} checks and "
                        f"{cfg['missing_seconds_to_leave']:g} s missing"),
        ("Target eliminated", "leave" if cfg["leave_when_target_dead"]
                              else "stay until the target leaves"),
        ("Debug", str(bot.dbg.dir) if bot.dbg.enabled else "off"),
        ("Telegram", f"calls {cfg['telegram_callee']}" if bot.caller else "off"),
        ("Summary", f"Telegram message every {cfg['summary_interval_sec'] / 60:g} min"
                    if bot.summary else "off"),
        ("Invite relay", (f"room of {target}"
                          + (" (signed with relay_secret)" if bot.relay.secret else "")
                          if bot.relay else "off")),
        ("Auto restart", f"on (window gone {cfg['restart_after_missing_sec']:g} s, "
                         f"max {cfg['restart_max_per_30min']} / 30 min)"
                         if cfg["auto_restart"] else "off"),
        ("Invite party", "F7 (saved members: "
                         f"{', '.join(cfg.get('relay_party_members') or []) or 'none yet'})"),
        ("Auto update", (f"checks GitHub every {cfg['auto_update_check_sec']:g} s, "
                         "restarts outside a match"
                         if bot.updater.can_restart else "checks GitHub (start run.bat to install)")
                        if bot.updater else "off"),
        ("Cloud phone", f"on (browser tab with {cfg['mobile_window_title']!r} in its title)"
                        if phone else "off"),
        ("Pause input", "F9 (toggle; the bot stops moving the mouse)"),
        ("Stop", "F8 or Ctrl+C"),
    ])
    try:
        return bot.run()
    except Exception as e:
        # Ring before the traceback ends the script (F8 / Ctrl+C never get here).
        text = f"fn-auto-queue stopped with an error: {e!r}"
        log(text, "alert")
        fut = bot.ring(text[:900], bot.win.capture())
        if fut:
            try:
                fut.result(timeout=cfg["telegram_ring_seconds"] + 15)
            except Exception:
                pass
        raise
    finally:
        if bot.summary:
            bot.summary.stop()
        if bot.updater:
            bot.updater.stop()
        if bot.caller:
            bot.caller.stop()
        if bot.relay:
            bot.relay.stop()


def make_summary(cfg: dict, caller: TelegramCaller | None,
                 sources: tuple[str, ...] = ("PC", "Phone")) -> Summary | None:
    """Periodic Telegram summary; None when Telegram or the summary is off."""
    if not caller or cfg["summary_interval_sec"] <= 0:
        return None
    summary = Summary(cfg["summary_interval_sec"], caller.message, sources)
    summary.start()
    return summary


def mobile_only(cfg: dict) -> None:
    """Cloud phone bot alone, in the main thread (F8 stops, F9 pauses input)."""
    ui.banner()
    ui.info_panel([
        ("Cloud phone", f"browser tab with {cfg['mobile_window_title']!r} in its title"),
        ("Pause input", "F9 (toggle; the bot stops moving the mouse)"),
        ("Stop", "F8 or Ctrl+C"),
    ])
    caller = make_caller(cfg, TELEGRAM_SESSION)
    summary = make_summary(cfg, caller, sources=("Phone",))

    def ring(text: str, image: Image.Image | None = None):
        if summary:
            summary.alert(text)
        return caller.ring(text, image) if caller else None

    try:
        mobile.MobileBot(cfg, DEBUG_DIR, sleep_checked, ring=ring, summary=summary).run()
    finally:
        if summary:
            summary.stop()
        if caller:
            caller.stop()


def telegram_test(cfg: dict, text: str) -> None:
    """Log in (asks for the code on the first run), then message and ring once."""
    if not cfg.get("telegram_enabled"):
        log("Set telegram_enabled to true in config.json first.", "warn")
        return
    caller = make_caller(cfg, TELEGRAM_SESSION)
    if not caller:
        return
    try:
        caller.ring(text).result()
        log("Telegram test done.", "ok")
    finally:
        caller.stop()


def relay_test(cfg: dict, from_name: str) -> None:
    """Join the target's room (target asked like at startup), optionally send
    an invite, then print every message from the other bots until F8 / Ctrl+C."""
    target = ui.ask_target(cfg.get("target_player", "").strip())
    cfg["target_player"] = target
    save_config(cfg)
    relay = make_relay(cfg, target)
    if not relay:
        log("Set relay_enabled to true in config.json first.", "warn")
        return
    try:
        sleep_checked(2.0)  # let the listener connect
        if from_name and relay.send_invite(from_name):
            log(f"Relay: invite from [bold]{from_name}[/] sent.", "ok")
        log("Listening... (F8 / Ctrl+C to stop)", "info")
        while True:
            for msg in relay.poll():
                log(f"Relay: {json.dumps(msg, ensure_ascii=False)}", "action")
            sleep_checked(0.2)
    finally:
        relay.stop()


# -- offline test -------------------------------------------------------------
def collect_images(paths: list[str]) -> list[Path]:
    out: list[Path] = []
    for p in map(Path, paths):
        out += sorted(p.glob("*.png")) if p.is_dir() else [p]
    return out


def test_images(paths: list[str], region: str | None, target: str | None, cfg: dict) -> None:
    # OCR text can hold characters the console code page cannot print.
    sys.stdout.reconfigure(errors="replace")
    vision = Vision(OcrReader())
    social = SocialReader(vision)
    tracker = make_tracker(cfg, target) if target else None
    now = 0.0
    for path in collect_images(paths):
        frame = Image.open(path).convert("RGB")
        if region:
            x, y, w, h = (int(v) for v in region.split(","))
            frame = frame.crop((x, y, x + w, y + h))
        det = vision.detect(frame, tracker.squad_read_done if tracker else None)
        print(f"{path}: {det.state.value}")
        for d in det.debug:
            print("   ", d)
        if det.ready_click:
            print("    READY click:", det.ready_click)
        if det.recap_click:
            print("    Return to lobby click:", det.recap_click)
        if det.continue_click:
            print("    CONTINUE click:", det.continue_click)
        if det.claim_click:
            print("    CLAIM click:", det.claim_click)
        if det.not_yet_click:
            print("    NOT YET click:", det.not_yet_click)
        if det.play_click:
            print("    PLAY tab click:", det.play_click)
        if det.state == State.INGAME:
            prompt = [l.text for l in vision.bus_prompt(frame)]
            print(f"    bus prompt: {prompt} -> "
                  f"bus={any(JUMP_WORD in normalize(t) for t in prompt)}")
        if tracker and det.state == State.INGAME:
            v = tracker.update(frame, det.squad_lines, now,
                               own_hud=vision.own_hud_visible(frame),
                               find_elsewhere=lambda: vision.read_full(frame))
            print(f"    tracker: event={v.event or '-'} leave={v.leave}")
            for i in v.info:
                print("     ", i)
        lines = vision.menu_lines(frame)
        print("    menu open:", vision.menu_open(frame, lines),
              "| Return to lobby:", bool(find_line(lines, "Return to lobby")))
        if find_line(lines, "Social", 0.85) or find_line(lines, "Party members", 0.85):
            slines = social.lines(frame)
            party = social.read_party(frame, slines, cfg["name_match_threshold"])
            if party.ok:
                print(f"    party: {party.count} | own: {party.own!r} | others: {party.others}")
            for row in social.rows(frame, slines):
                print(f"    social row: {row.text!r} | {row.status_text!r}")
        now += cfg["check_interval_sec"]


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--test", nargs="+", metavar="PATH", help="test detection on images or a debug folder")
    ap.add_argument("--region", help="x,y,w,h: game client area inside the image")
    ap.add_argument("--target", help="target name for --test (simulates the tracker)")
    ap.add_argument("--telegram-test", nargs="?", const="fn-auto-queue: Telegram test call.",
                    metavar="TEXT", help="log in to Telegram, send TEXT and ring once")
    ap.add_argument("--relay-test", nargs="?", const="", metavar="FROM",
                    help="join the target's relay room and print messages; with FROM, "
                         "also send an invite from that name")
    ap.add_argument("--resume", action="store_true",
                    help="keep the saved target without asking (restart after an update)")
    ap.add_argument("--mobile-only", action="store_true",
                    help="run only the cloud phone bot (no PC game needed)")
    ap.add_argument("--mobile", action="store_true",
                    help="with --test: the images are phone stream frames (debug/mobile)")
    args = ap.parse_args()

    cfg = load_config()
    if args.mobile_only:
        try:
            mobile_only(cfg)
        except KeyboardInterrupt:
            log("Stopped.", "info")
        return
    if args.relay_test is not None:
        try:
            relay_test(cfg, args.relay_test)
        except KeyboardInterrupt:
            log("Stopped.", "info")
        return
    if args.test and args.mobile:
        mobile.test_images(collect_images(args.test))
        return
    if args.test:
        test_images(args.test, args.region, args.target, cfg)
        return
    if args.telegram_test is not None:
        try:
            telegram_test(cfg, args.telegram_test)
        except KeyboardInterrupt:
            log("Stopped.", "info")
        return
    try:
        if run(cfg, args.resume):
            sys.exit(RESTART_EXIT_CODE)
    except KeyboardInterrupt:
        log("Stopped.", "info")
        sys.exit(0)


if __name__ == "__main__":
    main()
