# fn-auto-queue

Python script that watches the Fortnite game window and reacts to what it sees on screen:

1. In the lobby it clicks **READY**.
2. In the match it watches the squad list (bottom left). When the chosen teammate
   (the *target*) disappears from the list, it presses `ESC`, opens the hamburger tab
   and clicks **Return to lobby**.
3. On the match recap screen after an elimination (`RETURN TO LOBBY` / `PLAY AGAIN`)
   it clicks **Return to lobby**.
4. On a reward screen (for example "TREASURE FOUND!") it clicks **CLAIM** or
   **CLAIM ALL**.
5. Back in the lobby the loop starts again.

## Requirements

- Windows 10 or 11 with an English OCR language pack (installed with English display
  language; otherwise run in an admin PowerShell:
  `Add-WindowsCapability -Online -Name "Language.OCR~~~en-US~0.0.1.0"`).
- Python 3.10+.
- Fortnite set up as described in [Fortnite settings](#fortnite-settings).

## Fortnite settings

The script finds buttons and text at fixed positions and reads English words with OCR,
so change these settings in Fortnite before the first run:

| Setting | Where | Value | Why |
|---------|-------|-------|-----|
| Window Mode | Settings > Video > Display | **Windowed** | The script captures and clicks inside the game window |
| Resolution | Settings > Video > Display | Any **16:9** size, for example 1280x720 or 1920x1080 | Positions are defined for 1280x720 and scaled; other aspect ratios shift them (the console warns) |
| Language | Settings > Game > Region & Language | **English** | Detection looks for English words such as `READY`, `SHOP`, `RETURN TO LOBBY` |
| HUD Scale | Settings > Game UI > HUD | **100%** (default) | The squad list and health bar are expected at their default size and place |
| HUD elements | Settings > Game UI > HUD | Squad list (teammates) and own health bar **on** | The squad list is used to watch the target; the health bar tells the script it is in a match |
| HUD layout | HUD Layout Tool | Default layout | Moved HUD elements are not found |

Also keep the game window visible on screen, not minimized and not covered by other
windows. With `move_window_to_origin` on, the script moves the window to the top-left
corner of the screen.

## Setup

```powershell
py -3 -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
```

## Run

Easiest: double-click `run.bat`. It:

- pulls the latest version from GitHub (fast-forward only; skipped when offline, when
  there are local changes, or with `run.bat --no-update`),
- finds Python 3.10+ and creates `.venv` if it is missing or broken,
- installs `requirements.txt` whenever it changed since the last install,
- starts `auto_queue.py`.

If the folder came from a ZIP download, `run.bat` links it to the GitHub repo on the
first start (needs Git for Windows). `config.json` is never touched.

While the bot runs it also checks GitHub every `auto_update_check_sec` seconds
(`git ls-remote`, one small request). When a new version is pushed, the bot waits until
it is not in a match (no game restart or party invite in progress either), exits, and
`run.bat` pulls the update, installs changed requirements and starts the bot again with
the saved target, without asking. Local changes or local commits not on GitHub block
this. A manual start (without `run.bat`) only logs that an update is available.

Manual start:

```powershell
.\.venv\Scripts\python.exe auto_queue.py
```

At start the script asks for the target player name. The name is saved in
`config.json`; on the next start press Enter to keep it, or type a new name.

The console UI is coloured (rich): a banner, a settings panel, a colour-coded event log
(`STATE`, `ACTION`, `OK`, `WARN`, `ALERT`) and a live status bar at the bottom with the
current state, target status, check time, leave count and uptime.

Stop: `F8`, or `Ctrl+C` in the console. Moving the mouse into a screen corner also aborts
(fail-safe).

Pause input: `F9` toggles. While paused the bot sends no mouse or keyboard input and
does not focus the game window, so the PC can be used. It still watches the screen and
logs. The footer of the status bar shows `F9 = mouse on` or `MOUSE PAUSED`.

Before every click or key press the script brings the game window to the foreground.
If that fails, no input is sent.

## How detection works

All positions are defined for a 1280x720 client area and scaled to the real window
size. Detection uses the Windows built-in OCR (no extra install, about 40 ms per read)
plus a pixel colour check:

| State | Detection | Action |
|-------|-----------|--------|
| No window | Fortnite window not found or minimized | wait |
| Lobby (any) | OCR finds at least 2 of `SHOP`, `LOCKER`, `QUESTS`, ... in the top bar | – |
| Lobby, not ready | lobby + `READY` in the left panel + yellow button pixel | click the PLAY tab, check the screen again, then click READY |
| Lobby, other | lobby top bar, but none of the lobby states below (another tab, e.g. V-bucks or Shop) | click the PLAY tab (at most every `play_tab_cooldown_sec`) |
| Lobby, party in match | lobby + `WATCH` button (party members still in a match) | **no click** |
| Lobby, waiting for party | lobby + `CANCEL` + `Waiting for Players`, cream button pixel | wait |
| Lobby, matchmaking | lobby + `CANCEL` (for example with `Finding Server`), cream button pixel | wait |
| Loading | OCR finds `CONNECTING` / `LOADING` bottom left | wait |
| Error dialog | OCR finds `CONTINUE` in the screen centre on a yellow button (e.g. "There was a problem – Network Connection Lost"); checked first | click CONTINUE |
| Reward screen | OCR finds a button with `CLAIM` in it (`CLAIM` or `CLAIM ALL`) at the bottom centre, cream button pixel | click it (the screen closes after a short animation) |
| Match recap | OCR finds `RETURN TO LOBBY` and `PLAY AGAIN` on the right | click Return to lobby |
| In match | OCR reads names in the bottom-left squad list, or the own health bar is visible | watch target (only once the battle bus was seen) |
| Unknown | none of the above (transitions) | wait |

Leave logic. Every error is designed to keep the bot in the match, not to make it leave:

0. Nothing is watched on the pregame island, where players load in late and drop out
   of the squad list. The key prompt right of the screen centre is read instead:
   `Space TO JUMP` marks the battle bus (the falling prompts `ENTER FREE FALL` /
   `TO DEPLOY ...` also show on pregame launch pads, `TO JUMP` does not). By the bus
   every player has loaded in, so the tracker starts there. If the bus is never seen,
   it starts `bus_gate_timeout_sec` after the match loaded.
1. The tracker is armed only after OCR has read the target name in this match.
   If the target is still not read `target_absent_after_bus_sec` after the bus
   (own health bar visible), the target is not in this match and cannot join any
   more, so the bot leaves.
2. When the target is read, a pixel template of the name is saved.
3. A check counts as "missing" only when **both** checks fail:
   - OCR (up to 4 preprocessing variants merged, the last one inverted with high
     contrast) does not read the target, and
   - the saved name template is not found at its row, or at a row shifted by whole
     row steps (the list moves when someone above leaves).
   - the target's row is gone: when OCR reads the name cleanly, a pixel template of
     the portrait left of the name is saved (position relative to the name, in row
     heights). If the portrait is still found and no other name is read in that row,
     the row is still there (name greyed out, covered, or red because the target was
     eliminated) and the check does not count. An eliminated target (red name, reboot
     timer) counts as gone only when `leave_when_target_dead` is true.
4. A check counts only when another squad member is visible. Names that look like an
   OCR misread of the target are never used as such a reference.
5. With no other squad member visible (duo, or the list collapsed because the teammate
   is far away), the own health bar is the reference. A full-screen OCR then searches
   for the target name, for example in the screen-edge marker `< Name` that Fortnite
   shows instead of the list. A check counts only if the health bar is visible and the
   name is nowhere on screen. If the HUD is hidden (map open, spectating), nothing is
   counted.
6. The bot leaves after 5 counted checks in a row **and** at least 1.5 seconds
   (4 seconds when only the health bar was the reference). Any sighting of the target
   resets both.

Speed. In a match, while the target is visible, each check is only a screen grab and a
pixel template match (about 5–15 ms), repeated every 50 ms. OCR runs only when the
template does not match, plus every 3 seconds to refresh the templates. The squad list
OCR stops after the first variant that reads the target and every known teammate;
all variants run only when a name is missing. The leave menu
is polled every 50 ms, so ESC → hamburger → Return to lobby fires as soon as each step
is on screen. In tests the leave started about 1.6 s after the target's row
disappeared. Raise `missing_seconds_to_leave` for more safety, lower it for more speed.

Names are compared in a normalized form (lowercase, no accents, lookalike letters such
as `ø`, `ł` or Cyrillic `а` mapped to Latin, letters and digits only, and characters OCR
often swaps folded together: `y/v/u`, `0/o`, `1/l/i`, `5/s`) with fuzzy matching,
because OCR often mangles accented letters and the Fortnite font.

## Debug screenshots

With `debug_screenshots` on (default), each run writes to `debug/<date_time>/` (only the
newest `debug_keep_runs` run folders are kept, older ones are deleted at start): a PNG of
the game area plus a `.txt` with the OCR text and tracker scores, for:

- every state change and READY click,
- the target being armed,
- every counted "missing" check,
- `battle_bus`: bus prompt first read, which starts the watch,
- `ocr_miss_pixel_present`: OCR missed the target but the template still saw it (the
  case that caused false leaves before; max one per 5 s),
- `hud_hidden` (max one per 10 s),
- `target_elsewhere`: target found only by the full-screen OCR (max one per 10 s),
- `target_row_present` / `target_row_dead`: name not read, but the target's portrait
  row is still in the squad list (max one per 10 s),
- `click_recap_return`: Return to lobby clicked on the match recap screen,
- `click_error_continue`: CONTINUE clicked on an error dialog,
- `click_claim`: CLAIM / CLAIM ALL clicked on a reward screen,
- the last 15 in-match frames before a leave (`before_leave_histNN`) and every menu step.

Replay a run offline:

```powershell
.\.venv\Scripts\python.exe auto_queue.py --test debug\20261126_201300 --target Ivakaa
```

## Settings (`config.json`)

| Key | Default | Meaning |
|-----|---------|---------|
| `target_player` | – | Teammate to watch |
| `check_interval_sec` | 0.5 | Time between checks outside the fast in-match loop |
| `fast_check_interval_sec` | 0.05 | Time between checks in a match while watching the target |
| `ocr_refresh_sec` | 3.0 | OCR re-read interval while the target is visible |
| `missing_checks_to_leave` | 5 | Consecutive counted misses before leaving |
| `missing_seconds_to_leave` | 1.5 | Minimum time the target must be missing before leaving |
| `missing_seconds_hud_only` | 4.0 | Same, when only the own health bar is the reference (duo or collapsed list) |
| `bus_gate_timeout_sec` | 300 | Start watching this many seconds after the match loaded even if the battle bus was never seen |
| `target_absent_after_bus_sec` | 5 | Leave when the target is still not in the squad list this many seconds after the battle bus |
| `leave_when_target_dead` | true | Target eliminated (red name, reboot timer) but still in the match: `true` leaves, `false` stays until the target's row disappears (the target left) |
| `debug_screenshots` | true | Save debug screenshots into `debug/` |
| `debug_keep_runs` | 5 | Keep only the newest this many run folders in `debug/`; older ones are deleted at start (`0` = keep all) |
| `name_match_threshold` | 0.75 | Fuzzy name match score (0–1) |
| `ready_click_cooldown_sec` | 4.0 | Minimum time between READY clicks |
| `skip_press_cooldown_sec` | 1.5 | Minimum time between SPACE rounds on the placement screen |
| `move_window_to_origin` | true | Move the game window to the top-left corner of the screen (0, 0) when it is found |
| `auto_restart` | true | Kill and relaunch Fortnite when it crashes (see [Crash restart](#crash-restart)) |
| `restart_after_missing_sec` | 20 | Restart when the game window has been gone this long |
| `restart_after_hung_sec` | 30 | Restart when the game has not responded this long |
| `restart_max_per_30min` | 3 | Give up (and ring) after this many restarts in 30 minutes |
| `restart_window_timeout_sec` | 180 | Restart failed when no game window appears this long after the launch |
| `restart_lobby_timeout_sec` | 180 | Ring when the lobby is not reached this long after the window appeared |
| `alert_left_behind_count` | 2 | Ring when the party went into a match without the bot this many times in a row |
| `alert_target_absent_count` | 2 | Ring when the target was not in the bot's match this many times in a row |
| `alert_waiting_sec` | 180 | Ring when the lobby shows "Waiting for Players" this long (target not ready) |
| `alert_no_match_sec` | 480 | Ring after this much lobby time without a match |
| `alert_matchmaking_sec` | 300 | Ring when matchmaking runs this long |
| `alert_match_sec` | 2100 | Ring when one match lasts this long (the target does not leave) |
| `alert_stuck_sec` | 300 | Ring when the bot is on an unknown screen or loading this long |
| `alert_error_dialogs` | 3 | Ring after this many error dialogs ... |
| `alert_error_window_sec` | 600 | ... within this many seconds |
| `telegram_enabled` | false | Turn Telegram alerts on (see [Telegram alerts](#telegram-alerts)) |
| `telegram_api_id` | 0 | API id of the caller account, from https://my.telegram.org |
| `telegram_api_hash` | – | API hash of the caller account, from the same page |
| `telegram_phone` | – | Phone number of the caller account, for example `+36301234567`; asked at login when empty |
| `telegram_callee` | – | `@username` of the account that gets the message and the call |
| `telegram_ring_seconds` | 45 | Hang up an unanswered call after this many seconds |
| `summary_interval_sec` | 3600 | Send a [summary](#summary) message this often (`0` = off) |
| `relay_enabled` | true | Party invites between bots (see [Party invite relay](#party-invite-relay)); the room is the target name |
| `relay_server` | `https://ntfy.sh` | ntfy server that carries the room messages |
| `relay_max_age_sec` | 120 | Ignore room messages older than this (measured on the ntfy server clock) |
| `relay_secret` | "" | Shared secret, the same on every bot (empty = off): hides the room and signs every message |
| `relay_invite_retries` | 1 | Invite a member again this often after it replied "not accepted" |
| `play_tab_cooldown_sec` | 10 | Lobby without the party view: minimum time between PLAY tab clicks |
| `play_tab_after_leave_sec` | 15 | No PLAY tab click for this long after a match leave; READY is clicked directly |
| `auto_update` | true | Check GitHub for a new version while running |
| `auto_update_check_sec` | 15 | Time between update checks (minimum 5) |
| `relay_party_members` | [] | Last seen party members without the bot; updated by the party check |
| `relay_own_name` | – | Own name as read from the party list; updated by the party check |
| `relay_party_check_sec` | 60 | Minimum time between party checks before READY |
| `relay_invite_wait_sec` | 60 | No READY for this long after sending invites |
| `relay_accept_timeout_sec` | 20 | Look this long for a received invite in the Social panel |
| `relay_invite_pending_sec` | 300 | An invite received in a match waits this long for the lobby |

## Crash restart

With `auto_restart` on, the bot restarts Fortnite when one of these is true:

- the game window has been gone for `restart_after_missing_sec`,
- the crash reporter dialog is open (`CrashReportClient.exe` with a visible window;
  it also runs hidden next to a healthy game, which is ignored),
- the game window has not answered for `restart_after_hung_sec`.

Then it force-closes `CrashReportClient`, `FortniteClient-Win64-Shipping`
(and its `_EAC_EOS` part), `FortniteLauncher` and `FortniteBootstrapper`, and starts the
game through the Epic Games Launcher (`com.epicgames.launcher://apps/...?action=launch`).
The Epic Games Launcher must be logged in. Once the window is back, the normal loop
takes over and clicks READY in the lobby.

Telegram alerts (when set up): a **call** when the game crashed, when the restart failed
(no window in `restart_window_timeout_sec`, no lobby in `restart_lobby_timeout_sec`) and
when the bot gives up after `restart_max_per_30min` restarts in 30 minutes; a **message**
when the game is back in the lobby. After giving up, the bot tries again only once the
game is back in the lobby.

If the game is not running when the bot starts, it is launched after
`restart_after_missing_sec` (message only, no call). Closing Fortnite by hand also
counts as a crash: stop the bot first (F8), or set `auto_restart` to `false`.

## Telegram alerts

The bot can send a Telegram message with the reason and then ring a Telegram account.
This needs a **second Telegram account** (the *caller*), because an account cannot call
itself. The call has no sound: it only makes the phone ring, and the message explains why.
Alerts come from the [crash restart](#crash-restart) and the [watchdog](#watchdog).
Every call message has a screenshot of the game window.

### Summary

With Telegram on, the caller also sends a message (no call) every
`summary_interval_sec` seconds (default 1 hour) with what happened since the last one:

```
fn-auto-queue: last 60m (running 3h 05m)
PC: 4 matches, 4 leaves, 5 READY clicks, 1 error dialog
  time: match 64%, lobby 31%, other 5%
Phone: 4 matches, 3 leaves, 2 error dialogs
  time: match 58%, lobby 40%, other 2%
Alerts: 1
  - Mobile: could not leave the match (spectating).
```

A match counts once the battle bus is seen (PC) or on the first match screen after a
lobby (phone). Leaves, failed leaves, READY clicks, error dialogs, game restarts and
alerts (each call) are counted. `--mobile-only` sends a summary of the phone alone.

## Watchdog

The target runs in another Fortnite instance, so the bot cannot see it directly. The
watchdog infers problems on either side from what the bot sees and rings (message with
screenshot, then a call):

| Alert | When |
|-------|------|
| Left behind | The whole party was back in the lobby, then the lobby shows "party still in match" without the bot in it, `alert_left_behind_count` times in a row. Waiting after the bot was eliminated first does not count. |
| Target absent | The target was not in the bot's match after the battle bus, `alert_target_absent_count` times in a row |
| Target not ready | "Waiting for Players" for `alert_waiting_sec` |
| No match | `alert_no_match_sec` of lobby time without a match (time while the party is still in a match is not counted) |
| Matchmaking | Matchmaking for `alert_matchmaking_sec` |
| Long match | One match for `alert_match_sec`: the target does not leave, or the bot does not see it |
| Stuck | Unknown screen, plain lobby or loading for `alert_stuck_sec` (popups, logged out, update, maintenance) |
| Leave failed | "Return to lobby" was not found when leaving |
| Error dialogs | `alert_error_dialogs` error dialogs in `alert_error_window_sec` (network or Epic servers) |
| Script error | The script stopped with an unexpected error (F8 / Ctrl+C do not ring) |

Each alert fires once and can fire again only after the problem is gone; then a short
"back to normal" message is sent. Interruptions under 10 seconds (flickering detection)
do not reset the timers. The watchdog pauses while the game is being restarted.

Setup:

1. Log in to https://my.telegram.org with the caller account, open *API development
   tools* and create an app. Copy `api_id` and `api_hash`.
2. In `config.json` set `telegram_enabled` to `true`, fill in `telegram_api_id`,
   `telegram_api_hash`, `telegram_phone` (caller) and `telegram_callee` (`@username`
   of your own account).
3. Run the test once:

   ```powershell
   .\.venv\Scripts\python.exe auto_queue.py --telegram-test
   ```

   On the first run Telegram sends a login code to the caller account. Type it into the
   console (and the two-step verification password, if the account has one). The login
   is saved in `telegram.session`, so later starts need no input. You get a test
   message and a call.

`telegram.session` gives full access to the caller account. It is in `.gitignore`;
never share it. Delete it to log out.

## Party invite relay

Bots that run on different PCs can message each other through a shared **room**. The
party leader's bot invites the others from the friend list, then posts an `invite`
message to the room with the leader's name. The other bots find that name in their
friend list and join the party.

The messages go through [ntfy.sh](https://ntfy.sh), a free public pub/sub service. It
needs no account and no own server.

- The room is the **target name**: every bot that follows the same target is in the
  same room. Case, accents and symbols do not matter (`Ivakaa` = `ivakaa`).
- Without `relay_secret`, anyone who knows the target name can read and post in the
  room. Set the same `relay_secret` on every bot to close the room: the secret is
  mixed into the room name, and every message is signed (HMAC-SHA256). Messages
  without a valid signature are dropped. Bots with different secrets do not see
  each other.
- Message age is measured on the ntfy server clock, so a wrong clock on one PC does
  not drop fresh messages.
- Set `relay_enabled` to `false` to turn the relay off.

Message types:

| Type | Sent when | Effect on the other bots |
|------|-----------|--------------------------|
| `invite` | the bot sent party invites | the invited bots accept in the lobby |
| `invite_reply` | an invited bot accepted (or is already in the party), or could not accept | the inviting bot stops holding READY once every invite is answered; after a "not accepted" reply it invites that member again (`relay_invite_retries`) |
| `status` | the bot starts sitting out ("Are you still here?" answered NOT YET, or "Sitting Out" under its own name in the party list), starts a game restart, or is back (READY clicked, queueing, restart done) | logged in the console |

Test it on two PCs (or in two consoles) with the same target:

```powershell
.\.venv\Scripts\python.exe auto_queue.py --relay-test          # listen
.\.venv\Scripts\python.exe auto_queue.py --relay-test Tigi     # send an invite from "Tigi", then listen
```

### How the invites work

All steps use the Social panel (ESC, first tab). Names are found with OCR, so the
window must be 16:9 as for the rest of the bot.

**Party check (before READY).** With the relay on, the bot opens the Social panel
before it clicks READY (at most every `relay_party_check_sec`) and reads the
*Party members* list. The first row is the bot itself (`relay_own_name`); the other
names are saved in `relay_party_members`, so they survive a restart.

A smaller party than the saved one only adds names: a member who is missing for a
while (crashed, restarting) stays in the list. A party of the same size or bigger
replaces the list.

**F7: invite now.** Press F7 any time while the bot runs. It reads the party, then
invites every saved member who is not in it, and tells the room. Without saved
members it only logs a warning. The saved members are also shown at startup.

**Alone in the party.** When the list holds only the bot and earlier members are known,
the bot:

1. scrolls the Friends list until it finds a member, clicks the name and clicks
   **Invite to party** (the game then returns to the list by itself, no ESC needed),
2. repeats this for every member (members without the button, for example offline,
   are skipped),
3. closes the panel and posts `invite` with its own name and the invited names,
4. waits without READY until every invited bot replied (`invite_reply`), at most
   `relay_invite_wait_sec`, then checks the party again.

**Receiving an invite.** A bot whose name is in the message (or every bot when the
list is empty) opens the Social panel in the lobby, finds the sender's row under
*Invites* ("Invited you to their party!"), clicks it and clicks **Accept party invite**.
It looks for `relay_accept_timeout_sec`, because the game invite can arrive later
than the room message. An invite received during a match waits for the lobby (at most
`relay_invite_pending_sec`).

The receiver always accepts, whatever the party sizes are. It only skips the invite
when a fresh read of its party list shows the sender already in it.

The receiving console logs every decision (`will accept`, `already in the party`,
`not for this bot`, ...). In the lobby an ESC press is sometimes lost; the bot presses
ESC again until the Social panel shows. The Social tab is clicked only when the grey
tab bar of the panel is seen: without the panel, that spot is the V-bucks button of
the lobby top bar.

Check the panel parsing on a screenshot of the open Social panel:

```powershell
.\.venv\Scripts\python.exe auto_queue.py --test images\Social.png
```

Each decision saves a debug frame: `party_read`, `invite_click`, `invite_no_button`,
`invite_friend_missing`, `accept_click`, `accept_no_button`, `accept_missing`.

## Cloud phone (mobile Fortnite)

Optional, off by default. A second Fortnite account can run as mobile Fortnite on a
cloud phone (for example VMOS Cloud) shown in a browser tab. The mobile bot watches
that tab next to the PC bot.

- Turn it on with `"mobile_enabled": true` in `config.json`. It then runs in the
  same process as the PC bot.
- Or run it alone, without the PC game: `.\.venv\Scripts\python.exe auto_queue.py --mobile-only`.

Nothing is at a fixed position. The bot finds the browser window whose title holds
`mobile_window_title` (default `VMOS`, so keep the cloud phone tab active). Inside it,
it finds the phone stream as the large landscape rectangle with sharp straight borders.
Every position after that is relative to the stream. Keep the browser window visible
and not covered by other windows.

The mobile bot clicks with the real mouse. The PC bot and the mobile bot never send
input at the same time, and after a click on the phone the previous window (the PC
game) gets the focus back. F9 pauses the input of both.

What the mobile bot does (all from OCR text and shapes, no fixed positions):

- **Error dialogs** (problem / disconnected / failed / "We hit a roadblock" ...): taps
  RECONNECT, RETRY, TRY AGAIN, CONTINUE, OK or CLOSE. When OCR misses the CONTINUE label
  under "There was a problem" or "We hit a roadblock", the yellow button is found by
  colour. The Android "isn't responding" dialog gets WAIT.
  Repeated errors ring on Telegram like on the PC.
- **Ready**: mobile Fortnite readies up by itself, but sometimes it stops. When the
  READY button stays visible for `mobile_ready_delay_sec`, the bot taps it.
  "Are you still here?" is answered with READY. "GOT IT" notices are closed.
- **Sitting out**: logged. READY is tapped as soon as the lobby shows it again. When it
  lasts `mobile_alert_sitting_out_sec`, Telegram rings.
- **Spectating** (the `SPECTATING: <name>` banner top left, or the RETURN TO LOBBY /
  READY UP FOR NEXT MATCH buttons; the kill feed line "<name> is now spectating you"
  does not count), or still in a match `mobile_leave_after_pc_sec` after the PC bot left
  its match: taps the menu icon (three white bars, found by shape), then Return to lobby
  / Leave match, then confirms.
- Match recap (RETURN TO LOBBY), reward (CLAIM) and "tap to continue" screens.

Lobby detection uses the mobile lobby texts: `CHAT`, `EMOTE`, `BACK`, `PLAY` and the
mode panel (`BATTLE ROYALE`, `Squad`) with the READY / CANCEL button.

Mobile debug works like the PC debug screenshots, in its own folder
`debug/mobile/<run>/`:

- Every saved frame is a PNG of the phone stream plus a `.txt` file with the same name:
  the stream rectangle, the detection details and every OCR line with its position.
- Only the newest `mobile_debug_keep_runs` run folders (default 5) are kept; older ones
  are deleted when a new run starts.
- Frames are saved every `mobile_record_sec` seconds (`sample_*`), on every state change
  (`state_*`) and on every tap (`tap_*`). On an error dialog, a leave start and a failed
  leave, the last 15 frames before it are written too (`*_histNN`).
- At most `mobile_debug_max_files` frames (default 2000) are kept. When the limit is
  reached, the oldest frame is deleted for each new one.
- `mobile.log` holds every mobile log line as plain text. Over 5 MB it moves to
  `mobile.log.old` and a new file starts.

Test detection on saved stream frames:

```powershell
.\.venv\Scripts\python.exe auto_queue.py --test debug\mobile61201_001717 --mobile
```

| Setting | Default | Meaning |
|---------|---------|---------|
| `mobile_enabled` | `false` | Run the mobile bot next to the PC bot |
| `mobile_window_title` | `"VMOS"` | Part of the browser window title |
| `mobile_check_interval_sec` | `1.0` | Time between checks |
| `mobile_relocate_sec` | `30.0` | Find the stream in the browser window again this often |
| `mobile_record_sec` | `20.0` | Save a sample frame this often (`0` = off) |
| `mobile_actions` | `true` | `false` = only watch and record, never tap |
| `mobile_click_cooldown_sec` | `2.5` | Minimum time between two taps |
| `mobile_ready_delay_sec` | `15.0` | Tap READY only after the button stayed visible this long |
| `mobile_leave_spectating` | `true` | Leave the match when the phone spectates |
| `mobile_leave_after_pc_sec` | `45.0` | Leave when still in a match this long after the PC bot left (`0` = off) |
| `mobile_alert_sitting_out_sec` | `900.0` | Ring when sitting out this long (`0` = off) |
| `mobile_debug_screenshots` | `true` | Save mobile debug frames and `mobile.log` |
| `mobile_debug_max_files` | `2000` | Mobile frames kept; the oldest are deleted first |
| `mobile_debug_keep_runs` | `5` | Newest run folders kept in `debug/mobile/` (`0` = keep all) |

## Testing detection on screenshots

```powershell
.\.venv\Scripts\python.exe auto_queue.py --test images\Ingame.png --region 640,336,1280,720 --target Ivakaa
```

`--region x,y,w,h` is the game client area inside a full-desktop screenshot.
Leave it out if the screenshot contains only the game.

## Not handled yet

- Local player eliminated or match ended before the target leaves.
- Other lobby edge cases.

## Reference screenshots

Screenshots go in the `images/` folder. This folder is in `.gitignore` and is **not
committed**; it is local reference material only.
