"""The one decision every entry point uses: allow, ask or block.

No network calls, no AI model, no state.
"""
from __future__ import annotations

import math
import re
from dataclasses import dataclass, field
from typing import Any, Iterator

from .places import inspect_url, is_guard_path, is_secret_file
from .rules import ALLOW, ALWAYS_ASK, ASK, BLOCK, COVERED, RULES, SEVERITY, Rules
from .scrub import MARKER
from .shell import inspect_shell
from .sql import inspect_sql, looks_like_sql

KINDS = ("bash", "powershell", "sql", "read", "write", "web", "tool")
READ_VERBS = {"get", "list", "read", "search", "query", "describe", "fetch", "find", "count", "show", "view", "lookup",
              "status", "check", "explain", "inspect"}
WRITE_VERBS = {"delete", "remove", "drop", "create", "update", "insert", "write", "set", "send", "post", "put", "patch",
               "refund", "pay", "charge", "transfer", "execute", "exec", "run", "deploy", "publish", "merge", "cancel",
               "archive", "purge", "reset", "grant", "revoke", "invite", "upload", "move", "rename", "approve", "edit"}
# An earlier approval covers a tool only if its name has a routine verb, no other write verb and none of these words.
ROUTINE_VERBS = {"create", "update", "insert", "write", "set", "put", "patch", "edit", "move", "rename", "archive"}
RISKY_WORDS = {"money", "fund", "payment", "payout", "invoice", "order", "purchase", "subscription", "card", "bank", "account",
               "balance", "price", "billing", "stripe", "paypal", "wallet", "withdrawal", "env", "environment", "secret",
               "password", "token", "key", "credential", "permission", "role", "access", "policy", "user", "member", "admin",
               "prod", "production", "deployment", "release", "webhook", "domain", "dns", "firewall"}


@dataclass(frozen=True)
class Action:
    """What an agent wants to do.

    kind "bash", "powershell", "sql" and "web" use `text`, and a shell may give
    its starting folder in args["cwd"], and args["agent"] "codex" if it can be
    typed into after it starts; "read" and "write"
    use `text` as the path, with new content in args["content"]; "tool" uses
    `text` as the tool's name and `args` as its arguments.
    """
    kind: str
    text: str
    args: dict[str, Any] = field(default_factory=dict)


@dataclass(frozen=True)
class Decision:
    outcome: str
    rules: tuple[str, ...] = ()
    reason: str = "No rule matched"
    coverable: bool = False  # May an approval given a few minutes ago answer this one too?


def _strings(value: Any, key: str = "") -> Iterator[tuple[str, str]]:
    if isinstance(value, str):
        yield key.lower(), value
    elif isinstance(value, dict):
        for name, item in value.items():
            yield from _strings(item, str(name))
    elif isinstance(value, (list, tuple)):
        for item in value:
            yield from _strings(item, key)


def _amount(value: Any) -> float | None:
    if isinstance(value, bool):
        return None
    if isinstance(value, str):
        cleaned = re.sub(r"^[^\d.-]{0,4}|\s", "", value)
        if not re.fullmatch(r"\d+(?:\.\d+)?|\d{1,3}(?:,\d{2,3})*(?:\.\d+)?", cleaned):
            return None
        value = float(cleaned.replace(",", ""))
    if not isinstance(value, (int, float)) or not math.isfinite(value) or value < 0:
        return None
    return float(value)


def tool_amount(action: Action, rules: Rules) -> tuple[str | None, float | None, float | None]:
    """For a tool with an amount rule: where to count it, this amount, and the hourly limit."""
    rule = rules.tool_rule(action.text) if action.kind == "tool" else None
    if rule is None or rule.amount_field is None:
        return None, None, None
    return f"amount:{rule.match}", _amount(action.args.get(rule.amount_field)), rule.hourly_limit


def _words(name: str) -> set[str]:
    return set(re.split(r"[^a-z]+", re.sub(r"([a-z])([A-Z])", r"\1_\2", name).lower()))


def _routine(name: str) -> bool:
    verbs, words = _words(name.split("__")[-1]) & WRITE_VERBS, _words(name)
    return bool(verbs) and verbs <= ROUTINE_VERBS and not (words | {w.removesuffix("s") for w in words}) & RISKY_WORDS


def _tool(action: Action, rules: Rules) -> dict[str, str]:
    found: dict[str, str] = {}
    checked = False
    for key, text in _strings(action.args):
        if key in ("command", "cmd", "script", "shell"):
            found |= {r: rules.outcome(r) for r in inspect_shell(text, rules)}
            checked = True
        elif key in ("sql", "query", "statement", "queries") and looks_like_sql(text):
            found |= {r: rules.outcome(r) for r in inspect_sql(text, rules.sql_dialect)}
            checked = True
        elif re.match(r"https?://\S+$", text, re.I):
            found |= {r: rules.outcome(r) for r in inspect_url(text, rules)}
        elif len(text) < 1000 and "\n" not in text:
            if is_secret_file(text, rules):
                found["files.secret"] = rules.outcome("files.secret")
            if is_guard_path(text):
                found["guard.tamper"] = BLOCK

    if rule := rules.tool_rule(action.text):
        if rule.amount_field is None:
            found["tool.rule"] = rule.outcome
            return found
        amount = _amount(action.args.get(rule.amount_field))
        if amount is None or rule.ask_above is not None and amount > rule.ask_above:
            found["tool.amount"] = ASK
        if amount is not None and rule.block_above is not None and amount > rule.block_above:
            found["tool.amount"] = BLOCK
        return found
    if not checked:
        verbs = _words(action.text.split("__")[-1])
        if verbs & WRITE_VERBS or not verbs & READ_VERBS:
            found["tool.unknown"] = rules.outcome("tool.unknown")
            if not _routine(action.text):
                found[ALWAYS_ASK] = ALLOW
    return found


def _match(action: Action, rules: Rules) -> dict[str, str]:
    if action.kind == "tool":
        return _tool(action, rules)
    if action.kind in ("bash", "powershell"):
        folder, codex = str(action.args.get("cwd") or ""), action.args.get("agent") == "codex"
        found = inspect_shell(action.text, rules, action.kind == "powershell", folder=folder, typed=codex)
        if codex and action.kind == "powershell":
            # Codex may pick Bash on Windows without telling us, so also stop what Bash would read as dangerous.
            found |= {r for r in inspect_shell(action.text, rules, folder=folder, typed=True) if rules.outcome(r) == BLOCK}
    elif action.kind == "sql":
        found = inspect_sql(action.text, rules.sql_dialect)
    elif action.kind == "web":
        found = inspect_url(action.text, rules)
    elif action.kind == "read":
        found = {"files.secret"} if is_secret_file(action.text, rules, glob=bool(re.search(r"[*?\[]", action.text))) else set()
    elif action.kind == "write":
        found = {"files.secret"} if is_secret_file(action.text, rules) else set()
        if is_guard_path(action.text):
            found.add("guard.tamper")
        if any(MARKER in text for _, text in _strings(action.args)):
            found.add("files.redacted_write")
    else:
        raise ValueError(f"Unknown kind of action: {action.kind}")
    return {rule: rules.outcome(rule) for rule in found}


def decide(action: Action, rules: Rules | None = None) -> Decision:
    """Check one action. Never raises: an internal error blocks the action."""
    try:
        found = _match(action, rules or Rules())
        always_ask = found.pop(ALWAYS_ASK, None) is not None
        outcome = max(found.values(), key=SEVERITY.__getitem__, default=ALLOW)
        if outcome == ALLOW:
            return Decision(ALLOW, tuple(sorted(found)))
        matched = tuple(sorted(rule for rule, value in found.items() if value == outcome))
        return Decision(outcome, matched, ". ".join(RULES[rule][1] for rule in matched),
                        coverable=outcome == ASK and not always_ask and COVERED.issuperset(matched))
    except Exception as error:  # A guard that crashes must not let the action through.
        return Decision(BLOCK, ("guard.error",), f"{RULES['guard.error'][1]} ({type(error).__name__})")
