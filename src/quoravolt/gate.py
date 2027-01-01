"""Joins the rules, the rolling limits and the approval queue.

    gate = Gate(rules, queue, approver="telegram:42", conversation="telegram:42")
    review = gate.review(action, session="s1", key="call-7")
    if review.outcome == "ask":
        ...tell the agent it is waiting...
    if gate.permit(review, action):   # Sends the question, if there is one, and waits.
        ...run it once...
        gate.done(review, succeeded=True)
"""
from __future__ import annotations

import time
from dataclasses import dataclass
from typing import Callable

from .approvals import APPROVED, CANCELLED, EXPIRED, PENDING, REPLY_SECONDS, RUNNING, SUCCEEDED, UNCERTAIN, Queue, Request, summarize
from .engine import Action, Decision, decide, tool_amount
from .messenger import Messenger
from .rules import ALLOW, ASK, BLOCK, RULES, Rules

MINUTE, HOUR = 60, 3600
PAUSE_SECONDS = 600  # After "no" or no answer, a tripped limit stays shut this long.


@dataclass(frozen=True)
class Review:
    decision: Decision
    request: Request | None = None
    covered: bool = False  # Allowed by an approval given a few minutes ago.

    @property
    def outcome(self) -> str:
        return self.decision.outcome


def _refuse(rule: str, detail: str = "") -> Decision:
    return Decision(BLOCK, (rule,), RULES[rule][1] + detail)


class Gate:
    def __init__(self, rules: Rules, queue: Queue, *, approver: str, conversation: str, seconds: float = REPLY_SECONDS,
                 messenger: Messenger | None = None):
        self.rules, self.queue, self.seconds = rules, queue, seconds
        self.approver, self.conversation, self.messenger = approver, conversation, messenger

    def review(self, action: Action, *, session: str, key: str) -> Review:
        """Decide on one action. `key` must be unique to this attempt. Errors block."""
        try:
            return self._review(action, session, f"{session}:{key}")
        except Exception as error:
            return Review(_refuse("guard.error", f" ({type(error).__name__})"))

    def _review(self, action: Action, session: str, key: str) -> Review:
        decision = decide(action, self.rules)
        amount_key, amount, hourly = tool_amount(action, self.rules)
        calls_key = f"calls:{session}"
        tripped: list[tuple[str, str]] = []  # (which limit, which rule)
        with self.queue.transaction() as db:
            now = self.queue.clock()
            self.queue._sweep(db, now)
            # The same attempt asked twice: give the same answer, and count nothing twice.
            known = db.execute("SELECT id FROM requests WHERE request_key=?", (key,)).fetchone()
            if not known:
                db.execute("DELETE FROM usage WHERE at<=?", (now - HOUR,))
                limit = self.rules.calls_per_minute
                if limit is not None:
                    if self._paused(db, calls_key, now):
                        return self._blocked(db, _refuse("limit.paused"))
                    # Blocked calls count too: hammering on a refusal is also a runaway loop.
                    db.execute("INSERT INTO usage VALUES (?,?,1)", (calls_key, now))
                    if self._used(db, calls_key, now - MINUTE) > limit:
                        tripped.append((calls_key, "limit.calls"))
            if decision.outcome == BLOCK:
                return self._blocked(db, decision)
            if not known and amount_key and hourly is not None:
                if self._paused(db, amount_key, now):
                    return self._blocked(db, _refuse("limit.paused"))
                if amount is not None and self._used(db, amount_key, now - HOUR) + amount > hourly:
                    tripped.append((amount_key, "limit.amount"))
            for _, rule in tripped:
                if self.rules.outcome(rule) == BLOCK:
                    return self._blocked(db, _refuse(rule))
            tripped = [t for t in tripped if self.rules.outcome(t[1]) == ASK]
            if tripped:
                # The approver sees every reason, not just the first.
                asked = decision if decision.outcome == ASK else Decision(ASK, (), "")
                rules = tuple(rule for _, rule in tripped)
                decision = Decision(ASK, rules + asked.rules, ". ".join(
                    [RULES[rule][1] for rule in rules] + ([asked.reason] if asked.reason else [])))
            elif decision.coverable and not known and self.rules.window_minutes \
                    and self.queue._window_open(db, session, self.approver, self.conversation):
                self.queue._log(db, "covered", None, f"{', '.join(decision.rules)}: {summarize(action)}")
                return Review(Decision(ALLOW, decision.rules, "Covered by a recent approval"), covered=True)
            if decision.outcome == ALLOW and not known:
                if amount_key and amount is not None:
                    db.execute("INSERT INTO usage VALUES (?,?,?)", (amount_key, now, amount))
                return Review(decision)
            request = self.queue._propose(db, action, decision.reason, key, self.approver, self.conversation,
                                          self.seconds, amount_key, amount, session, self.rules.window_minutes * MINUTE)
            if not known:
                db.executemany("INSERT INTO pauses VALUES (?,?,?)", [(limit, request.id, now) for limit, _ in tripped])
            return Review(Decision(ASK, decision.rules, request.reason), request)

    def _used(self, db, key: str, since: float) -> float:
        return db.execute("SELECT COALESCE(SUM(amount), 0) FROM usage WHERE limit_key=? AND at>?", (key, since)).fetchone()[0]

    def _paused(self, db, key: str, now: float) -> bool:
        """Is this limit shut? Approving the request that tripped it opens it again."""
        row = db.execute("SELECT p.at, r.status FROM pauses p JOIN requests r ON r.id=p.request_id WHERE p.limit_key=?", (key,)).fetchone()
        if row is None:
            return False
        approved = row["status"] in (APPROVED, RUNNING, SUCCEEDED, UNCERTAIN)
        if not approved and (row["status"] == PENDING or now < row["at"] + PAUSE_SECONDS):
            return True
        db.execute("DELETE FROM pauses WHERE limit_key=?", (key,))
        if key.startswith("calls:"):
            db.execute("DELETE FROM usage WHERE limit_key=?", (key,))
        # Money already spent this hour still counts, so the next amount over the limit asks again.
        return False

    def _blocked(self, db, decision: Decision) -> Review:
        self.queue._log(db, "blocked", None, ", ".join(decision.rules))
        return Review(decision)

    def permit(self, review: Review, action: Action, *, sleep: Callable[[float], None] = time.sleep) -> bool:
        """May this action run now? True at most once per approval. Errors mean no."""
        if review.outcome == ALLOW:
            return True
        if review.outcome != ASK or review.request is None:
            return False
        try:
            if self.messenger:
                self.messenger.ask(review.request)
            else:
                self.queue.wait(review.request.id, sleep=sleep)
            return self.queue.claim(review.request.id, action)
        except Exception:
            return False

    def explain(self, review: Review) -> str:
        """Why an action did not run, in words meant for the agent."""
        advice = "Do not try another way to do the same thing. Tell the user."
        if review.decision.rules == ("shell.terminal",):
            return f"Quoravolt blocked this: {review.decision.reason} [shell.terminal]."  # Here another way is welcome.
        if review.outcome != ASK or review.request is None:
            return f"Quoravolt blocked this: {review.decision.reason} [{', '.join(review.decision.rules)}]. {advice}"
        why = "It was not approved"
        try:
            request = self.queue.get(review.request.id)
            if request.status == CANCELLED:
                why = "The approver said no"
            elif request.status == EXPIRED and request.expires_at > self.queue.clock():
                why = "The approval request could not be delivered"
            elif request.status == EXPIRED:
                why = "Nobody approved it in time"
        except Exception:
            pass  # The answer is still no. Only the details are missing.
        return f"Quoravolt did not run this. {why}. It needed approval because: {review.decision.reason}. {advice}"

    def done(self, review: Review, *, succeeded: bool) -> None:
        if review.request:
            self.queue.finish(review.request.id, succeeded=succeeded)
