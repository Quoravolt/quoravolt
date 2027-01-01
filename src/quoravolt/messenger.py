"""Sends approval requests to a chat app and listens for the answer.

Several agents can wait at once. Chat services expect one listener per bot, so
one process at a time holds a lease in the queue file, passes every answer into
the queue, and the others read the result from there.
"""
from __future__ import annotations

import secrets
import time
from dataclasses import dataclass
from typing import Protocol

from .approvals import EXPIRED, PENDING, Queue, Request

POLL_SECONDS = 10
LEASE_SECONDS = 40  # Longer than one poll and its network timeout.
MAX_LINES = 30


class ChannelError(RuntimeError):
    """The chat app refused. Trying again will not help."""


class TemporaryChannelError(ChannelError):
    """The chat app is unreachable or busy. Trying again may help."""

    def __init__(self, message: str, wait: float = 1):
        super().__init__(message)
        self.wait = min(max(wait, 0), 60)


@dataclass(frozen=True)
class Message:
    user: str
    conversation: str
    text: str
    name: str = ""
    private: bool = False


class Channel(Protocol):
    name: str
    account: str

    def invite(self, code: str) -> str: ...
    def send(self, conversation: str, text: str) -> None: ...
    def poll(self, position: int, seconds: int) -> tuple[list[Message], int]: ...


def request_text(request: Request, hint: str = "") -> str:
    """The message a person decides on. Lines from the action are marked, so they cannot pose as ours."""
    lines = request.summary.split("\n")
    if len(lines) > MAX_LINES:
        half = MAX_LINES // 2
        lines = lines[:half] + [f"[... {len(lines) - 2 * half} lines not shown ...]"] + lines[-half:]
    minutes = max(1, round((request.expires_at - request.created_at) / 60))
    window = f"{request.window_seconds / 60:g}"
    covers = (f"\nAn ok also allows this session's routine actions for {window} minute{'s' * (window != '1')}. "
              "Secrets and high-risk actions still ask or stay blocked.") if request.window_seconds > 0 else ""
    return (f"Approval needed: {request.code}\n\nWhy: {request.reason}\n\n" + "\n".join("| " + line for line in lines) +
            f"\n\nReply ok {request.code} to run it once, or no {request.code} to stop it." + covers + (f"\n{hint}" if hint else "") +
            f"\nNo reply in {minutes} minute{'s' * (minutes != 1)} means no.")


class Messenger:
    def __init__(self, queue: Queue, channel: Channel, sleep=time.sleep):
        self.queue, self.channel, self.sleep = queue, channel, sleep

    def ask(self, request: Request) -> Request:
        """Send the request once, then wait for an answer or the deadline."""
        if request.status != PENDING:
            return request
        if self.queue.mark_sent(request.id):
            try:
                self._send(request)
            except ChannelError as error:
                self.queue.withdraw(request.id, str(error))
                raise
        owner = secrets.token_hex(8)  # One per question, because several threads may be asking at once.
        try:
            while (request := self.queue.get(request.id)).status == PENDING:
                self._listen(request, owner)
        finally:
            self.queue.release(self.channel.account, owner)
        if request.status == EXPIRED:
            self._try_send(request.conversation, f"{request.code} expired. It did not run.")
        return request

    def _listen(self, request: Request, owner: str) -> None:
        position = self.queue.lease(self.channel.account, owner, LEASE_SECONDS)
        if position is None:
            self.sleep(0.5)  # Another process is listening for everyone.
            return
        left = request.expires_at - self.queue.clock()
        try:
            messages, position = self.channel.poll(position, int(min(POLL_SECONDS, max(1, left))))
        except TemporaryChannelError as error:
            self.sleep(min(error.wait, max(0.0, left)))
            return
        except ChannelError as error:
            self.queue.withdraw(request.id, str(error))
            raise
        for message in messages:
            reply = self.queue.reply(message.text, user=message.user, conversation=message.conversation)
            # Anyone can find a bot. Strangers get no answer at all.
            if reply.handled and message.conversation == request.conversation:
                self._try_send(message.conversation, reply.message)
        # Saved after the answers. After a crash they are read again, which changes nothing.
        self.queue.advance(self.channel.account, owner, position)

    def _send(self, request: Request) -> None:
        for attempt in range(3):
            try:
                if hasattr(self.channel, "ask"):  # The shared bot writes the message itself, and adds buttons.
                    return self.channel.ask(request, request.expires_at - self.queue.clock())
                return self.channel.send(request.conversation, request_text(request, getattr(self.channel, "hint", "")))
            except TemporaryChannelError as error:
                if attempt == 2:
                    raise
                self.sleep(error.wait)

    def _try_send(self, conversation: str, text: str) -> None:
        try:
            self.channel.send(conversation, text)
        except ChannelError:
            pass  # A courtesy message. The decision is already saved.
