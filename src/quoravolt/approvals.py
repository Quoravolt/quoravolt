"""The approval queue: one SQLite file shared by every Quoravolt process.

    pending -> approved -> running -> succeeded
       |          |           `-----> uncertain   (outcome unknown: never retried)
       |          `-----------------> expired     (approved, but not started in time)
       |----------------------------> cancelled   (a person said no)
       `----------------------------> expired     (nobody replied)

Every change of state is one conditional UPDATE inside a write transaction, so
when several processes race, exactly one of them wins.
"""
from __future__ import annotations

import hashlib
import json
import os
import re
import secrets
import sqlite3
import time
import unicodedata
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path
from typing import Callable, Iterator

from .engine import Action
from .scrub import scrub, scrub_value

PENDING, APPROVED, RUNNING = "pending", "approved", "running"
SUCCEEDED, CANCELLED, EXPIRED, UNCERTAIN = "succeeded", "cancelled", "expired", "uncertain"

REPLY_SECONDS = 300        # How long a person has to answer.
START_SECONDS = 60         # How long an approved action has to start.
RUN_SECONDS = 3600         # After this, a run that never reported back is "uncertain".
CODE_REST_SECONDS = 86400  # A code is not reused for a day, so a late reply cannot approve something new.
SUMMARY_LENGTH = 1500

REPLY = re.compile(r"\s*(ok|no)\s+([0-9a-f]{4})\s*[.!]?\s*", re.I)

SCHEMA = """
CREATE TABLE IF NOT EXISTS requests (
    id TEXT PRIMARY KEY,
    request_key TEXT NOT NULL UNIQUE,
    code TEXT NOT NULL,
    action_hash TEXT NOT NULL,
    summary TEXT NOT NULL,
    reason TEXT NOT NULL,
    approver TEXT NOT NULL,
    conversation TEXT NOT NULL,
    status TEXT NOT NULL,
    created_at REAL NOT NULL,
    expires_at REAL NOT NULL,
    limit_key TEXT,
    amount REAL
);
CREATE INDEX IF NOT EXISTS requests_code ON requests(code, created_at);
CREATE INDEX IF NOT EXISTS requests_open ON requests(status, expires_at);
CREATE TABLE IF NOT EXISTS log (
    at REAL NOT NULL, event TEXT NOT NULL, request_id TEXT, detail TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS usage (limit_key TEXT NOT NULL, at REAL NOT NULL, amount REAL NOT NULL);
CREATE INDEX IF NOT EXISTS usage_recent ON usage(limit_key, at);
CREATE TABLE IF NOT EXISTS sent (request_id TEXT PRIMARY KEY, at REAL NOT NULL);
CREATE TABLE IF NOT EXISTS listeners (account TEXT PRIMARY KEY, owner TEXT, until REAL NOT NULL, position INTEGER NOT NULL);
CREATE TABLE IF NOT EXISTS pauses (limit_key TEXT PRIMARY KEY, request_id TEXT NOT NULL, at REAL NOT NULL);
"""


class QueueError(RuntimeError):
    """The queue could not do what was asked. Callers must not run the action."""


@dataclass(frozen=True)
class Request:
    id: str
    code: str
    summary: str
    reason: str
    approver: str
    conversation: str
    status: str
    created_at: float
    expires_at: float


@dataclass(frozen=True)
class Reply:
    """What happened to a chat message. `message` is safe to send back."""
    handled: bool
    message: str = ""
    request_id: str | None = None


def action_hash(action: Action) -> str:
    """Identify the exact action. Any changed character gives a different hash."""
    text = json.dumps([action.kind, action.text, action.args], sort_keys=True, ensure_ascii=True, allow_nan=False)
    return hashlib.sha256(text.encode()).hexdigest()


def summarize(action: Action) -> str:
    """The action as the approver sees it: secrets removed, hidden characters made visible."""
    text = action.text
    if action.args:
        text += "\n" + json.dumps(scrub_value(action.args), ensure_ascii=False, sort_keys=True, default=str)
    text = f"{action.kind}: {scrub(text)[0]}"
    # Control and direction-changing characters could make a message read differently from what runs.
    text = "".join(c if c == "\n" or unicodedata.category(c) not in ("Cc", "Cf", "Co", "Cn", "Zl", "Zp")
                   else f"\\u{ord(c):04x}" for c in text)
    if len(text) > SUMMARY_LENGTH:
        half = SUMMARY_LENGTH // 2
        text = f"{text[:half]}\n[... {len(text) - 2 * half} characters not shown ...]\n{text[-half:]}"
    return text


class Queue:
    def __init__(self, path: str | Path, clock: Callable[[], float] = time.time):
        self.path, self.clock = Path(path), clock
        self.path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        if not self.path.exists():
            os.close(os.open(self.path, os.O_CREAT | os.O_RDWR, 0o600))
        with self.transaction() as db:
            for statement in SCHEMA.split(";"):
                db.execute(statement)

    @contextmanager
    def transaction(self) -> Iterator[sqlite3.Connection]:
        """One write transaction. Other processes wait up to 10 seconds, then fail safely."""
        db = sqlite3.connect(self.path, timeout=10, isolation_level=None)
        try:
            db.row_factory = sqlite3.Row
            db.execute("PRAGMA synchronous=FULL")  # A claim must survive a power cut, or it could run twice.
            db.execute("BEGIN IMMEDIATE")
            try:
                yield db
            except BaseException:
                db.execute("ROLLBACK")
                raise
            db.execute("COMMIT")
        finally:
            db.close()

    # --- asking -----------------------------------------------------------------------------------

    def propose(self, action: Action, reason: str, *, key: str, approver: str, conversation: str,
                seconds: float = REPLY_SECONDS, limit_key: str | None = None, amount: float | None = None) -> Request:
        """Add an action for a person to approve.

        `key` names this one attempt, for example the tool call's own id. Asking
        again with the same key returns the same request, whatever its state.
        """
        with self.transaction() as db:
            return self._propose(db, action, reason, key, approver, conversation, seconds, limit_key, amount)

    def _propose(self, db, action, reason, key, approver, conversation, seconds, limit_key, amount) -> Request:
        if not (key and approver and conversation):
            raise QueueError("A request needs a key, an approver and a conversation")
        now, fingerprint = self.clock(), action_hash(action)
        self._sweep(db, now)
        if row := db.execute("SELECT * FROM requests WHERE request_key=?", (key,)).fetchone():
            if (row["action_hash"], row["approver"], row["conversation"]) != (fingerprint, approver, conversation):
                raise QueueError("This key was already used for a different action")
            return self._request(row)
        for _ in range(50):
            code = secrets.token_hex(2).upper()
            if not db.execute("SELECT 1 FROM requests WHERE code=? AND created_at>?", (code, now - CODE_REST_SECONDS)).fetchone():
                break
        else:
            raise QueueError("Too many requests are waiting")
        request_id = secrets.token_hex(16)
        db.execute(
            "INSERT INTO requests VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)",
            (request_id, key, code, fingerprint, summarize(action), reason, approver, conversation, PENDING,
             now, now + seconds, limit_key, amount))
        self._log(db, "asked", request_id, reason)
        return self._get(db, request_id)

    # --- answering --------------------------------------------------------------------------------

    def reply(self, text: str, *, user: str, conversation: str) -> Reply:
        """Handle one chat message. Only an exact `ok CODE` or `no CODE` does anything."""
        match = REPLY.fullmatch(text)
        if not match:
            return Reply(False)
        approve, code = match[1].lower() == "ok", match[2].upper()
        with self.transaction() as db:
            now = self.clock()
            self._sweep(db, now)
            row = db.execute("SELECT * FROM requests WHERE code=? ORDER BY created_at DESC LIMIT 1", (code,)).fetchone()
            # The same words whether the code is wrong or belongs to someone else.
            if row is None or (row["approver"], row["conversation"]) != (user, conversation):
                self._log(db, "rejected_reply", row["id"] if row else None, f"{user} in {conversation}")
                return Reply(True, f"There is nothing for you to approve with code {code}.")
            changed = db.execute(
                "UPDATE requests SET status=?, expires_at=? WHERE id=? AND status=? AND expires_at>?",
                (APPROVED if approve else CANCELLED, now + START_SECONDS, row["id"], PENDING, now)).rowcount
            if not changed:
                return Reply(True, f"{code} was already {self._word(row['status'])}. Nothing changed.", row["id"])
            self._log(db, APPROVED if approve else CANCELLED, row["id"], user)
            return Reply(True, f"{code} approved." if approve else f"{code} cancelled. It will not run.", row["id"])

    @staticmethod
    def _word(status: str) -> str:
        return {EXPIRED: "expired", CANCELLED: "cancelled"}.get(status, "approved")

    # --- running ----------------------------------------------------------------------------------

    def claim(self, request_id: str, action: Action) -> bool:
        """Use up an approval. True for exactly one caller, once, for the exact action approved."""
        with self.transaction() as db:
            now = self.clock()
            changed = db.execute(
                "UPDATE requests SET status=?, expires_at=? WHERE id=? AND action_hash=? AND status=? AND expires_at>?",
                (RUNNING, now + RUN_SECONDS, request_id, action_hash(action), APPROVED, now)).rowcount
            if changed:
                row = db.execute("SELECT limit_key, amount FROM requests WHERE id=?", (request_id,)).fetchone()
                if row["limit_key"] and row["amount"] is not None:
                    db.execute("INSERT INTO usage VALUES (?,?,?)", (row["limit_key"], now, row["amount"]))
                self._log(db, RUNNING, request_id, "")
            return bool(changed)

    def finish(self, request_id: str, *, succeeded: bool) -> bool:
        """Record the end of a claimed run. Anything but a clear success is "uncertain"."""
        status = SUCCEEDED if succeeded else UNCERTAIN
        with self.transaction() as db:
            changed = db.execute("UPDATE requests SET status=? WHERE id=? AND status=?", (status, request_id, RUNNING)).rowcount
            if changed:
                self._log(db, status, request_id, "")
            return bool(changed)

    def finish_key(self, key: str, *, succeeded: bool) -> bool:
        """Like finish(), for a caller that only knows the attempt's key. Unknown keys change nothing."""
        with self.transaction() as db:
            row = db.execute("SELECT id FROM requests WHERE request_key=?", (key,)).fetchone()
        return bool(row) and self.finish(row["id"], succeeded=succeeded)

    def get(self, request_id: str) -> Request:
        """The current state, with anything overdue already expired."""
        with self.transaction() as db:
            self._sweep(db, self.clock())
            return self._get(db, request_id)

    def wait(self, request_id: str, *, every: float = 0.5, sleep: Callable[[float], None] = time.sleep) -> Request:
        """Block until a person answers or the request expires."""
        while (request := self.get(request_id)).status == PENDING:
            sleep(every)
        return request

    # --- chat delivery ----------------------------------------------------------------------------

    def mark_sent(self, request_id: str) -> bool:
        """True for the one caller that should send this request to the approver."""
        with self.transaction() as db:
            return bool(db.execute("INSERT OR IGNORE INTO sent VALUES (?,?)", (request_id, self.clock())).rowcount)

    def withdraw(self, request_id: str, why: str) -> None:
        """Close a request nobody can answer, for example because the message could not be sent."""
        with self.transaction() as db:
            if db.execute("UPDATE requests SET status=? WHERE id=? AND status=?", (EXPIRED, request_id, PENDING)).rowcount:
                self._log(db, "undeliverable", request_id, why)

    def lease(self, account: str, owner: str, seconds: float) -> int | None:
        """Become, or stay, the only listener for a bot. Returns where to read from, or None if taken."""
        with self.transaction() as db:
            now = self.clock()
            db.execute("INSERT OR IGNORE INTO listeners VALUES (?,NULL,0,0)", (account,))
            row = db.execute("UPDATE listeners SET owner=?, until=? WHERE account=? AND (owner IS NULL OR owner=? OR until<=?) "
                             "RETURNING position", (owner, now + seconds, account, owner, now)).fetchall()
            return row[0]["position"] if row else None

    def advance(self, account: str, owner: str, position: int) -> None:
        with self.transaction() as db:
            db.execute("UPDATE listeners SET position=MAX(position, ?) WHERE account=? AND owner=?", (position, account, owner))

    def release(self, account: str, owner: str) -> None:
        with self.transaction() as db:
            db.execute("UPDATE listeners SET owner=NULL, until=0 WHERE account=? AND owner=?", (account, owner))

    # --- shared -----------------------------------------------------------------------------------

    def log(self, event: str, detail: str) -> None:
        with self.transaction() as db:
            self._log(db, event, None, detail)

    def _log(self, db: sqlite3.Connection, event: str, request_id: str | None, detail: str) -> None:
        db.execute("INSERT INTO log VALUES (?,?,?,?)", (self.clock(), event, request_id, scrub(detail)[0][:2000]))

    def _sweep(self, db: sqlite3.Connection, now: float) -> None:
        for old, new in ((PENDING, EXPIRED), (APPROVED, EXPIRED), (RUNNING, UNCERTAIN)):
            rows = db.execute("UPDATE requests SET status=? WHERE status=? AND expires_at<=? RETURNING id", (new, old, now)).fetchall()
            for row in rows:
                self._log(db, new, row["id"], f"was {old}")

    def _get(self, db: sqlite3.Connection, request_id: str) -> Request:
        row = db.execute("SELECT * FROM requests WHERE id=?", (request_id,)).fetchone()
        if row is None:
            raise QueueError("No such request")
        return self._request(row)

    @staticmethod
    def _request(row: sqlite3.Row) -> Request:
        return Request(**{name: row[name] for name in Request.__dataclass_fields__})
