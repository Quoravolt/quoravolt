"""Rule names, their default outcomes, and the user's TOML settings.

Settings are read only from a path the caller passes in. A rules file found
inside a project is never picked up by itself: a cloned repository could
otherwise switch the guard off.
"""
from __future__ import annotations

import tomllib
from dataclasses import dataclass, field
from fnmatch import fnmatchcase
from pathlib import Path
from typing import Any

ALLOW, ASK, BLOCK = "allow", "ask", "block"
SEVERITY = {ALLOW: 0, ASK: 1, BLOCK: 2}

# Rule id -> (default outcome, plain-English reason).
RULES: dict[str, tuple[str, str]] = {
    "sql.drop": (BLOCK, "Drops a table, schema or database"),
    "sql.truncate": (BLOCK, "Empties a whole table"),
    "sql.delete_all": (BLOCK, "Deletes every row: there is no real WHERE condition"),
    "sql.update_all": (BLOCK, "Changes every row: there is no real WHERE condition"),
    "sql.write": (ASK, "Changes data or the database structure"),
    "sql.side_effect": (ASK, "Calls a database function that can act outside the query"),
    "sql.unparsed": (ASK, "This SQL could not be fully understood"),
    "shell.wipe": (BLOCK, "Recursively deletes a system, home or whole project folder"),
    "shell.disk": (BLOCK, "Overwrites or formats a disk"),
    "shell.fork_bomb": (BLOCK, "Fork bomb"),
    "shell.remote_code": (BLOCK, "Runs code straight from the internet"),
    "shell.raw_socket": (BLOCK, "Opens a raw network connection from the shell"),
    "shell.delete": (ASK, "Deletes files"),
    "shell.git_destructive": (ASK, "Can discard commits or uncommitted work"),
    "shell.infrastructure": (ASK, "Deletes or changes live infrastructure"),
    "shell.publish": (ASK, "Publishes a package or release"),
    "shell.system": (ASK, "Affects the whole machine"),
    "shell.inline_code": (ASK, "Inline code that deletes files or starts other programs"),
    "shell.opaque": (ASK, "Part of this command is hidden or only known when it runs"),
    "shell.unparsed": (ASK, "This command could not be fully understood"),
    "shell.terminal": (BLOCK, "Opens a prompt where later commands would be typed unchecked. Run each command by itself instead"),
    "data.store_wipe": (BLOCK, "Erases a whole data store"),
    "data.store_write": (ASK, "Deletes records from a data store"),
    "files.secret": (BLOCK, "Touches a file that normally holds passwords or keys"),
    "files.redacted_write": (BLOCK, "Would save a redaction marker over the real value"),
    "web.secret": (BLOCK, "Sends what looks like a secret or personal data in a URL"),
    "web.unlisted": (ASK, "Contacts a domain that is not on the allowed list"),
    "web.transfer": (ASK, "Sends data to another machine"),
    "tool.unknown": (ASK, "This tool may change something and has no rule yet"),
    "tool.rule": (ASK, "Matched one of your tool rules"),
    "tool.amount": (ASK, "The amount is above your limit, or could not be read"),
    "limit.calls": (ASK, "Too many actions in one minute. This may be a runaway loop"),
    "limit.amount": (ASK, "The total for the last hour would go over your limit"),
    "limit.paused": (BLOCK, "Paused by a limit until the waiting request is approved"),
    "guard.tamper": (BLOCK, "Would change Quoravolt's own files or the hooks that run it"),
    "guard.error": (BLOCK, "Quoravolt hit an internal error, so the action was stopped"),
}

# Found beside a rule when this case is too risky to be covered by an earlier approval.
ALWAYS_ASK = "always_ask"
# What an approval also covers for a few minutes, unless marked ALWAYS_ASK. Every rule not named here asks each
# time: secrets, lost git work, infrastructure, releases, uploads, amounts, limits, and commands we cannot read.
COVERED = frozenset({"shell.delete", "sql.write", "web.unlisted", "tool.unknown"})

DISPOSABLE = (
    "node_modules", "dist", "build", "out", "target", "coverage", "__pycache__", ".pytest_cache",
    ".mypy_cache", ".ruff_cache", ".next", ".nuxt", ".turbo", ".parcel-cache", ".cache", ".tox", "htmlcov",
)
ALLOWED_DOMAINS = (
    "localhost", "127.0.0.1", "::1", "github.com", "api.github.com", "raw.githubusercontent.com",
    "pypi.org", "files.pythonhosted.org", "registry.npmjs.org", "docs.python.org", "developer.mozilla.org",
)


class RulesError(ValueError):
    """The rules file is wrong. Callers must stop actions, not fall back to defaults."""


@dataclass(frozen=True)
class ToolRule:
    match: str
    outcome: str = ASK
    amount_field: str | None = None
    ask_above: float | None = None
    block_above: float | None = None
    hourly_limit: float | None = None


@dataclass(frozen=True)
class Rules:
    outcomes: dict[str, str] = field(default_factory=dict)
    tools: tuple[ToolRule, ...] = ()
    sql_dialect: str | None = None
    disposable: frozenset[str] = frozenset(DISPOSABLE)
    allow_domains: tuple[str, ...] = ALLOWED_DOMAINS
    secret_files: tuple[str, ...] = ()
    calls_per_minute: float | None = 50
    window_minutes: float = 10  # How long one approval covers the session's routine actions.

    def outcome(self, rule: str) -> str:
        if rule == ALWAYS_ASK:
            return ALLOW  # A mark, not a rule: it never changes the outcome.
        default = RULES[rule][0]
        if rule.startswith("guard.") or rule == "limit.paused":
            return default
        return self.outcomes.get(rule, self.outcomes.get(rule.split(".")[0] + ".*", default))

    def domain_allowed(self, host: str) -> bool:
        host = host.lower().rstrip(".")
        return any(host.endswith(d[1:]) if d.startswith("*.") else host == d for d in self.allow_domains)

    def tool_rule(self, name: str) -> ToolRule | None:
        return next((t for t in self.tools if fnmatchcase(name.lower(), t.match.lower())), None)


def _table(data: dict, name: str, allowed: set[str]) -> dict:
    value = data.get(name, {})
    if not isinstance(value, dict):
        raise RulesError(f"[{name}] must be a table")
    if extra := set(value) - allowed:
        raise RulesError(f"Unknown setting in [{name}]: {', '.join(sorted(extra))}")
    return value


def _strings(table: dict, key: str) -> tuple[str, ...]:
    value = table.get(key, [])
    if not isinstance(value, list) or not all(isinstance(v, str) and v for v in value):
        raise RulesError(f"{key} must be a list of text values")
    return tuple(value)


def _number(table: dict, key: str) -> float | None:
    value = table.get(key)
    if value is None:
        return None
    if isinstance(value, bool) or not isinstance(value, (int, float)) or not 0 <= value < float("inf"):
        raise RulesError(f"{key} must be a number, zero or higher")
    return float(value)


def _outcome(value: Any, where: str) -> str:
    if not isinstance(value, str) or value not in SEVERITY:
        raise RulesError(f"{where} must be allow, ask or block")
    return value


def parse_rules(text: str) -> Rules:
    """Read settings strictly: a typo is an error, never a silently ignored rule."""
    try:
        data = tomllib.loads(text)
    except tomllib.TOMLDecodeError as error:
        raise RulesError(f"Not valid TOML: {error}") from None
    if extra := set(data) - {"outcomes", "sql", "shell", "web", "files", "limits", "approvals", "tool"}:
        raise RulesError(f"Unknown section: {', '.join(sorted(extra))}")

    outcomes = data.get("outcomes", {})
    if not isinstance(outcomes, dict):
        raise RulesError("[outcomes] must be a table")
    groups = {rule.split(".")[0] + ".*" for rule in RULES}
    for rule, value in outcomes.items():
        if rule not in RULES and rule not in groups:
            raise RulesError(f'Unknown rule "{rule}". Names contain a dot, so keep them in quotes')
        if rule.startswith("guard.") or rule == "limit.paused":
            raise RulesError(f"{rule} cannot be changed")
        _outcome(value, rule)

    tools = []
    entries = data.get("tool", [])
    if not isinstance(entries, list) or not all(isinstance(entry, dict) for entry in entries):
        raise RulesError("Write tool rules as [[tool]]")
    for entry in entries:
        if extra := set(entry) - {"match", "outcome", "amount_field", "ask_above", "block_above", "hourly_limit"}:
            raise RulesError(f"Unknown setting in [[tool]]: {', '.join(sorted(extra))}")
        if not isinstance(entry.get("match"), str) or not entry["match"]:
            raise RulesError("Each [[tool]] needs a match")
        rule = ToolRule(entry["match"], _outcome(entry.get("outcome", ASK), "outcome"), entry.get("amount_field"),
                        _number(entry, "ask_above"), _number(entry, "block_above"), _number(entry, "hourly_limit"))
        limited = any(v is not None for v in (rule.ask_above, rule.block_above, rule.hourly_limit))
        if limited != isinstance(rule.amount_field, str):
            raise RulesError("amount_field must be used with ask_above, block_above or hourly_limit")
        if limited and "outcome" in entry:
            raise RulesError("Use either outcome or amount limits in a [[tool]], not both")
        tools.append(rule)

    dialect = _table(data, "sql", {"dialect"}).get("dialect")
    if dialect is not None:
        from sqlglot.dialects.dialect import Dialect
        if not isinstance(dialect, str) or Dialect.get(dialect) is None:
            raise RulesError(f"Unknown SQL dialect: {dialect}")
    domains = _strings(_table(data, "web", {"allow_domains"}), "allow_domains")
    if any("*" in d.removeprefix("*.") or "/" in d or not d.removeprefix("*.") for d in domains):
        raise RulesError('Write domains like "example.com" or "*.example.com"')
    limits = _table(data, "limits", {"calls_per_minute"})
    window = _number({"window_minutes": 10, **_table(data, "approvals", {"window_minutes"})}, "window_minutes")
    if window > 60:
        raise RulesError("window_minutes must be 60 or less")
    return Rules(
        outcomes=dict(outcomes), tools=tuple(tools), sql_dialect=dialect,
        disposable=frozenset(DISPOSABLE) | set(_strings(_table(data, "shell", {"disposable"}), "disposable")),
        allow_domains=ALLOWED_DOMAINS + tuple(d.lower() for d in domains),
        # Zero turns the limit off.
        calls_per_minute=_number({"calls_per_minute": 50, **limits}, "calls_per_minute") or None,
        window_minutes=window,
        secret_files=tuple(p.lower() for p in _strings(_table(data, "files", {"secret"}), "secret")),
    )


def load_rules(path: str | Path) -> Rules:
    try:
        return parse_rules(Path(path).read_text(encoding="utf-8-sig"))
    except (OSError, UnicodeDecodeError) as error:
        raise RulesError(f"Could not read {path}: {error}") from None
