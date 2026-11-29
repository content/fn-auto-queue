"""Room relay: bots in the same room exchange short messages through ntfy.sh.

ntfy.sh is a free, public pub/sub service: a POST to https://ntfy.sh/<topic>
publishes a message, and a streaming GET on /<topic>/json delivers every new
message on that topic. No account, no key and no own server is needed.

The room is the target player's name: every bot that follows the same target
is in the same room. The name is normalized (case, accents and symbols do not
matter) and hashed into the topic name, so it never appears in the URL.
Anyone who knows the target name can read and send in the room.

Messages are JSON objects. Every message carries:
    v       protocol version (1)
    type    message kind, e.g. "invite"
    sender  random ID of the sending bot; a bot ignores its own messages
    ts      unix time of sending; messages older than `max_age` are dropped

"invite" also carries:
    from    in-game name of the party leader who sent the party invites
    to      in-game names that were invited (empty list = everyone in the room)
    size    party size of the sender (0 = unknown)

The listener runs in a background thread and reconnects on errors. Received
messages wait in a queue until the bot loop takes them with `poll()`.
"""

from __future__ import annotations

import hashlib
import json
import queue
import secrets
import socket
import ssl
import threading
import time
import urllib.parse
import urllib.request

from .ocr import normalize
from .ui import log

PROTOCOL_VERSION = 1
TOPIC_PREFIX = "fnq-"
USER_AGENT = "fn-auto-queue-relay"
READ_TIMEOUT_SEC = 90  # ntfy sends a keepalive event every ~45 s
RETRY_MIN_SEC = 2.0
RETRY_MAX_SEC = 60.0


def _ssl_context() -> ssl.SSLContext:
    """TLS context trusting only the Windows root store.

    The default context also loads the Windows intermediate ("CA") store. An
    expired cross-signed certificate there makes Python's OpenSSL build an
    expired chain for Let's Encrypt sites like ntfy.sh ("certificate has
    expired"), while browsers and curl build the valid one."""
    if not hasattr(ssl, "enum_certificates"):  # not Windows
        return ssl.create_default_context()
    ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
    server_auth = "1.3.6.1.5.5.7.3.1"
    for cert, encoding, trust in ssl.enum_certificates("ROOT"):
        if encoding == "x509_asn" and (trust is True or server_auth in trust):
            try:
                ctx.load_verify_locations(cadata=cert)
            except ssl.SSLError:
                pass
    return ctx


def room_topic(room: str) -> str:
    """ntfy topic for a room: [A-Za-z0-9_-], at most 64 characters. The room
    is normalized first, so "Ivakaa" and "ivakaa " share one topic."""
    key = normalize(room) or room.strip()
    return TOPIC_PREFIX + hashlib.sha256(key.encode("utf-8")).hexdigest()[:32]


class Relay:
    def __init__(self, server: str, room: str, max_age_sec: float = 120.0) -> None:
        self.server = server.rstrip("/")
        self.room = room
        self.topic = room_topic(room)
        self.max_age = max_age_sec
        self.sender = secrets.token_hex(6)  # this bot, for skipping own messages
        self._inbox: queue.Queue[dict] = queue.Queue()
        self._stop = threading.Event()
        self._since = str(int(time.time()))  # on reconnect: resume after the last seen message
        self._resp = None
        self._ssl = _ssl_context()
        self._thread = threading.Thread(target=self._listen, name="relay", daemon=True)

    # -- lifecycle --------------------------------------------------------
    def start(self) -> None:
        self._thread.start()

    def stop(self) -> None:
        self._stop.set()
        # Unblock the reading thread. close() would wait for the lock the
        # blocked read holds, so shut the socket down instead.
        sock = getattr(getattr(getattr(self._resp, "fp", None), "raw", None), "_sock", None)
        if sock is not None:
            try:
                sock.shutdown(socket.SHUT_RDWR)
            except OSError:
                pass
        self._thread.join(timeout=3)

    # -- sending ----------------------------------------------------------
    def send(self, type_: str, **fields) -> bool:
        """Publish one message to the room. Blocks for one HTTP request
        (a few hundred ms). Returns False on failure."""
        msg = {"v": PROTOCOL_VERSION, "type": type_, "sender": self.sender,
               "ts": round(time.time(), 3), **fields}
        req = urllib.request.Request(
            f"{self.server}/{self.topic}",
            data=json.dumps(msg, ensure_ascii=False).encode("utf-8"),
            headers={"User-Agent": USER_AGENT, "Content-Type": "application/json"},
            method="POST")
        try:
            with urllib.request.urlopen(req, timeout=10, context=self._ssl) as resp:
                resp.read()
            return True
        except Exception as e:
            log(f"Relay: sending '{type_}' failed ({e!r}).", "warn")
            return False

    def send_invite(self, from_name: str, to: list[str] | None = None, size: int = 0) -> bool:
        """Tell the room that `from_name` (party of `size`, 0 = unknown) sent
        party invites to `to`."""
        return self.send("invite", **{"from": from_name, "to": list(to or []), "size": size})

    # -- receiving --------------------------------------------------------
    def poll(self) -> list[dict]:
        """All messages received since the last call (non-blocking)."""
        out = []
        while True:
            try:
                out.append(self._inbox.get_nowait())
            except queue.Empty:
                return out

    def _listen(self) -> None:
        delay = RETRY_MIN_SEC
        first = True
        while not self._stop.is_set():
            url = (f"{self.server}/{self.topic}/json?"
                   + urllib.parse.urlencode({"since": self._since}))
            req = urllib.request.Request(url, headers={"User-Agent": USER_AGENT})
            try:
                with urllib.request.urlopen(req, timeout=READ_TIMEOUT_SEC,
                                            context=self._ssl) as resp:
                    self._resp = resp
                    if first:
                        log(f"Relay: connected to room [bold]{self.room}[/].", "ok")
                        first = False
                    delay = RETRY_MIN_SEC
                    for raw in resp:
                        if self._stop.is_set():
                            return
                        self._handle_line(raw)
            except Exception as e:
                if self._stop.is_set():
                    return
                log(f"Relay: connection lost ({e!r}), retrying in {delay:g} s.", "warn")
            finally:
                self._resp = None
            if self._stop.wait(delay):
                return
            delay = min(delay * 2, RETRY_MAX_SEC)

    def _handle_line(self, raw: bytes) -> None:
        try:
            event = json.loads(raw)
        except ValueError:
            return
        if event.get("event") != "message":
            return  # "open" / "keepalive"
        if event.get("id"):
            self._since = event["id"]
        try:
            msg = json.loads(event.get("message", ""))
        except ValueError:
            return  # not from this bot
        if not isinstance(msg, dict) or msg.get("v") != PROTOCOL_VERSION:
            return
        if msg.get("sender") == self.sender:
            return
        age = time.time() - float(msg.get("ts", 0))
        if age > self.max_age:
            log(f"Relay: dropped old '{msg.get('type')}' message ({age:.0f} s).", "info")
            return
        self._inbox.put(msg)


def make_relay(cfg: dict, room: str) -> Relay | None:
    """Return a started relay for `room` (the target name), or None when the
    relay is off or no room is set."""
    if not cfg.get("relay_enabled", True) or not room.strip():
        return None
    relay = Relay(str(cfg.get("relay_server", "https://ntfy.sh")), room,
                  float(cfg.get("relay_max_age_sec", 120.0)))
    relay.start()
    return relay
