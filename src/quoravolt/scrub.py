"""Replace secrets, and optionally personal data, with visible markers."""
from __future__ import annotations

import re
from typing import Any

MARKER = "[REDACTED:"

SECRETS: tuple[tuple[str, re.Pattern[str]], ...] = (
    ("private_key", re.compile(r"-----BEGIN [A-Z ]*PRIVATE KEY(?: BLOCK)?-----.*?(?:-----END [A-Z ]*PRIVATE KEY(?: BLOCK)?-----|\Z)", re.S)),
    ("token", re.compile(
        r"(?:\b|(?<=/bot))(?:sk-[A-Za-z0-9_-]{20,}|[sr]k_(?:live|test)_[A-Za-z0-9]{16,}|whsec_[A-Za-z0-9]{20,}"
        r"|gh[pousr]_[A-Za-z0-9]{20,}|github_pat_[A-Za-z0-9_]{20,}|glpat-[A-Za-z0-9_-]{16,}"
        r"|xox[a-z]-[A-Za-z0-9-]{10,}|xapp-[A-Za-z0-9-]{10,}|AIza[A-Za-z0-9_-]{35}"
        r"|qvr_[A-Za-z0-9_-]{43}|npm_[A-Za-z0-9]{30,}|pypi-[A-Za-z0-9_-]{30,}|\d{8,15}:AA[A-Za-z0-9_-]{30,})")),
    ("aws_key", re.compile(r"\b(?:AKIA|ASIA)[A-Z0-9]{16}\b")),
    ("jwt", re.compile(r"\beyJ[A-Za-z0-9_-]{8,}\.eyJ[A-Za-z0-9_-]{8,}\.[A-Za-z0-9_-]{8,}")),
)
BEARER = re.compile(r"\b(Bearer|Basic)\s+(?=[A-Za-z0-9._~+/-]*\d)[A-Za-z0-9._~+/-]{16,}=*", re.I)
URL_PASSWORD = re.compile(r"\b([a-z][a-z0-9+.-]{1,20}://[^\s:/@'\"]*):([^\s/@'\"]+)@", re.I)

_NAME = r"[\w.-]*(?:password|passwd|secret|token|api[_-]?key|access[_-]?key|private[_-]?key)[\w.-]*"
# A quoted value next to a secret-looking name, as in JSON, YAML and source code.
QUOTED = re.compile(r"(?i)(\b" + _NAME + r"[\"']?\s*[:=]\s*)([\"'])((?:(?!\2)[^\\\n]|\\.){8,})\2")
# An unquoted value, only in the UPPER_CASE=value form of .env files, so ordinary code is left alone.
ENV_LINE = re.compile(
    r"(?m)^(\s*(?:export\s+|set\s+)?[A-Z0-9_]*(?:PASSWORD|PASSWD|SECRET|TOKEN|API_?KEY|ACCESS_?KEY|PRIVATE_?KEY)[A-Z0-9_]*=)"
    r"(?![\"'$<\[(])([^\s#]{6,})")
NOT_A_VALUE = re.compile(r"^(?:\$\{?|%|<|\{\{|your[_-]|xxx|\*\*\*|example|changeme|process\.env|os\.environ)", re.I)

EMAIL = re.compile(r"\b[A-Za-z0-9._%+'-]+@[A-Za-z0-9-]+(?:\.[A-Za-z0-9-]+)*\.[A-Za-z]{2,}\b")
CARD = re.compile(r"(?<![\w.-])\d(?:[ -]?\d){12,18}(?![\w-])")


def _is_card(text: str) -> bool:
    digits = [int(c) for c in text if c.isdigit()]
    doubled = [sum(divmod(d * 2, 10)) for d in digits[-2::-2]]
    return len(set(digits)) > 1 and (sum(digits[-1::-2]) + sum(doubled)) % 10 == 0


def scrub(text: str, *, personal: bool = False) -> tuple[str, dict[str, int]]:
    """Return the cleaned text and how many of each kind were removed.

    Personal data (emails and card numbers) is off by default: coding agents
    need to see addresses in source files.
    """
    found: dict[str, int] = {}

    def mark(kind: str) -> str:
        found[kind] = found.get(kind, 0) + 1
        return f"{MARKER}{kind}]"

    def keep(value: str) -> bool:
        return MARKER in value or bool(NOT_A_VALUE.match(value))

    for kind, pattern in SECRETS:
        text = pattern.sub(lambda m, k=kind: mark(k), text)
    text = BEARER.sub(lambda m: f"{m[1]} {mark('token')}", text)
    text = URL_PASSWORD.sub(lambda m: m[0] if keep(m[2]) else f"{m[1]}:{mark('password')}@", text)
    text = QUOTED.sub(lambda m: m[0] if keep(m[3]) else f"{m[1]}{m[2]}{mark('secret')}{m[2]}", text)
    text = ENV_LINE.sub(lambda m: m[0] if keep(m[2]) else m[1] + mark("secret"), text)
    if personal:
        text = EMAIL.sub(lambda m: mark("email"), text)
        text = CARD.sub(lambda m: mark("card") if _is_card(m[0]) else m[0], text)
    return text, found


def clean_result(value: Any) -> Any:
    """Scrub what a tool returned, keeping its shape and leaving encoded pictures and sound alone."""
    if isinstance(value, str):
        return scrub(value)[0]
    if isinstance(value, list):
        return [clean_result(item) for item in value]
    if isinstance(value, dict):
        if value.get("type") in ("image", "audio") or value.get("isImage") is True:
            return value  # A match in there would only be chance.
        return {name: item if name == "blob" else clean_result(item) for name, item in value.items()}
    return value


def scrub_value(value: Any, *, personal: bool = False) -> Any:
    """Scrub every string inside JSON-like data, keeping its shape."""
    if isinstance(value, str):
        return scrub(value, personal=personal)[0]
    if isinstance(value, dict):
        return {k: scrub_value(v, personal=personal) for k, v in value.items()}
    if isinstance(value, (list, tuple)):
        return [scrub_value(v, personal=personal) for v in value]
    return value
