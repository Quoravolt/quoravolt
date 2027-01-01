"""The Codex hook: the same checks as for Claude Code, in the form Codex expects.

What differs from Claude Code, all tried with Codex 0.180.0 on Windows:
- Saying "allow" counts as a broken answer, so an allowed call gets no answer at all.
- A result cannot be edited, only replaced by a message, so a cleaned result is sent as that message.
- Commands typed into a program that is already running are not shown to hooks, so programs
  that wait for commands are not allowed to start (rule shell.terminal).
- Every shell command is called "Bash", whichever shell runs it.
- On Windows the hook itself is started through PowerShell.
"""
from __future__ import annotations

import json
import os
import re
import shlex
import shutil
import sys
import tomllib
from pathlib import Path
from typing import Any

from . import claude_code, setup
from .engine import Action, decide
from .gate import Gate
from .rules import ALLOW, SEVERITY

TOOLS = "^(?:Bash|apply_patch|view_image|mcp__.*)$"
EVENTS = ("PreToolUse", "PostToolUse")
OLDEST = (0, 173, 0)  # The first version that can block when a hook fails.
PATCH_FILE = re.compile(r"\s*\*\*\* (?:(?:Add|Update|Delete) File|Move to):\s*(.*?)\s*$")


def patch_actions(patch: str, cwd: str) -> list[Action]:
    """One write for each file a patch names. Codex ignores spaces around these lines, so we do too."""
    files: list[tuple[str, list[str]]] = []
    for line in patch.splitlines():
        if match := PATCH_FILE.match(line):
            files.append((match[1], []))
        elif line.startswith("+") and files:
            files[-1][1].append(line[1:])
    if not files or not all(path for path, _ in files):
        raise ValueError("The patch names no file")
    return [Action("write", os.path.join(cwd, path), {"content": "\n".join(added)}) for path, added in files]


def actions(tool: str, data: dict[str, Any], cwd: str) -> list[Action]:
    """What this tool call would do. An unexpected shape raises, which blocks the call."""
    if tool == "Bash":
        command = claude_code._text(tool, data, "command")
        shell = Action("powershell" if sys.platform == "win32" else "bash", command, {"agent": "codex", "cwd": cwd})
        return [shell] + (patch_actions(command, cwd) if "*** Begin Patch" in command else [])
    if tool == "apply_patch":
        return patch_actions(claude_code._text(tool, data, "command"), cwd)
    if tool == "view_image":
        return [Action("read", os.path.join(cwd, claude_code._text(tool, data, "path")))]
    return [Action("tool", tool, data)]


def before(event: dict, gate: Gate) -> dict | None:
    found = actions(event["tool_name"], event["tool_input"], event.get("cwd") or "")
    action = max(found, key=lambda a: SEVERITY[decide(a, gate.rules).outcome])
    review = gate.review(action, session=event["session_id"], key=event["tool_use_id"])
    if review.outcome == ALLOW or gate.permit(review, action):
        return None
    return claude_code._answer("deny", gate.explain(review))


def after(event: dict) -> dict | None:
    result = event.get("tool_response")
    cleaned = claude_code.clean_result(result)
    if cleaned == result:
        return None
    if isinstance(cleaned, dict) and isinstance(cleaned.get("content"), list):  # From an MCP server.
        cleaned = "\n".join(str(part.get("text", f"[{part.get('type')} left out]")) for part in cleaned["content"])
    text = cleaned if isinstance(cleaned, str) else json.dumps(cleaned, ensure_ascii=False)
    return {"decision": "block", "reason": f"This already ran, so do not repeat it. Quoravolt removed secrets from its result:\n{text}"}


def main() -> int:
    return claude_code.main(before=before, after=after)


# --- installing -----------------------------------------------------------------------------------

def settings_path(project: Path | None) -> Path:
    if project:
        return project / ".codex" / "hooks.json"
    return Path(os.environ.get("CODEX_HOME") or Path.home() / ".codex") / "hooks.json"


def _command() -> str:
    # -P keeps Python from loading modules out of the project folder the agent works in.
    program, rest = sys.executable, "-P -m quoravolt codex-hook"
    if sys.platform != "win32":
        return f"{shlex.quote(program)} {rest}"
    if re.fullmatch(r"[\w:\\/.~-]+", program):
        return f"{program} {rest}"
    return "& '" + program.replace("'", "''") + f"' {rest}"  # PowerShell only runs a quoted path after &.


def _ours(handler: Any) -> bool:
    return isinstance(handler, dict) and str(handler.get("command")).endswith("-m quoravolt codex-hook")


def _version() -> tuple[int, ...] | None:
    """The version of the codex command, or None if there is none, as with only the desktop app."""
    import subprocess  # Only needed here, and the hook should start fast.

    try:
        said = subprocess.run([shutil.which("codex") or "codex", "--version"], capture_output=True, text=True, timeout=30).stdout
    except (OSError, subprocess.SubprocessError):
        return None
    match = re.search(r"(\d+)\.(\d+)\.(\d+)", said)
    return tuple(map(int, match.groups())) if match else None


def install(project: Path | None = None) -> tuple[Path, tuple[int, ...] | None]:
    setup.load_config()  # Without a chat connection the hook would block every action.
    version = _version()
    if version and version < OLDEST:
        raise setup.SetupError(f"This needs Codex {'.'.join(map(str, OLDEST))} or newer, and you have {'.'.join(map(str, version))}. "
                               "Older versions carry on when a hook fails. Nothing was changed")
    path = settings_path(project)
    settings = claude_code._load(path)
    config = path.with_name("config.toml")
    try:
        features = tomllib.loads(config.read_text(encoding="utf-8-sig")).get("features", {}) if config.exists() else {}
    except (OSError, ValueError):
        raise setup.SetupError(f"Could not read {config}. Fix that file first. Nothing was changed") from None
    if features.get("hooks") is False or features.get("codex_hooks") is False:
        raise setup.SetupError(f"{config} turns all hooks off. Remove that first. Nothing was changed")
    command = _command()
    claude_code._try_out(["powershell", "-NoProfile", "-Command", command] if sys.platform == "win32" else ["sh", "-c", command])
    claude_code._without_ours(settings, _ours)
    handler = {"type": "command", "command": command, "timeout": claude_code.TIMEOUT, "onFailure": "block"}
    for event in EVENTS:
        entry = {**handler, "statusMessage": "Quoravolt is checking. Look at your chat app if this takes long"} \
            if event == "PreToolUse" else handler
        settings.setdefault("hooks", {}).setdefault(event, []).append({"matcher": TOOLS, "hooks": [entry]})
    claude_code._save(path, settings)
    return path, version


def uninstall(project: Path | None = None) -> tuple[Path, bool]:
    path = settings_path(project)
    settings = claude_code._load(path)
    removed = claude_code._without_ours(settings, _ours)
    if removed:
        claude_code._save(path, settings)
    return path, removed
