"""Telegram alerts: a message with the reason, then a ringing voice call.

A second Telegram account (the *caller*) is logged in with Telethon and calls
the owner's account (the *callee*). The call carries no audio: it only makes
the phone ring, so the reason goes out as a chat message first. An unanswered
call is hung up after `ring_seconds`.

The client runs on its own asyncio loop in a background thread, so `ring()`
returns at once and the bot loop is never blocked.
"""

from __future__ import annotations

import asyncio
import hashlib
import io
import secrets
import threading
from concurrent.futures import Future
from pathlib import Path

from PIL import Image
from telethon import TelegramClient, functions, types

from .ui import log

# What the caller announces it can speak. Telegram only checks that the
# ranges overlap with the callee's app; no call is ever connected.
CALL_PROTOCOL = dict(min_layer=65, max_layer=92, library_versions=["2.4.4"],
                     udp_p2p=True, udp_reflector=True)


class TelegramCaller:
    def __init__(self, api_id: int, api_hash: str, phone: str, callee: str,
                 ring_seconds: float, session_path: Path) -> None:
        self.api_id = api_id
        self.api_hash = api_hash
        self.phone = phone
        self.callee = callee
        self.ring_seconds = ring_seconds
        self.session_path = session_path
        self._client: TelegramClient | None = None
        self._peer = None
        self._ringing = False
        self._loop = asyncio.new_event_loop()
        self._thread = threading.Thread(target=self._loop.run_forever, name="telegram", daemon=True)

    # -- lifecycle --------------------------------------------------------
    def start(self) -> None:
        """Connect and log in. Blocks; on the first run it asks in the console
        for the login code (and the 2FA password, if set). The session is saved
        next to the script, so later starts need no input."""
        self._thread.start()
        self._run(self._start()).result()

    def stop(self) -> None:
        if self._client:
            try:
                self._run(self._client.disconnect()).result(timeout=5)
            except Exception:
                pass
        self._loop.call_soon_threadsafe(self._loop.stop)

    # -- alerts -----------------------------------------------------------
    def ring(self, reason: str, image: Image.Image | None = None) -> Future:
        """Send `reason` as a message (with `image` as a photo, if given),
        then ring the callee. Non-blocking. While a call is still ringing,
        only the message is sent."""
        fut = self._run(self._ring(reason, image))
        fut.add_done_callback(self._report)
        return fut

    def message(self, text: str) -> Future:
        """Send a message only, without ringing. Non-blocking."""
        fut = self._run(self._client.send_message(self._peer, text))
        fut.add_done_callback(self._report)
        return fut

    # -- internals --------------------------------------------------------
    def _run(self, coro) -> Future:
        return asyncio.run_coroutine_threadsafe(coro, self._loop)

    @staticmethod
    def _report(fut: Future) -> None:
        if fut.cancelled():
            return
        if (e := fut.exception()) is not None:
            log(f"Telegram alert failed: {e!r}", "warn")

    async def _start(self) -> None:
        self._client = TelegramClient(str(self.session_path), self.api_id, self.api_hash)
        if self.phone:
            await self._client.start(phone=self.phone)
        else:
            await self._client.start()
        me = await self._client.get_me()
        self._peer = await self._client.get_input_entity(self.callee)
        log(f"Telegram: logged in as [bold]{me.first_name}[/], alerts go to {self.callee}.", "ok")

    async def _send(self, text: str, image: Image.Image | None) -> None:
        if image is None:
            await self._client.send_message(self._peer, text)
            return
        buf = io.BytesIO()
        image.convert("RGB").save(buf, "JPEG", quality=85)
        buf.seek(0)
        buf.name = "screenshot.jpg"
        await self._client.send_file(self._peer, buf, caption=text[:1000])

    async def _ring(self, reason: str, image: Image.Image | None) -> None:
        try:
            await self._send(reason, image)
        except Exception as e:
            log(f"Telegram message failed ({e!r}), ringing anyway.", "warn")
        if self._ringing:
            return
        self._ringing = True
        try:
            call = await self._request_call()
            log(f"Telegram: calling {self.callee} ({reason})", "alert")
            await asyncio.sleep(self.ring_seconds)
            try:
                await self._client(functions.phone.DiscardCallRequest(
                    peer=types.InputPhoneCall(id=call.id, access_hash=call.access_hash),
                    duration=0, reason=types.PhoneCallDiscardReasonMissed(), connection_id=0))
            except Exception:
                pass  # already answered, declined or timed out on Telegram's side
        finally:
            self._ringing = False

    async def _request_call(self):
        # Diffie-Hellman first half: Telegram wants the hash of g^a mod p. The
        # exchange is never finished, which is fine since nobody talks.
        dh = await self._client(functions.messages.GetDhConfigRequest(version=0, random_length=256))
        if not isinstance(dh, types.messages.DhConfig):
            raise RuntimeError("Telegram sent no DH config")
        p = int.from_bytes(dh.p, "big")
        a = int.from_bytes(secrets.token_bytes(256), "big")
        g_a = pow(dh.g, a, p).to_bytes(256, "big")
        res = await self._client(functions.phone.RequestCallRequest(
            user_id=self._peer,
            random_id=secrets.randbits(31),
            g_a_hash=hashlib.sha256(g_a).digest(),
            protocol=types.PhoneCallProtocol(**CALL_PROTOCOL),
        ))
        call = res.phone_call
        if not hasattr(call, "access_hash"):
            raise RuntimeError(f"Telegram refused the call ({type(call).__name__})")
        return call


def make_caller(cfg: dict, session_path: Path) -> TelegramCaller | None:
    """Return a started caller, or None when Telegram is off or fails to start."""
    if not cfg.get("telegram_enabled"):
        return None
    missing = [k for k in ("telegram_api_id", "telegram_api_hash", "telegram_callee") if not cfg.get(k)]
    if missing:
        log(f"Telegram is on but {', '.join(missing)} is not set in config.json; alerts are off.", "warn")
        return None
    caller = TelegramCaller(int(cfg["telegram_api_id"]), str(cfg["telegram_api_hash"]),
                            str(cfg.get("telegram_phone", "")), str(cfg["telegram_callee"]),
                            float(cfg.get("telegram_ring_seconds", 45)), session_path)
    try:
        caller.start()
    except Exception as e:
        log(f"Telegram login failed ({e!r}); alerts are off.", "warn")
        caller.stop()
        return None
    return caller
