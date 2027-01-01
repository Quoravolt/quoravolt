"""The server behind the shared Quoravolt bot. Users never run this; whoever owns the bot does.

    user's computer  <->  this server  <->  Telegram

It holds the bot's token, so that nobody else has to. Request text is passed
straight to Telegram and never stored or logged here. The user's own computer
still makes every decision: this server only carries "ok CODE" or "no CODE" back.

One process, one SQLite file. Put it behind something that provides HTTPS.

The file may be lost at any time, as on free hosting. Each connected computer
holds a signed pass that says who approves for it, so it is recognised again.
The time of a person's last /stop is kept in Telegram, in the description of
that command in their chat, so older passes stay dead.
"""
from __future__ import annotations

import argparse
import base64
import hashlib
import hmac
import json
import math
import os
import re
import secrets
import sqlite3
import sys
import threading
import time
import unicodedata
from collections import deque
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

from quoravolt.approvals import PENDING, REPLY, Request
from quoravolt.messenger import ChannelError, TemporaryChannelError, request_text
from quoravolt.relay import TOKEN
from quoravolt.telegram import Telegram

PAIR_SECONDS = 600       # An unfinished connection is forgotten after this.
KEEP_SECONDS = 3600      # Answered or expired requests, and answers nobody collected.
MAX_WAIT = 25            # Longest time one request may be held open.
MAX_WAITING = 1000       # Requests held open at once, for everyone together.
MAX_BODY = 16_384
STOPPED = re.compile(r"\[(\d{1,12})\]")
MAX_UNFINISHED = 5000
ASKS_PER_MINUTE = 60     # For each connected computer.
NEW_PER_10_MINUTES = 10  # For each internet address.

# The only other sentences a computer may send. Free text would let anyone send messages as the official bot.
NOTE = re.compile(r"(?:([0-9A-F]{4}) (?:approved\.|cancelled\. It will not run\.|expired\. It did not run\."
                  r"|was already (?:approved|cancelled|expired)\. Nothing changed\.)"
                  r"|There is nothing for you to approve with code [0-9A-F]{4}\.)")

SCHEMA = """
CREATE TABLE IF NOT EXISTS connections (
    id INTEGER PRIMARY KEY AUTOINCREMENT, token_hash TEXT NOT NULL UNIQUE, start_hash TEXT UNIQUE,
    state TEXT NOT NULL, user INTEGER, chat INTEGER, name TEXT, created_at REAL NOT NULL
);
CREATE INDEX IF NOT EXISTS connections_user ON connections(user, chat);
CREATE TABLE IF NOT EXISTS asks (
    id TEXT PRIMARY KEY, connection INTEGER NOT NULL, code TEXT NOT NULL, message_id INTEGER,
    expires_at REAL NOT NULL, answer TEXT
);
CREATE INDEX IF NOT EXISTS asks_connection ON asks(connection, code);
CREATE TABLE IF NOT EXISTS inbox (
    id INTEGER PRIMARY KEY AUTOINCREMENT, connection INTEGER NOT NULL, text TEXT NOT NULL, at REAL NOT NULL
);
CREATE INDEX IF NOT EXISTS inbox_connection ON inbox(connection, id);
"""


class Refused(Exception):
    def __init__(self, status: int, message: str, wait: float = 0):
        super().__init__(message)
        self.status, self.wait = status, wait


def _hash(secret: str) -> str:
    return hashlib.sha256(secret.encode()).hexdigest()


def _visible(text: str, keep: str = "") -> str:
    """Hidden and direction-changing characters could disguise what a message says."""
    return "".join(c if c in keep or unicodedata.category(c) not in ("Cc", "Cf", "Co", "Cs", "Cn", "Zl", "Zp") else "?" for c in text)


def _text(body: dict, key: str, limit: int) -> str:
    value = body.get(key)
    if not isinstance(value, str) or not value or len(value) > limit:
        raise Refused(400, f"Bad {key}")
    return value


def _seconds(body: dict, most: float) -> float:
    value = body.get("seconds")
    if isinstance(value, bool) or not isinstance(value, (int, float)) or not 0 <= value <= 1e9:
        raise Refused(400, "Bad seconds")
    return min(value, most)


class Relay:
    def __init__(self, telegram: Telegram, path: str, secret: str, clock=time.time):
        self.telegram, self.clock = telegram, clock
        self.key = hashlib.sha256(b"quoravolt pass:" + secret.encode()).digest()
        self.bot = telegram.call("getMe")["username"]
        self.changed = threading.Condition()  # Guards everything below. Never held while talking to Telegram.
        self.db = sqlite3.connect(path, check_same_thread=False, isolation_level=None)
        self.db.row_factory = sqlite3.Row
        self.db.execute("PRAGMA journal_mode=WAL")
        self.db.executescript(SCHEMA)
        self.recent: dict[str, deque] = {}
        self.waiting: dict[int, int] = {}
        self.stopped: dict[int, int] = {}
        self.heard_at = clock()
        self.stopping = False

    # --- for users' computers ---------------------------------------------------------------------

    def handle(self, path: str, token: str, body: dict, address: str, signed: str = "") -> dict:
        if not TOKEN.fullmatch(token):
            raise Refused(401, "Not connected")
        if path == "/v1/start":
            return self.start(token, address)
        actions = {"/v1/claimed": self.claimed, "/v1/confirm": self.confirm, "/v1/disconnect": self.disconnect,
                   "/v1/ask": self.ask, "/v1/note": self.note, "/v1/poll": self.poll}
        if path not in actions:
            raise Refused(404, "No such address")
        with self.changed:
            row = self.db.execute("SELECT * FROM connections WHERE token_hash=?", (_hash(token),)).fetchone()
        if row is None:
            row = self._restore(token, signed)
        if path in ("/v1/ask", "/v1/note", "/v1/poll") and row["state"] != "active":
            raise Refused(403, "This connection was not finished")
        return actions[path](row, body)

    def start(self, token: str, address: str) -> dict:
        """Begin connecting a computer. The link works once, for whoever opens it first."""
        code = secrets.token_urlsafe(24)
        with self.changed:
            self._limit(f"new:{address}", NEW_PER_10_MINUTES, 600)
            self._sweep()
            if self.db.execute("SELECT COUNT(*) FROM connections WHERE state!='active'").fetchone()[0] >= MAX_UNFINISHED:
                raise Refused(429, "Too many people are connecting right now", 60)
            try:
                self.db.execute("INSERT INTO connections (token_hash, start_hash, state, created_at) VALUES (?,?,'new',?)",
                                (_hash(token), _hash(code), self.clock()))
            except sqlite3.IntegrityError:
                raise Refused(409, "Already started") from None
        return {"link": f"https://t.me/{self.bot}?start={code}"}

    def claimed(self, row, body: dict) -> dict:
        """Wait for someone to open the link. The person at the computer then checks the name."""
        def look():
            return self._still_here(row["id"])["name"]
        return {"name": self._wait(row["id"], look, _seconds(body, MAX_WAIT))}

    def confirm(self, row, body: dict) -> dict:
        with self.changed:
            state = self._still_here(row["id"])["state"]
            if state == "new":
                raise Refused(409, "Nobody has opened the link yet")
            # The name was only needed for the question at the computer.
            self.db.execute("UPDATE connections SET state='active', name=NULL WHERE id=?", (row["id"],))
        if state == "claimed":
            self._try("sendMessage", self._message(
                row["chat"], "Connected. Quoravolt will ask you here before risky actions run.\n\nSend /stop to disconnect."))
        return {"pass": self._sign(row)}

    def _sign(self, row) -> str:
        said = json.dumps([row["token_hash"], row["user"], row["chat"], self.clock()]).encode()
        return ".".join(base64.urlsafe_b64encode(part).decode() for part in (said, hmac.digest(self.key, said, "sha256")))

    def _restore(self, token: str, signed: str):
        """Recognise a computer this server has forgotten, unless its person has sent /stop since."""
        try:
            said, signature = (base64.urlsafe_b64decode(part) for part in signed.split("."))
            if not hmac.compare_digest(signature, hmac.digest(self.key, said, "sha256")):
                raise ValueError
            token_hash, user, chat, signed_at = json.loads(said)
        except ValueError:
            raise Refused(401, "Not connected") from None
        if token_hash != _hash(token):
            raise Refused(401, "Not connected")
        try:
            commands = self.telegram.call("getMyCommands", {"scope": {"type": "chat", "chat_id": chat}})
        except ChannelError as error:  # Not knowing is not a yes.
            raise Refused(503, "Telegram is busy", getattr(error, "wait", 5)) from None
        stopped = [int(found[1]) for command in commands if (found := STOPPED.search(command["description"]))]
        with self.changed:
            if max([self.stopped.get(chat, 0), *stopped]) >= signed_at:
                raise Refused(401, "Not connected")
            self.db.execute("INSERT OR IGNORE INTO connections (token_hash, state, user, chat, created_at) VALUES (?,'active',?,?,?)",
                            (token_hash, user, chat, self.clock()))
            return self.db.execute("SELECT * FROM connections WHERE token_hash=?", (token_hash,)).fetchone()

    def disconnect(self, row, body: dict) -> dict:
        with self.changed:
            self._forget(row["id"])
        return {}

    def ask(self, row, body: dict) -> dict:
        """Show a request with buttons. Asking again with the same code never makes a second request."""
        code, reason, summary = _text(body, "code", 4), _text(body, "reason", 1000), _text(body, "summary", 1700)
        seconds = max(1, _seconds(body, 3600))
        window = body.get("window", 0)  # Older versions do not send it.
        if isinstance(window, bool) or not isinstance(window, (int, float)) or not 0 <= window <= 3600:
            raise Refused(400, "Bad window")
        if not re.fullmatch(r"[0-9A-F]{4}", code):
            raise Refused(400, "Bad code")
        with self.changed:
            self._still_here(row["id"])
            self._limit(f"ask:{row['id']}", ASKS_PER_MINUTE, 60)
            now = self.clock()
            known = self.db.execute("SELECT * FROM asks WHERE connection=? AND code=? AND expires_at>?", (row["id"], code, now)).fetchone()
            if known and (known["message_id"] or known["answer"]):
                return {}
            ask = known["id"] if known else secrets.token_urlsafe(16)
            if not known:  # Saved first, so even an instant tap finds it.
                self.db.execute("INSERT INTO asks VALUES (?,?,?,NULL,?,NULL)", (ask, row["id"], code, now + seconds))
        # The layout is written here, not by the computer, so the bot cannot be made to say something else.
        text = request_text(Request("", code, _visible(summary, "\n"), _visible(reason)[:300], "", "", PENDING, 0, seconds, window),
                            "You can also use the buttons.")
        buttons = [[{"text": "Approve", "callback_data": f"ok:{ask}"}, {"text": "Deny", "callback_data": f"no:{ask}"}]]
        try:
            sent = self.telegram.call("sendMessage", self._message(row["chat"], text, reply_markup={"inline_keyboard": buttons}))
        except TemporaryChannelError as error:
            raise Refused(503, "Telegram is busy", error.wait) from None  # The computer tries again.
        except ChannelError:
            with self.changed:
                self.db.execute("DELETE FROM asks WHERE id=?", (ask,))
            raise Refused(422, "Telegram could not deliver the message. Is the bot blocked?") from None
        with self.changed:
            self.db.execute("UPDATE asks SET message_id=? WHERE id=?", (sent["message_id"], ask))
            saved = self.db.execute("SELECT answer FROM asks WHERE id=?", (ask,)).fetchone()
        if saved and saved["answer"]:  # Answered before Telegram told us which message it was.
            self._remove_buttons(row["chat"], sent["message_id"])
        return {}

    def note(self, row, body: dict) -> dict:
        text = _text(body, "text", 200)
        match = NOTE.fullmatch(text)
        if not match:
            raise Refused(400, "Bad text")
        with self.changed:
            self._limit(f"note:{row['id']}", ASKS_PER_MINUTE * 2, 60)
            ask = self.db.execute("SELECT * FROM asks WHERE connection=? AND code=? ORDER BY expires_at DESC", (row["id"], match[1])).fetchone()
        if ask and " expired." in text:
            self._remove_buttons(row["chat"], ask["message_id"])
        self._try("sendMessage", self._message(row["chat"], text))
        return {}

    def poll(self, row, body: dict) -> dict:
        """Wait for answers. Each stays here until a later `after` confirms it arrived."""
        after = body.get("after")
        if isinstance(after, bool) or not isinstance(after, int) or not 0 <= after < 2**62:
            raise Refused(400, "Bad after")
        with self.changed:
            self.db.execute("DELETE FROM inbox WHERE connection=? AND id<=?", (row["id"], after))

        def look():
            self._still_here(row["id"])
            return self.db.execute("SELECT id, text FROM inbox WHERE connection=? AND id>? ORDER BY id LIMIT 50", (row["id"], after)).fetchall()
        return {"answers": [dict(answer) for answer in self._wait(row["id"], look, _seconds(body, MAX_WAIT)) or []]}

    # --- shared by the above, with the lock held ---------------------------------------------------

    def _wait(self, connection: int, look, seconds: float):
        with self.changed:
            if self.waiting.get(connection, 0) >= 3 or sum(self.waiting.values()) >= MAX_WAITING:
                raise Refused(429, "Too many requests are waiting", 5)
            self.waiting[connection] = self.waiting.get(connection, 0) + 1
            try:
                deadline = time.monotonic() + seconds
                while not (found := look()) and not self.stopping and (left := deadline - time.monotonic()) > 0:
                    self.changed.wait(left)
                return found
            finally:
                self.waiting[connection] -= 1
                if not self.waiting[connection]:
                    del self.waiting[connection]

    def _still_here(self, connection: int):
        row = self.db.execute("SELECT * FROM connections WHERE id=?", (connection,)).fetchone()
        if row is None:
            raise Refused(401, "Not connected")
        return row

    def _limit(self, key: str, most: int, seconds: float) -> None:
        now, times = self.clock(), self.recent.setdefault(key, deque())
        while times and times[0] <= now - seconds:
            times.popleft()
        if len(times) >= most:
            raise Refused(429, "Too many requests. Try again later", times[0] + seconds - now)
        times.append(now)

    def _forget(self, connection: int) -> None:
        for table, column in (("connections", "id"), ("asks", "connection"), ("inbox", "connection")):
            self.db.execute(f"DELETE FROM {table} WHERE {column}=?", (connection,))
        self.changed.notify_all()

    def _sweep(self) -> None:
        now = self.clock()
        self.db.execute("DELETE FROM connections WHERE state!='active' AND created_at<=?", (now - PAIR_SECONDS,))
        self.db.execute("DELETE FROM asks WHERE expires_at<=?", (now - KEEP_SECONDS,))
        self.db.execute("DELETE FROM inbox WHERE at<=?", (now - KEEP_SECONDS,))
        self.recent = {key: times for key, times in self.recent.items() if times and times[-1] > now - 600}

    # --- for Telegram -----------------------------------------------------------------------------

    def listen(self) -> None:
        """Read what people tap and type, until stopped."""
        position = 0
        while not self.stopping:
            try:
                updates = self.telegram.call("getUpdates", {"offset": position, "timeout": MAX_WAIT,
                                                            "allowed_updates": ["message", "callback_query"]}, MAX_WAIT + 10)
            except ChannelError as error:
                print(f"Telegram: {error}", file=sys.stderr, flush=True)
                time.sleep(max(1, error.wait) if isinstance(error, TemporaryChannelError) else 30)
                continue
            self.heard_at = self.clock()
            for update in updates:
                position = max(position, update["update_id"] + 1)
                try:
                    self.update(update)
                except Exception as error:  # One strange message must not stop everyone's approvals.
                    print(f"Skipped an update ({type(error).__name__})", file=sys.stderr, flush=True)
            with self.changed:
                self._sweep()

    def update(self, update: dict) -> None:
        if tap := update.get("callback_query"):
            word, _, ask = str(tap.get("data") or "").partition(":")
            chat = ((tap.get("message") or {}).get("chat") or {}).get("id")
            said = self._answer(word, tap["from"]["id"], chat, ask=ask) if word in ("ok", "no") else ""
            self._try("answerCallbackQuery", {"callback_query_id": tap["id"], "text": said or "Sent to your computer"})
            return
        message = update.get("message") or {}
        sender, chat, text = message.get("from") or {}, message.get("chat") or {}, message.get("text")
        # A forwarded message holds someone else's words, so it never counts.
        if not text or chat.get("type") != "private" or "id" not in sender or "forward_origin" in message or "via_bot" in message:
            return
        said = None
        if text.split()[:1] == ["/start"]:
            said = self._open_link(text.removeprefix("/start").strip(), sender, chat["id"])
        elif text.strip().lower() == "/stop":
            said = self._stop(sender["id"], chat["id"])
        elif reply := REPLY.fullmatch(text):
            said = self._answer(reply[1].lower(), sender["id"], chat["id"], code=reply[2].upper())
        if said:
            self._try("sendMessage", self._message(chat["id"], said))

    def _open_link(self, code: str, sender: dict, chat: int) -> str:
        if not code:
            return "To connect a computer, run this on it:\n\nquoravolt init"
        name = " ".join(filter(None, (sender.get("first_name"), sender.get("last_name")))) or "unknown"
        if sender.get("username"):
            name += f" (@{sender['username']})"
        with self.changed:
            opened = self.db.execute(
                "UPDATE connections SET state='claimed', start_hash=NULL, user=?, chat=?, name=? WHERE start_hash=? AND state='new' AND created_at>?",
                (sender["id"], chat, name[:200], _hash(code), self.clock() - PAIR_SECONDS)).rowcount
            self.changed.notify_all()
        if not opened:
            return "This link was already used or is too old. Run quoravolt init again to get a new one."
        return ("Almost done. Go back to your computer and confirm your name there.\n\n"
                "If you did not run quoravolt init yourself, send /stop now.")

    def _stop(self, user: int, chat: int) -> str:
        now = math.ceil(self.clock())
        with self.changed:
            self.stopped[chat] = now
            rows = self.db.execute("SELECT id FROM connections WHERE user=? AND chat=?", (user, chat)).fetchall()
            for row in rows:
                self._forget(row["id"])
        try:
            self.telegram.call("setMyCommands", {"scope": {"type": "chat", "chat_id": chat}, "commands": [
                {"command": "stop", "description": f"Disconnect every computer. Last used: [{now}]"}]})
        except ChannelError:
            return "Disconnected for now, but this could not be saved. Please send /stop again in a minute, or block this bot."
        return "Disconnected. Actions that need approval will not run until you run quoravolt init again."

    def _answer(self, word: str, user: int, chat: int | None, *, ask: str = "", code: str = "") -> str:
        """Pass one answer to the computer that asked. Returns what to tell the person, if anything."""
        with self.changed:
            rows = self.db.execute(
                "SELECT a.* FROM asks a JOIN connections c ON c.id=a.connection WHERE c.state='active' AND c.user=? AND c.chat=? "
                f"AND a.{'id' if ask else 'code'}=? ORDER BY a.expires_at DESC", (user, chat, ask or code)).fetchall()
            now = self.clock()
            waiting = [row for row in rows if not row["answer"] and row["expires_at"] > now]
            if len(waiting) > 1:
                return f"Two of your computers are using code {code}. Please use the buttons instead."
            if not waiting:
                if not rows:
                    return "There is nothing waiting for this answer."
                return f"{rows[0]['code']} was already answered." if rows[0]["answer"] else f"{rows[0]['code']} expired. It did not run."
            row = waiting[0]
            self.db.execute("BEGIN")
            try:
                self.db.execute("UPDATE asks SET answer=? WHERE id=?", (word, row["id"]))
                # Numbered by time, because computers remember the last number even when this file is lost.
                last = self.db.execute("SELECT COALESCE(MAX(id), 0) FROM inbox").fetchone()[0]
                self.db.execute("INSERT INTO inbox VALUES (?,?,?,?)", (max(last + 1, int(now * 1000)), row["connection"], f"{word} {row['code']}", now))
                self.db.execute("COMMIT")
            except BaseException:
                self.db.execute("ROLLBACK")
                raise
            self.changed.notify_all()
        self._remove_buttons(chat, row["message_id"])
        return ""

    @staticmethod
    def _message(chat: int, text: str, **more) -> dict:
        # Plain text and no previews, as in quoravolt.telegram.
        return {"chat_id": chat, "text": text, "link_preview_options": {"is_disabled": True}, **more}

    def _remove_buttons(self, chat: int, message_id: int | None) -> None:
        if message_id:
            self._try("editMessageReplyMarkup", {"chat_id": chat, "message_id": message_id, "reply_markup": {"inline_keyboard": []}})

    def _try(self, method: str, params: dict) -> None:
        try:
            self.telegram.call(method, params)
        except ChannelError:
            pass  # A courtesy. Nothing depends on it.


class Server(ThreadingHTTPServer):
    daemon_threads = True
    request_queue_size = 128

    def __init__(self, relay: Relay, address: tuple[str, int], proxies: int = 0):
        self.relay, self.proxies = relay, proxies
        super().__init__(address, Handler)

    def handle_error(self, request, client_address) -> None:
        print(f"Request failed ({type(sys.exception()).__name__})", file=sys.stderr, flush=True)


class Handler(BaseHTTPRequestHandler):
    server: Server
    timeout = 15  # For a caller that connects and then sends nothing.

    def do_GET(self) -> None:
        if self.path == "/address":  # For checking --proxies: this should be the caller's own public address.
            return self._send(200, {"address": self._address(), "chain": self._forwarded()[-8:]})
        relay = self.server.relay
        healthy = relay.clock() - relay.heard_at < 120
        self._send(200 if self.path == "/health" and healthy else 503 if self.path == "/health" else 404, {"ok": healthy})

    do_HEAD = do_GET  # Uptime monitors ask this way. The same answer, without the body.

    def do_POST(self) -> None:
        try:
            length = self.headers.get("Content-Length") or ""
            if not re.fullmatch(r"[0-9]{1,9}", length):
                raise Refused(400, "Bad request")
            if int(length) > MAX_BODY:
                raise Refused(413, "Too large")
            try:
                body = json.loads(self.rfile.read(int(length)))
            except (ValueError, RecursionError):
                raise Refused(400, "Bad request") from None
            if not isinstance(body, dict):
                raise Refused(400, "Bad request")
            token = (self.headers.get("Authorization") or "").removeprefix("Bearer ")
            answer = self.server.relay.handle(self.path, token, body, self._address(),
                                              self.headers.get("X-Quoravolt-Pass") or "")
        except Refused as error:
            return self._send(error.status, {"error": str(error)}, error.wait)
        except sqlite3.Error:
            return self._send(503, {"error": "The server is busy"}, 5)
        self._send(200, answer)

    def _forwarded(self) -> list[str]:
        return [part.strip() for line in self.headers.get_all("X-Forwarded-For", []) for part in line.split(",")]

    def _address(self) -> str:
        """Who is calling. Each trusted proxy adds one address at the end; anything before those could be made up."""
        forwarded, proxies = self._forwarded(), self.server.proxies
        return forwarded[-proxies] if 0 < proxies <= len(forwarded) else self.client_address[0]

    def _send(self, status: int, answer: dict, wait: float = 0) -> None:
        data = json.dumps(answer).encode()
        try:
            self.send_response(status)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(data)))
            if wait:
                self.send_header("Retry-After", str(int(wait) + 1))
            self.end_headers()
            if self.command != "HEAD":
                self.wfile.write(data)
        except OSError:
            pass  # They hung up. An unread answer stays in the inbox.

    def log_message(self, *args) -> None:
        pass  # No record of who called.


def main() -> int:
    parser = argparse.ArgumentParser(description="Run the server behind the shared Quoravolt bot.")
    parser.add_argument("--db", default="relay.db", help="where to keep working notes. Losing this file is safe")
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=int(os.environ.get("PORT") or 8080))
    parser.add_argument("--proxies", type=int, default=0, help="how many trusted proxies in front add to X-Forwarded-For")
    options = parser.parse_args()
    token = os.environ.get("QUORAVOLT_BOT_TOKEN", "")
    if not token:
        parser.error("set QUORAVOLT_BOT_TOKEN to the bot's token")
    os.umask(0o077)  # The file says who uses the bot, so only this account may read it.
    try:
        relay = Relay(Telegram(token), options.db, token)
    except ChannelError as error:
        print(f"Error: {error}", file=sys.stderr)
        return 1
    threading.Thread(target=relay.listen, daemon=True).start()
    print(f"@{relay.bot} is ready on http://{options.host}:{options.port}", flush=True)
    try:
        Server(relay, (options.host, options.port), options.proxies).serve_forever()
    except KeyboardInterrupt:
        pass
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
