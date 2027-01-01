"""quoravolt init | test | install | uninstall | mcp | check | scrub | rules"""
from __future__ import annotations

import argparse
import getpass
import json
import secrets
import sys
import webbrowser
from pathlib import Path

from . import __version__, claude_code, codex, mcp_proxy
from .command import command as how_to_run
from .engine import KINDS, Action, decide
from .messenger import ChannelError
from .relay import SHARED_RELAY
from .rules import ALLOW, ASK, BLOCK, RULES, Rules, RulesError, load_rules
from .scrub import scrub
from .setup import CHANNELS, SetupError, connect, connect_shared, load_config, open_gate
from .slack import CREATE_APP, Slack
from .telegram import Telegram

EXIT = {ALLOW: 0, ASK: 10, BLOCK: 20}  # argparse already uses 2 for wrong usage.


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="quoravolt", description="Check what an AI agent is about to do.")
    parser.add_argument("--version", action="version", version=__version__)
    commands = parser.add_subparsers(dest="command")
    check = commands.add_parser("check", help="show what would happen to an action, without running it")
    check.add_argument("text", help='the command, SQL, path, URL or tool name, or "-" to read it from stdin')
    check.add_argument("--kind", choices=KINDS, default="bash")
    check.add_argument("--args", default="{}", help="tool arguments as JSON")
    check.add_argument("--rules", help="path to a TOML rules file")
    check.add_argument("--json", action="store_true")
    clean = commands.add_parser("scrub", help="remove secrets from stdin")
    clean.add_argument("--personal", action="store_true", help="also remove emails and card numbers")
    commands.add_parser("rules", help="list every rule and what it does by default")
    init = commands.add_parser("init", help="connect the chat account that approves actions")
    init.add_argument("--channel", choices=CHANNELS, default="telegram")
    init.add_argument("--own-bot", action="store_true", help="use a Telegram bot you create yourself, without the Quoravolt server")
    init.add_argument("--relay", metavar="URL", help="use another Quoravolt server, for example one you run yourself")
    commands.add_parser("test", help="send yourself a pretend approval request")
    for name, text in (("install", "check everything an agent does from now on"), ("uninstall", "stop checking an agent")):
        command = commands.add_parser(name, help=text)
        command.add_argument("agent", choices=["claude-code", "codex"])
        command.add_argument("--project", action="store_true", help="only in the current folder, not everywhere")
    commands.add_parser("hook", help="used by Claude Code: handles one event from stdin")
    commands.add_parser("codex-hook", help="used by Codex: handles one event from stdin")
    proxy = commands.add_parser("mcp", help="run an MCP server with every tool call checked",
                                usage="quoravolt mcp --name NAME -- COMMAND [ARGUMENTS ...]")
    proxy.add_argument("--name", required=True, help="your name for this server. Tools become mcp__NAME__tool in your rules")
    proxy.add_argument("server", nargs="+", help="the command that starts the server")
    options = parser.parse_args(argv)
    if options.command is None:
        parser.print_help()
        print(f"\nStart with: {how_to_run('init')}")
        return 2
    if options.command == "init" and options.relay and (options.own_bot or options.channel == "slack"):
        parser.error("--relay cannot be combined with --own-bot or Slack")

    for stream in (sys.stdin, sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):
            stream.reconfigure(encoding="utf-8")
    if options.command == "scrub":
        text, found = scrub(sys.stdin.read(), personal=options.personal)
        sys.stdout.write(text)
        if found:
            print("Removed: " + ", ".join(f"{n} {kind}" for kind, n in found.items()), file=sys.stderr)
        return 0
    if options.command == "hook":
        return claude_code.main()
    if options.command == "codex-hook":
        return codex.main()
    if options.command in ("init", "test", "install", "uninstall", "mcp"):
        try:
            if options.command == "mcp":
                return mcp_proxy.run(open_gate(), options.name, options.server)
            if options.command in ("install", "uninstall"):
                return install_command(options.agent, options.command == "install", Path.cwd() if options.project else None)
            return init_command(options.channel, options.own_bot, options.relay) if options.command == "init" else test_command()
        except (SetupError, ChannelError, RulesError) as error:
            print(f"Error: {error}", file=sys.stderr)
            return 1
        except (KeyboardInterrupt, EOFError):
            print("\nStopped.", file=sys.stderr)
            return 1
    if options.command == "rules":
        for rule, (outcome, reason) in RULES.items():
            print(f"{outcome:<6} {rule:<24} {reason}")
        return 0

    try:
        rules = load_rules(options.rules) if options.rules else Rules()
        args = json.loads(options.args)
        if not isinstance(args, dict):
            raise ValueError("--args must be a JSON object")
    except (RulesError, ValueError) as error:
        parser.error(str(error))
    decision = decide(Action(options.kind, sys.stdin.read() if options.text == "-" else options.text, args), rules)
    if options.json:
        print(json.dumps({"outcome": decision.outcome, "rules": decision.rules, "reason": decision.reason}))
    else:
        print(f"{decision.outcome.upper()}  {decision.reason}" + (f"  [{', '.join(decision.rules)}]" if decision.rules else ""))
    return EXIT[decision.outcome]



def _yes(question: str) -> bool:
    return input(question).strip().lower() in ("y", "yes")


def init_command(channel: str, own_bot: bool = False, relay: str | None = None) -> int:
    if not sys.stdin.isatty():
        raise SetupError("Setup chooses who may approve actions, so a person has to run it in a terminal")
    shared = channel == "telegram" and not own_bot
    if shared and not (relay := relay or SHARED_RELAY):
        raise SetupError(f"The shared Quoravolt bot is not live yet. Use your own bot for now: {how_to_run('init --own-bot')}")
    try:
        load_config()
    except SetupError:
        pass
    else:
        if not _yes("Quoravolt is already connected. Replace that connection? [y/N] "):
            return 1
    if shared:
        connect_shared(relay, _yes, open_link=webbrowser.open)
        print(f"Saved. Try it now: {how_to_run('test')}")
        return 0
    if channel == "slack":
        print("Opening Slack in your browser to create a private app, already filled in:\n"
              "  1. Choose your workspace, then Next, then Create\n"
              "  2. Install it to the workspace and allow it\n"
              "  3. Under OAuth & Permissions, copy the Bot User OAuth Token (it starts with xoxb-)\n\n"
              f"If the browser does not open, use this link:\n{CREATE_APP}\n")
        webbrowser.open(CREATE_APP)
    else:
        print("Create a bot in Telegram: message @BotFather, send /newbot, and copy the token it gives you.")
    token = getpass.getpass("Paste the token (it stays hidden): ").strip()
    connect(Slack(token) if channel == "slack" else Telegram(token), token, _yes)
    print(f"Saved. Try it now: {how_to_run('test')}")
    return 0


def install_command(agent: str, add: bool, project: Path | None) -> int:
    where = f"in {project}" if project else "everywhere on this computer"
    if agent == "codex":
        if add:
            path, version = codex.install(project)
            print(f"Added Quoravolt to Codex {where}.\nChanged: {path}\n\n"
                  "It is NOT on yet. Codex skips a new hook until you trust it:\n"
                  "  1. Start a new Codex session in a terminal\n"
                  "  2. Type /hooks, look at the Quoravolt entries and trust them\n"
                  "Do this again if Codex says a hook changed.")
            if version is None:
                print("\nCould not find the codex command to check its version. Needs Codex 0.173.0 or newer.")
            return 0
        path, removed = codex.uninstall(project)
        print(f"Quoravolt no longer checks Codex {where}.\nChanged: {path}" if removed else f"Nothing to remove from {path}")
        return 0
    if add:
        path = claude_code.install(project)
        print(f"Quoravolt now checks Claude Code {where}.\nChanged: {path}\n"
              "Needs Claude Code 2.1.295 or newer. Start a new Claude Code session to be sure it is on.")
        return 0
    path, removed = claude_code.uninstall(project)
    print(f"Quoravolt no longer checks Claude Code {where}.\nChanged: {path}" if removed else f"Nothing to remove from {path}")
    return 0


def test_command() -> int:
    gate = open_gate()
    action = Action("tool", "pretend_refund", {"amount": 1200, "note": "This is only a test. No money moves."})
    review = gate.review(action, session="test", key=secrets.token_hex(8))
    if review.request is None:
        print(f"{review.outcome.upper()}  {review.decision.reason}")
        return EXIT[review.outcome]
    print(f"Asking in your chat. Approve or refuse {review.request.code} there. Waiting up to 5 minutes...", flush=True)
    allowed = gate.permit(review, action)
    gate.done(review, succeeded=allowed)
    print("Approved. A real action would run now." if allowed else "Not approved. A real action would not run.")
    return 0 if allowed else EXIT[BLOCK]


if __name__ == "__main__":
    raise SystemExit(main())
