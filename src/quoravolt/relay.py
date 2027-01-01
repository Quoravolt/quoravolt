"""Talks to the shared Quoravolt bot through its server, so nobody has to create a bot."""
from __future__ import annotations

import hashlib
import json
import re
import secrets
import time
from urllib.parse import urlsplit

from .approvals import Request
from .command import command
from .messenger import ChannelError, Message, TemporaryChannelError

SHARED_RELAY = "https://quoravolt-relay.onrender.com"  # The official server.
TOKEN = re.compile(r"qvr_[A-Za-z0-9_-]{43}")


def new_token() -> str:
    return "qvr_" + secrets.token_urlsafe(32)


class Relay:
    name = "relay"
    patience = 100  # Free hosting sleeps when unused, and takes about a minute to wake.

    def __init__(self, url: str, token: str, signed: str = ""):
        try:
            parts = urlsplit(url)
            local = parts.hostname in ("localhost", "127.0.0.1", "::1")
            usable = parts.hostname and (parts.scheme == "https" or parts.scheme == "http" and local)
        except ValueError:
            usable = False
        if not usable or parts.username or parts.query or parts.fragment:
            raise ChannelError("The server address must start with https://")
        if not TOKEN.fullmatch(token):
            raise ChannelError(f"The saved connection is damaged. Run: {command('init')}")
        if not re.fullmatch(r"[A-Za-z0-9_=.-]{0,1000}", signed):
            raise ChannelError(f"The saved connection is damaged. Run: {command('init')}")
        self.url, self._token, self._pass = url.rstrip("/"), token, signed
        # The server carries answers only from the person who was confirmed, so one name covers both.
        self.account = "relay:" + hashlib.sha256(token.encode()).hexdigest()[:16]

    def __repr__(self) -> str:
        return f"<Relay {self.account}>"

    def call(self, method: str, body: dict | None = None, wait: float = 25) -> dict:
        import http.client  # Here because loading these is slow, and most checks send nothing.
        import urllib.error
        import urllib.request

        class NoRedirect(urllib.request.HTTPRedirectHandler):
            def redirect_request(self, *args):
                return None  # Following one could hand the token to another server.

        request = urllib.request.Request(f"{self.url}/v1/{method}", json.dumps(body or {}).encode(),
                                         {"Content-Type": "application/json", "Authorization": f"Bearer {self._token}",
                                          "X-Quoravolt-Pass": self._pass, "User-Agent": "quoravolt"})
        try:
            with urllib.request.build_opener(NoRedirect).open(request, timeout=wait) as response:
                answer = json.load(response)
        except urllib.error.HTTPError as error:
            raise self._error(error) from None
        except (OSError, ValueError, http.client.HTTPException) as error:
            raise TemporaryChannelError(f"Could not reach the Quoravolt server ({type(error).__name__})") from None
        if not isinstance(answer, dict):
            raise TemporaryChannelError("The Quoravolt server gave a strange answer")
        return answer

    def _patiently(self, method: str, body: dict | None = None) -> dict:
        """Like call(), but gives a sleeping server time to wake."""
        deadline = time.monotonic() + self.patience
        while True:
            try:
                return self.call(method, body, max(5, deadline - time.monotonic()))
            except TemporaryChannelError as error:
                wait = max(error.wait, 2)
                if time.monotonic() + wait >= deadline:
                    raise ChannelError(str(error)) from None
                time.sleep(wait)

    @staticmethod
    def _error(error) -> ChannelError:
        if error.code == 401:
            return ChannelError(f"This computer is no longer connected. Run: {command('init')}")
        if error.code == 429 or error.code >= 500:
            wait = error.headers.get("Retry-After") or ""
            return TemporaryChannelError(f"The Quoravolt server is busy ({error.code})", wait=int(wait) if re.fullmatch("[0-9]{1,6}", wait) else 5)
        if error.code == 422:
            return ChannelError("Telegram could not deliver the message. Is the bot blocked?")
        return ChannelError(f"The Quoravolt server refused the request ({error.code})")

    # --- connecting -------------------------------------------------------------------------------

    def start(self) -> str:
        """Returns the link that opens the bot in Telegram."""
        link = self._patiently("start").get("link")
        if not isinstance(link, str) or not re.fullmatch(r"https://t\.me/[A-Za-z0-9_]+\?start=[A-Za-z0-9_-]+", link):
            raise ChannelError("The Quoravolt server gave a strange answer")
        return link

    def claimed(self, seconds: int) -> str | None:
        """Wait for someone to open the link. Returns their name."""
        name = self.call("claimed", {"seconds": seconds}, seconds + 10).get("name")
        return name if isinstance(name, str) and name else None

    def confirm(self) -> None:
        signed = self._patiently("confirm").get("pass")
        if not isinstance(signed, str) or not signed:
            raise ChannelError("The Quoravolt server gave a strange answer")
        self._pass = signed

    def disconnect(self) -> None:
        self.call("disconnect", wait=5)

    # --- approvals --------------------------------------------------------------------------------

    def ask(self, request: Request, seconds: float) -> None:
        self._patiently("ask", {"code": request.code, "reason": request.reason[:1000], "summary": request.summary, "seconds": max(1, seconds),
                                "window": request.window_seconds})

    def send(self, conversation: str, text: str) -> None:
        """Only the short sentences about a request's result are accepted by the server."""
        self.call("note", {"text": text})

    def poll(self, position: int, seconds: int) -> tuple[list[Message], int]:
        answers = self.call("poll", {"after": position, "seconds": seconds}, seconds + 10).get("answers")
        try:
            messages = [Message(self.account, self.account, str(a["text"]), private=True) for a in answers]
            return messages, max([position, *(int(a["id"]) for a in answers)])
        except (KeyError, TypeError, ValueError):
            raise TemporaryChannelError("The Quoravolt server gave a strange answer") from None
