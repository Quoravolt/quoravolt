"""quoravolt check | scrub | rules"""
from __future__ import annotations

import argparse
import json
import sys

from . import __version__
from .engine import KINDS, Action, decide
from .rules import ALLOW, ASK, BLOCK, RULES, Rules, RulesError, load_rules
from .scrub import scrub

EXIT = {ALLOW: 0, ASK: 10, BLOCK: 20}  # argparse already uses 2 for wrong usage.


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="quoravolt", description="Check what an AI agent is about to do.")
    parser.add_argument("--version", action="version", version=__version__)
    commands = parser.add_subparsers(dest="command", required=True)
    check = commands.add_parser("check", help="show what would happen to an action, without running it")
    check.add_argument("text", help='the command, SQL, path, URL or tool name, or "-" to read it from stdin')
    check.add_argument("--kind", choices=KINDS, default="bash")
    check.add_argument("--args", default="{}", help="tool arguments as JSON")
    check.add_argument("--rules", help="path to a TOML rules file")
    check.add_argument("--json", action="store_true")
    clean = commands.add_parser("scrub", help="remove secrets from stdin")
    clean.add_argument("--personal", action="store_true", help="also remove emails and card numbers")
    commands.add_parser("rules", help="list every rule and what it does by default")
    options = parser.parse_args(argv)

    for stream in (sys.stdin, sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):
            stream.reconfigure(encoding="utf-8")
    if options.command == "scrub":
        text, found = scrub(sys.stdin.read(), personal=options.personal)
        sys.stdout.write(text)
        if found:
            print("Removed: " + ", ".join(f"{n} {kind}" for kind, n in found.items()), file=sys.stderr)
        return 0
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


if __name__ == "__main__":
    raise SystemExit(main())
