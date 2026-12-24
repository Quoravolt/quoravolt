"""A small Telegram bot client. Standard library only, and no public server needed."""
from __future__ import annotations

import json
import re

from .messenger import ChannelError, Message, TemporaryChannelError

TOKEN = re.compile(r"\d{5,15}:[A-Za-z0-9_-]{30,}")


class Telegram:
    name = "telegram"

    def __init__(self, token: str, base: str = "https://api.telegram.org"):
        if not TOKEN.fullmatch(token):
            raise ChannelError("That does not look like a Telegram bot token")
        self._url = f"{base}/bot{token}/"
        self.account = f"telegram:{token.split(':')[0]}"  # The bot's public id, not the secret part.

    def __repr__(self) -> str:
        return f"<Telegram {self.account}>"

    def call(self, method: str, params: dict | None = None, wait: float = 15):
        import http.client  # Here because loading these is slow, and most checks send nothing.
        import urllib.error
        import urllib.request

        # Errors are rebuilt here because the originals can carry the URL, and so the token.
        request = urllib.request.Request(self._url + method, json.dumps(params or {}).encode(), {"Content-Type": "application/json"})
        try:
            with urllib.request.urlopen(request, timeout=wait) as response:
                body = json.load(response)
        except urllib.error.HTTPError as error:
            try:
                body = json.load(error)
            except (ValueError, OSError):
                body = {}
            raise self._error(error.code, body if isinstance(body, dict) else {}) from None
        except (OSError, ValueError, http.client.HTTPException) as error:
            raise TemporaryChannelError(f"Could not reach Telegram ({type(error).__name__})") from None
        if not isinstance(body, dict) or not body.get("ok"):
            raise ChannelError("Telegram refused the request")
        return body["result"]

    @staticmethod
    def _error(status: int, body: dict) -> ChannelError:
        text = str(body.get("description") or "")
        if status in (401, 404):
            return ChannelError("Telegram does not accept this bot token")
        if status == 409 and "webhook" in text.lower():
            return ChannelError("This bot already sends its messages to a webhook. Create a separate bot for Quoravolt")
        if status == 429:
            wait = (body.get("parameters") or {}).get("retry_after", 5)
            return TemporaryChannelError("Telegram asked us to slow down", wait=wait if isinstance(wait, (int, float)) else 5)
        if status == 409 or status >= 500:
            return TemporaryChannelError(f"Telegram is busy ({status})")
        return ChannelError(f"Telegram refused the request ({status})")

    def invite(self, code: str) -> str:
        """Check the token, and tell the person how to pair."""
        bot = self.call("getMe")["username"]
        return (f"Connected to @{bot}. Now, on the phone that will approve actions:\n"
                f"  1. Open https://t.me/{bot} and press Start\n  2. Send this message:  pair {code}")

    def send(self, conversation: str, text: str) -> None:
        # Plain text, so nothing in an action can become formatting or a disguised link.
        # Previews stay off: Telegram would otherwise open any address shown in the action.
        self.call("sendMessage", {"chat_id": int(conversation.removeprefix("telegram:")), "text": text,
                                  "link_preview_options": {"is_disabled": True}})

    def poll(self, position: int, seconds: int) -> tuple[list[Message], int]:
        """Wait up to `seconds` for new messages. Returns them and the next position."""
        updates = self.call("getUpdates", {"offset": position, "timeout": seconds, "allowed_updates": ["message"]}, seconds + 10)
        messages = []
        for update in updates:
            position = max(position, update["update_id"] + 1)
            message = update.get("message") or {}
            sender, chat, text = message.get("from") or {}, message.get("chat") or {}, message.get("text")
            # A forwarded message holds someone else's words, so it never counts as an answer.
            if not text or "id" not in sender or "id" not in chat or "forward_origin" in message or "via_bot" in message:
                continue
            name = " ".join(filter(None, (sender.get("first_name"), sender.get("last_name")))) or "unknown"
            if sender.get("username"):
                name += f" (@{sender['username']})"
            messages.append(Message(f"telegram:{sender['id']}", f"telegram:{chat['id']}", text, name, chat.get("type") == "private"))
        return messages, position
