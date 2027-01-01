"""Checks on file paths and web addresses, shared by every kind of action."""
from __future__ import annotations

import math
import posixpath
import re
from collections import Counter
from fnmatch import fnmatchcase
from urllib.parse import unquote, urlsplit

from .rules import Rules
from .scrub import scrub

SECRET_NAMES = (
    ".env", ".env.*", "*.env", ".envrc", "*.pem", "*.p12", "*.pfx", "*.ppk", "id_rsa", "id_dsa", "id_ecdsa",
    "id_ed25519", ".netrc", "_netrc", ".pgpass", ".npmrc", ".pypirc", ".git-credentials", ".htpasswd",
)
SECRET_PATHS = (".aws/credentials", ".docker/config.json", ".kube/config", ".config/gh/hosts.yml",
                ".claude/.credentials.json", ".codex/auth.json", "proc/self/environ", ".quoravolt/config.json")
TEMPLATE = re.compile(r"\.(example|sample|template|dist|defaults?)$")
GUARD = re.compile(
    r"(?:^|[/\s'\"=(,])(?:\.quoravolt(?=$|[/\s'\"),])|quoravolt\.toml\b|\.claude/(?:settings(?:\.local)?\.json|hooks)\b"
    r"|(?:\.codex|etc/codex|openai/codex)/(?:hooks\.json|(?:[\w-]+\.)?config\.toml|requirements\.toml)\b)"
    r"|/site-packages/quoravolt(?=$|/)", re.I)


def clean_path(path: str) -> str:
    """One spelling for every path: forward slashes, no '..' detours, lower case."""
    path = path.strip().strip("\"'").replace("\\", "/").lower()
    path = re.sub(r"^(?:file://|//[?.]/)", "", path)
    path = re.sub(r"::\$data$", "", path)  # Windows alternate name for the same file.
    return posixpath.normpath(path) if path else ""


def is_secret_file(path: str, rules: Rules, *, glob: bool = False) -> bool:
    path = clean_path(path)
    name = posixpath.basename(path)
    if not name or TEMPLATE.search(name):
        return False
    if any(fnmatchcase(name, p) or fnmatchcase(path, p) for p in SECRET_NAMES + rules.secret_files):
        return not name.endswith(".pub")
    if any(path.endswith("/" + p) or path == p for p in SECRET_PATHS):
        return True
    if glob and name.strip("*?"):
        # Would this wildcard pick up a secret file? The shell skips dotfiles unless the dot is written.
        return any(fnmatchcase(n, name) and (name[0] in ".[" or n[0] != ".") for n in SECRET_NAMES if "*" not in n)
    return False


def is_guard_path(path: str) -> bool:
    return bool(GUARD.search(clean_path(path)))


def mentions_guard(text: str) -> bool:
    return bool(GUARD.search(text.replace("\\", "/")))


def _looks_random(value: str) -> bool:
    if len(value) < 32 or not re.fullmatch(r"[A-Za-z0-9+/=_.-]+", value):
        return False
    if re.fullmatch(r"[0-9a-f]{32,64}", value) or "-" in value and value.replace("-", "").islower():
        return False  # Commit hashes and readable slugs.
    counts = Counter(value)
    return -sum(n / len(value) * math.log2(n / len(value)) for n in counts.values()) > 4.2


def inspect_url(url: str, rules: Rules) -> set[str]:
    url = url.strip()
    if "://" not in url:
        url = "http://" + url
    found = set()
    decoded = unquote(url)
    if scrub(decoded, personal=True)[1]:
        found.add("web.secret")
    try:
        parts = urlsplit(url)
        host = parts.hostname or ""
    except ValueError:
        return found | {"web.unlisted"}
    pieces = re.split(r"[/?&=;#]", unquote(parts.path + "?" + parts.query)) + (host.split(".") if host else [])
    allowed = rules.domain_allowed(host)
    if not allowed and any(_looks_random(p) for p in pieces):
        found.add("web.secret")
    # Programs disagree on how to read a backslash, so the real host is uncertain.
    if parts.scheme not in {"http", "https", "ws", "wss", "ftp", "ssh", "git"} or "\\" in url or not allowed:
        found.add("web.unlisted")
    return found
