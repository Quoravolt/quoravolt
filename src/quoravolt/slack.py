"""A small Slack client. Standard library only, and no public server needed.

It reads the direct message with the approver every few seconds. Slack's live
connection would need a second token and another library, and Slack does not say
what happens to a reply sent while nothing is connected. Reading the
conversation cannot miss one.
"""
from __future__ import annotations

import json
import re
import time
from urllib.parse import quote, urlencode

from .messenger import ChannelError, Message, TemporaryChannelError

READ_EVERY = 3     # Seconds. 20 reads a minute; Slack allows a private app at least 50.
SEARCH_EVERY = 5   # While pairing, which uses a method with a lower limit.
BLOCK_LENGTH = 2900  # Slack allows 3000 characters in one block.

MANIFEST = {
    "display_information": {"name": "Quoravolt", "description": "Asks before an AI agent does something risky"},
    "features": {
        "app_home": {"home_tab_enabled": False, "messages_tab_enabled": True, "messages_tab_read_only_enabled": False},
        "bot_user": {"display_name": "Quoravolt", "always_online": False},
    },
    "oauth_config": {"scopes": {"bot": ["chat:write", "im:history", "im:read"]}},
    "settings": {"org_deploy_enabled": False, "socket_mode_enabled": False, "token_rotation_enabled": False},
}
CREATE_APP = "https://api.slack.com/apps?new_app=1&manifest_json=" + quote(json.dumps(MANIFEST, separators=(",", ":")), safe="")

PROBLEMS = {
    "missing_scope": "This Slack app is missing a permission. Create it again with the link that setup gives you",
    "messages_tab_disabled": "Messages are turned off for this Slack app. Turn them on under App Home",
    "channel_not_found": "Slack cannot find the direct message with the approver",
    **dict.fromkeys(("invalid_auth", "not_authed", "token_revoked", "token_expired", "account_inactive", "not_allowed_token_type"),
                    "Slack does not accept this bot token"),
}
BUSY = {"ratelimited", "rate_limited", "internal_error", "fatal_error", "service_unavailable", "request_timeout"}


def _blocks(text: str) -> list[dict]:
    """Plain text blocks: no formatting, links, mentions or emoji codes, so an action shows as it is."""
    pieces = [""]
    for character in text:
        safe = {"&": "&amp;", "<": "&lt;", ">": "&gt;"}.get(character, character)
        if len(pieces[-1]) + len(safe) > BLOCK_LENGTH:
            pieces.append("")
        pieces[-1] += safe
    return [{"type": "section", "text": {"type": "plain_text", "text": piece, "emoji": False}} for piece in pieces if piece.strip()]


class Slack:
    name = "slack"
    hint = "Send it as a new message here, not as a reply in a thread."

    def __init__(self, token: str, conversation: str | None = None, base: str = "https://slack.com/api", sleep=time.sleep):
        if token.startswith(("xapp-", "xoxp-", "xoxe")):
            raise ChannelError("That is a different kind of Slack token. Copy the Bot User OAuth Token, which starts with xoxb-")
        if not re.fullmatch(r"xoxb-[A-Za-z0-9-]{10,}", token):
            raise ChannelError("That does not look like a Slack bot token. It starts with xoxb-")
        self._token, self._base, self._sleep = token, base, sleep
        self.conversation = conversation
        self.account = conversation or "slack"
        self._team = ""

    def __repr__(self) -> str:
        return f"<Slack {self.account}>"

    def call(self, method: str, **params) -> dict:
        import http.client  # Here because loading these is slow, and most checks send nothing.
        import urllib.error
        import urllib.request

        # Errors are rebuilt here so that nothing carrying the token can reach a log.
        request = urllib.request.Request(f"{self._base}/{method}", urlencode(params).encode(),
                                         {"Authorization": f"Bearer {self._token}"})
        try:
            with urllib.request.urlopen(request, timeout=15) as response:
                body = json.load(response)
        except urllib.error.HTTPError as error:
            if error.code == 429:
                wait = error.headers.get("Retry-After") or ""
                raise TemporaryChannelError("Slack asked us to slow down", wait=int(wait) if wait.isdecimal() else 5) from None
            if error.code >= 500:
                raise TemporaryChannelError(f"Slack is busy ({error.code})") from None
            raise ChannelError(f"Slack refused the request ({error.code})") from None
        except (OSError, ValueError, http.client.HTTPException) as error:
            raise TemporaryChannelError(f"Could not reach Slack ({type(error).__name__})") from None
        if not isinstance(body, dict) or not body.get("ok"):
            problem = str(body.get("error") or "") if isinstance(body, dict) else ""
            if problem in BUSY:
                raise TemporaryChannelError("Slack is busy", wait=5)
            raise ChannelError(PROBLEMS.get(problem) or f"Slack refused the request ({re.sub(r'[^a-z_]', '', problem)[:40] or 'no reason'})")
        return body

    def invite(self, code: str) -> str:
        """Check the token, and tell the person how to pair."""
        me = self.call("auth.test")
        self._team = me["team_id"]
        return (f"Connected to the {me['team']} workspace. Now, in Slack, as the person who will approve actions:\n"
                f"  1. Search for the app \"{me['user']}\" and open its Messages tab\n  2. Send this message:  pair {code}")

    def send(self, conversation: str, text: str) -> None:
        self.call("chat.postMessage", channel=conversation.rsplit(":", 1)[1], blocks=json.dumps(_blocks(text)),
                  text=_blocks(text.split("\n", 1)[0])[0]["text"]["text"],  # What a notification shows.
                  mrkdwn="false", parse="none", unfurl_links="false", unfurl_media="false")

    def poll(self, position: int, seconds: int) -> tuple[list[Message], int]:
        """Wait up to `seconds` for new messages. Returns them and the next position, a time in microseconds."""
        deadline = time.monotonic() + seconds
        while True:
            if self.conversation:
                messages, position, more = self._read(self.conversation, position)
                pause = 0 if more else READ_EVERY
            else:
                messages, pause = self._search(), SEARCH_EVERY
            if messages or time.monotonic() + pause >= deadline:
                if not messages:
                    self._sleep(max(0.0, deadline - time.monotonic()))
                return messages, position
            self._sleep(pause)

    def _read(self, conversation: str, position: int) -> tuple[list[Message], int, bool]:
        # Slack refuses a start time of zero, so the first read leaves it out.
        since = {"oldest": f"{position // 10**6}.{position % 10**6:06d}"} if position else {}
        body = self.call("conversations.history", channel=conversation.rsplit(":", 1)[1], limit=100, **since)
        found, before = [], position
        for message in body.get("messages") or []:
            stamp = str(message.get("ts") or "")
            if not re.fullmatch(r"\d{1,12}\.\d{6}", stamp):
                continue
            at = int(stamp.replace(".", ""))
            position = max(position, at)
            # Only words a person typed here. Programs posting in someone's name carry a bot or app id,
            # and shared messages, which hold someone else's words, arrive as attachments.
            if at <= before or message.get("type") != "message" or not message.get("user") or not message.get("text") \
                    or any(message.get(k) for k in ("subtype", "bot_id", "app_id", "attachments", "files")):
                continue
            team = conversation.split(":")[1]
            found.append((at, Message(f"slack:{team}:{message['user']}", conversation, message["text"], f"Slack member {message['user']}", True)))
        return [message for _, message in sorted(found, key=lambda item: item[0])], position, bool(body.get("has_more")) and position > before

    def _search(self) -> list[Message]:
        """While pairing we do not know the conversation yet, so look at every direct message with this app."""
        chats = self.call("conversations.list", types="im", limit=200).get("channels") or []
        people = [chat for chat in chats if chat.get("is_im") and chat.get("user") != "USLACKBOT" and not chat.get("is_user_deleted")]
        recent = sorted(people, key=lambda chat: chat.get("updated") or 0, reverse=True)[:5]
        return [message for chat in recent for message in self._read(f"slack:{self._team}:{chat['id']}", 0)[0]]
