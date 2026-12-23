"""The Claude Code hook: checks each tool call before it runs, and cleans what comes back.

Claude Code starts `quoravolt hook` with one JSON event on stdin. By default it
carries on when a hook fails, so every failure here ends in exit code 2, which
blocks, and the installed entry also sets onFailure to "block" for the failures
we cannot catch ourselves, such as a crash at start-up or a timeout.
"""
from __future__ import annotations

import json
import os
import re
import secrets
import subprocess
import sys
from pathlib import Path
from typing import Any, Callable

from . import setup
from .approvals import CANCELLED, EXPIRED, Queue
from .engine import Action, decide
from .gate import Gate
from .rules import ASK, BLOCK, SEVERITY
from .scrub import scrub

TOOLS = "^(?:Bash|PowerShell|Monitor|Read|Write|Edit|MultiEdit|NotebookEdit|Grep|WebFetch|mcp__.*)$"
EVENTS = ("PreToolUse", "PostToolUse", "PostToolUseFailure")
TIMEOUT = 900  # Seconds. Longer than the 5 minutes a person has, plus slow deliveries.
BLOCKED = 2


def _text(tool: str, data: dict, name: str) -> str:
    if not isinstance(data.get(name), str):
        raise ValueError(f"{tool} has no {name}")
    return data[name]


def actions(tool: str, data: dict[str, Any], cwd: str) -> list[Action]:
    """What this tool call would do. An unexpected shape raises, which blocks the call."""
    if tool == "Monitor" and "command" not in data:
        return [Action("web", _text(tool, data.get("ws") or {}, "url"))]
    if tool in ("Bash", "PowerShell", "Monitor"):
        return [Action("powershell" if tool == "PowerShell" else "bash", _text(tool, data, "command"), {"cwd": cwd})]
    if tool == "WebFetch":
        return [Action("web", _text(tool, data, "url"))]
    if tool == "Grep":
        patterns = data.get("glob") or ""
        places = [data.get("path") or "."] + re.split(r"[{},\s]+", patterns)
        return [Action("read", str(place)) for place in places if place]
    if tool == "Read":
        return [Action("read", os.path.join(cwd, _text(tool, data, "file_path")))]
    if tool in ("Write", "Edit", "MultiEdit", "NotebookEdit"):
        name = "notebook_path" if tool == "NotebookEdit" else "file_path"
        return [Action("write", os.path.join(cwd, _text(tool, data, name)), {k: v for k, v in data.items() if k != name})]
    return [Action("tool", tool, data)]


def _answer(decision: str, reason: str) -> dict:
    return {"hookSpecificOutput": {"hookEventName": "PreToolUse", "permissionDecision": decision,
                                   "permissionDecisionReason": reason}}


def before(event: dict, gate: Gate) -> dict | None:
    """None leaves Claude Code's own permission rules in charge."""
    found = actions(event["tool_name"], event["tool_input"], event.get("cwd") or "")
    action = max(found, key=lambda a: SEVERITY[decide(a, gate.rules).outcome])
    review = gate.review(action, session=event["session_id"], key=event["tool_use_id"])
    if review.outcome == BLOCK:
        return _answer("deny", f"Quoravolt blocked this: {review.decision.reason} [{', '.join(review.decision.rules)}]. "
                               "Do not try another way to do the same thing. Tell the user what was blocked.")
    if review.outcome != ASK:
        return None
    if gate.permit(review, action):
        return _answer("allow", "Approved in chat through Quoravolt.")
    request = gate.queue.get(review.request.id)
    if request.status == CANCELLED:
        why = "The approver said no"
    elif request.status == EXPIRED and request.expires_at > gate.queue.clock():
        why = "The approval request could not be delivered"
    else:
        why = "Nobody approved it in time"
    return _answer("deny", f"Quoravolt did not run this. {why}. It needed approval because: {review.decision.reason}. "
                           "Do not try another way to do the same thing. Tell the user.")


def clean(value: Any) -> Any:
    """Remove secrets from a tool's result without changing its shape, which Claude Code would reject."""
    if isinstance(value, str):
        return scrub(value)[0]
    if isinstance(value, list):
        return [clean(item) for item in value]
    if isinstance(value, dict):
        if value.get("type") == "image" or value.get("isImage") is True:
            return value  # Encoded pixels, where a match would only be chance.
        return {name: clean(item) for name, item in value.items()}
    return value


def after(event: dict) -> dict | None:
    result = event.get("tool_response")
    cleaned = clean(result)
    if cleaned == result:
        return None
    return {"hookSpecificOutput": {"hookEventName": "PostToolUse", "updatedToolOutput": cleaned}}


def run(read: Callable[[], str], say: Callable[[str], None], complain: Callable[[str], None], open_gate: Callable[[], Gate] | None = None) -> int:
    """Handle one event. Returns the exit code."""
    try:
        event = json.loads(read())
        name = event["hook_event_name"]
        if name == "PreToolUse":
            answer = before(event, (open_gate or setup.open_gate)())
        elif name in EVENTS:
            answer = after(event) if name == "PostToolUse" else None
            if answer:  # Before the bookkeeping, so a locked file cannot let a secret through.
                say(json.dumps(answer))
                answer = None
            Queue(setup.HOME / "queue.db").finish_key(f"{event['session_id']}:{event['tool_use_id']}",
                                                      succeeded=name == "PostToolUse")
        else:
            answer = None
        if answer:
            say(json.dumps(answer))
        return 0
    except setup.SetupError as error:
        complain(f"Quoravolt stopped this: {error}. Tell the user: they must fix this in their own terminal.")
    except Exception as error:
        complain(f"Quoravolt stopped this after an internal error ({type(error).__name__}). Tell the user.")
    return BLOCKED


# --- installing -----------------------------------------------------------------------------------

def settings_path(project: Path | None) -> Path:
    if project:
        return project / ".claude" / "settings.local.json"  # Personal: it names this computer's Python.
    return Path(os.environ.get("CLAUDE_CONFIG_DIR") or Path.home() / ".claude") / "settings.json"


def _command() -> list[str]:
    # -P keeps Python from loading modules out of the project folder the agent works in.
    return [sys.executable, "-P", "-m", "quoravolt", "hook"]


def _ours(handler: Any) -> bool:
    return isinstance(handler, dict) and isinstance(handler.get("args"), list) and handler["args"][-2:] == ["quoravolt", "hook"]


def _load(path: Path) -> dict:
    try:
        settings = json.loads(path.read_text(encoding="utf-8-sig"))
    except FileNotFoundError:
        return {}
    except (OSError, ValueError):
        raise setup.SetupError(f"Could not read {path}. Fix that file first. Nothing was changed") from None
    hooks = settings.get("hooks", {}) if isinstance(settings, dict) else None
    if not isinstance(hooks, dict) or not all(
            isinstance(groups, list) and all(isinstance(g, dict) and isinstance(g.get("hooks", []), list) for g in groups)
            for groups in hooks.values()):
        raise setup.SetupError(f"{path} has hooks in a form Quoravolt does not know. Nothing was changed")
    return settings


def _without_ours(settings: dict) -> bool:
    """Take our entries out, leaving everything else as it was. True if there were any."""
    removed = False
    hooks = settings.get("hooks", {})
    for event, groups in list(hooks.items()):
        kept = []
        for group in groups:
            others = [h for h in group.get("hooks", []) if not _ours(h)]
            if len(others) != len(group.get("hooks", [])):
                removed = True
                if not others:
                    continue
                group = {**group, "hooks": others}
            kept.append(group)
        if kept or not groups:
            hooks[event] = kept
        else:
            del hooks[event]
    if removed and not hooks:
        settings.pop("hooks", None)
    return removed


def _save(path: Path, settings: dict) -> None:
    path = path.resolve()  # Keep a link to a dotfiles folder a link.
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_name(f"{path.name}.{secrets.token_hex(4)}.tmp")
    try:
        with os.fdopen(os.open(temporary, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600), "w", encoding="utf-8") as file:
            file.write(json.dumps(settings, indent=2, ensure_ascii=False) + "\n")
        if path.exists():
            os.chmod(temporary, path.stat().st_mode & 0o777)
        os.replace(temporary, path)
    finally:
        temporary.unlink(missing_ok=True)


def _try_out() -> None:
    """Run the hook once as Claude Code will. A broken one would block every action."""
    event = {"hook_event_name": "PreToolUse", "tool_name": "Bash", "tool_input": {"command": "echo hello"},
             "session_id": "install", "tool_use_id": secrets.token_hex(8), "cwd": str(Path.home())}
    try:
        result = subprocess.run(_command(), input=json.dumps(event), capture_output=True, text=True, timeout=60)
    except (OSError, subprocess.SubprocessError) as error:
        raise setup.SetupError(f"The hook could not start ({type(error).__name__}). Nothing was changed") from None
    if result.returncode or result.stdout.strip():
        raise setup.SetupError(f"The hook did not work. Nothing was changed. {(result.stderr or result.stdout).strip()[-500:]}")


def install(project: Path | None = None) -> Path:
    setup.load_config()  # Without a chat connection the hook would block every action.
    path = settings_path(project)
    settings = _load(path)
    if settings.get("disableAllHooks"):
        raise setup.SetupError(f'{path} turns all hooks off ("disableAllHooks"). Remove that first. Nothing was changed')
    _try_out()
    _without_ours(settings)
    command, *args = _command()
    handler = {"type": "command", "command": command, "args": args, "timeout": TIMEOUT, "onFailure": "block"}
    for event in EVENTS:
        entry = {**handler, "statusMessage": "Quoravolt is checking. Look at your chat app if this takes long"} \
            if event == "PreToolUse" else handler
        settings.setdefault("hooks", {}).setdefault(event, []).append({"matcher": TOOLS, "hooks": [entry]})
    _save(path, settings)
    return path


def uninstall(project: Path | None = None) -> tuple[Path, bool]:
    path = settings_path(project)
    settings = _load(path)
    removed = _without_ours(settings)
    if removed:
        _save(path, settings)
    return path, removed
