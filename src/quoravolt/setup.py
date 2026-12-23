"""Connecting a chat account, and loading the saved connection."""
from __future__ import annotations

import json
import os
import secrets
import time
import unicodedata
from pathlib import Path
from typing import Callable

from .approvals import Queue
from .gate import Gate
from .messenger import Channel, ChannelError, Message, Messenger, TemporaryChannelError
from .rules import Rules, load_rules
from .slack import Slack
from .telegram import Telegram

HOME = Path.home() / ".quoravolt"
PAIR_SECONDS = 300
CHANNELS = ("telegram", "slack")


class SetupError(RuntimeError):
    pass


def save_config(home: Path, config: dict) -> None:
    """Write the file in one step, readable only by this user where the system supports it."""
    home.mkdir(mode=0o700, parents=True, exist_ok=True)
    temporary = home / f"config.{secrets.token_hex(4)}.tmp"
    try:
        with os.fdopen(os.open(temporary, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600), "w", encoding="utf-8") as file:
            json.dump(config, file, indent=2)
        os.replace(temporary, home / "config.json")
    finally:
        temporary.unlink(missing_ok=True)


def load_config(home: Path | None = None) -> dict:
    home = home or HOME
    try:
        config = json.loads((home / "config.json").read_text(encoding="utf-8"))
        if config["channel"] not in CHANNELS or not all(
                isinstance(config[k], str) and config[k] for k in ("token", "approver", "conversation")):
            raise ValueError
        return config
    except FileNotFoundError:
        raise SetupError("Quoravolt is not connected yet. Run: quoravolt init --channel telegram (or slack)") from None
    except (OSError, ValueError, KeyError, TypeError):
        raise SetupError("The saved connection is damaged. Run: quoravolt init --channel telegram (or slack)") from None


def open_channel(config: dict) -> Channel:
    if config["channel"] == "slack":
        return Slack(config["token"], config["conversation"])
    return Telegram(config["token"])


def open_gate(home: Path | None = None) -> Gate:
    """The gate with this user's rules, queue and chat connection."""
    home = home or HOME
    config = load_config(home)
    path = home / "rules.toml"
    queue = Queue(home / "queue.db")
    return Gate(load_rules(path) if path.exists() else Rules(), queue, approver=config["approver"],
                conversation=config["conversation"], messenger=Messenger(queue, open_channel(config)))


def pair(channel: Channel, code: str, *, clock=time.monotonic, sleep=time.sleep) -> tuple[Message, int]:
    """Wait for the pairing code in a private chat. Whoever sends it becomes the approver."""
    deadline, position = clock() + PAIR_SECONDS, 0
    while (left := deadline - clock()) > 0:
        try:
            messages, position = channel.poll(position, int(min(10, max(1, left))))
        except TemporaryChannelError as error:
            sleep(error.wait)
            continue
        for message in messages:
            if message.private and secrets.compare_digest(message.text.strip().upper().encode(), f"PAIR {code}".encode()):
                return message, position
    raise SetupError("No pairing message arrived in 5 minutes. Run the command again")


def connect(channel: Channel, token: str, confirm: Callable[[str], bool], say: Callable[[str], None] = print,
            home: Path | None = None) -> None:
    home = home or HOME
    code = secrets.token_hex(4).upper()
    say(f"\n{channel.invite(code)}\n\nWaiting up to 5 minutes...")
    message, position = pair(channel, code)
    name = "".join(c if unicodedata.category(c)[0] != "C" else "?" for c in message.name)[:80]
    if not confirm(f"Let {name} approve actions? [y/N] "):
        raise SetupError("Stopped. Nothing was saved")
    # Leave the pairing messages behind, so the first approval starts clean.
    queue = Queue(home / "queue.db")
    if queue.lease(channel.account, "setup", 10) is not None:
        queue.advance(channel.account, "setup", position)
        queue.release(channel.account, "setup")
    save_config(home, {"channel": channel.name, "token": token, "approver": message.user, "conversation": message.conversation})
    try:
        channel.send(message.conversation, "Connected. Quoravolt will ask you here before risky actions run.")
    except ChannelError as error:
        say(f"Saved, but the welcome message failed: {error}")
