"""Feeds the hook the same JSON that Claude Code sends."""
import json
import subprocess
import sys

import pytest

from quoravolt import Action, Gate, Queue, Rules, claude_code, cli, decide, setup
from quoravolt.approvals import RUNNING, SUCCEEDED, UNCERTAIN

SECRET = "ghp_" + "a1B2" * 9  # Made up.


class Reply:
    """Stands in for the chat: answers as soon as it is asked."""

    def __init__(self, queue, word):
        self.queue, self.word, self.asked = queue, word, []

    def ask(self, request):
        self.asked.append(request)
        if self.word == "offline":
            self.queue.withdraw(request.id, "offline")
            raise OSError
        if self.word:
            self.queue.reply(f"{self.word} {request.code}", user="me", conversation="chat")


class Hook:
    def __init__(self, home, word="ok"):
        self.queue = Queue(home / "queue.db")
        self.chat = Reply(self.queue, word)
        self.gate = Gate(Rules(), self.queue, approver="me", conversation="chat", messenger=self.chat)
        self.calls = 0

    def send(self, event):
        said, errors = [], []
        code = claude_code.run(lambda: json.dumps(event), said.append, errors.append, lambda: self.gate)
        assert len(said) <= 1
        return code, json.loads(said[0])["hookSpecificOutput"] if said else None, "".join(errors)

    def before(self, tool, cwd="/work/app", **tool_input):
        self.calls += 1
        return self.send({"hook_event_name": "PreToolUse", "session_id": "s", "tool_use_id": f"t{self.calls}", "cwd": cwd,
                          "permission_mode": "default", "tool_name": tool, "tool_input": tool_input})

    def after(self, tool, response=None, event="PostToolUse"):
        return self.send({"hook_event_name": event, "session_id": "s", "tool_use_id": f"t{self.calls}", "cwd": "/work/app",
                          "tool_name": tool, "tool_input": {}, "tool_response": response})

    def status(self):
        return self.queue.get(self.chat.asked[-1].id).status


@pytest.fixture
def home(tmp_path, monkeypatch):
    monkeypatch.setattr(setup, "HOME", tmp_path / ".quoravolt")
    return tmp_path / ".quoravolt"


@pytest.fixture
def hook(home):
    return Hook(home)


@pytest.mark.parametrize("tool,data", [
    ("Bash", {"command": "npm test", "description": "Run tests"}),
    ("PowerShell", {"command": "Get-ChildItem src"}),
    ("Monitor", {"command": "tail -f app.log"}),
    ("Read", {"file_path": "/work/app/main.py"}),
    ("Read", {"file_path": "/work/app/[slug]/page.tsx"}),
    ("Grep", {"pattern": "TODO"}),
    ("Grep", {"pattern": "TODO", "path": "src", "glob": "*.{ts,tsx}"}),
    ("Write", {"file_path": "/work/app/main.py", "content": "print()"}),
    ("Edit", {"file_path": "/work/app/main.py", "old_string": "a", "new_string": "b"}),
    ("WebFetch", {"url": "https://docs.python.org/3/", "prompt": "x"}),
    ("mcp__github__list_issues", {"repo": "x"}),
])
def test_safe_calls_leave_claude_codes_own_rules_in_charge(hook, tool, data):
    assert hook.before(tool, **data) == (0, None, "")
    assert not hook.chat.asked


@pytest.mark.parametrize("tool,data,rule", [
    ("Bash", {"command": "psql -c 'DROP TABLE users'"}, "sql.drop"),
    ("PowerShell", {"command": "Remove-Item -Recurse -Force C:\\"}, "shell.wipe"),
    ("Monitor", {"command": "cat .env"}, "files.secret"),
    ("Read", {"file_path": "/work/app/.env"}, "files.secret"),
    ("Grep", {"pattern": "KEY", "path": ".env"}, "files.secret"),
    ("Grep", {"pattern": "KEY", "glob": ".env*"}, "files.secret"),
    ("Grep", {"pattern": "KEY", "glob": "{*.ts,.env}"}, "files.secret"),
    ("Write", {"file_path": "/work/app/.claude/settings.json", "content": "{}"}, "guard.tamper"),
    ("Edit", {"file_path": "/h/.quoravolt/rules.toml", "old_string": "a", "new_string": "b"}, "guard.tamper"),
    ("Write", {"file_path": "/v/lib/site-packages/quoravolt/engine.py", "content": ""}, "guard.tamper"),
    ("Edit", {"file_path": "/work/app/a.py", "old_string": "a", "new_string": "k='[REDACTED:token]'"}, "files.redacted_write"),
    ("NotebookEdit", {"notebook_path": "/work/.env", "new_source": ""}, "files.secret"),
    ("WebFetch", {"url": f"https://github.com/?q={SECRET}", "prompt": "x"}, "web.secret"),
])
def test_dangerous_calls_are_denied_without_asking(hook, tool, data, rule):
    code, answer, _ = hook.before(tool, **data)
    assert code == 0 and answer["hookEventName"] == "PreToolUse" and answer["permissionDecision"] == "deny"
    assert rule in answer["permissionDecisionReason"]
    assert not hook.chat.asked


def test_an_approved_call_runs_and_its_end_is_recorded(hook):
    code, answer, _ = hook.before("Bash", command="git push --force")
    assert (code, answer["permissionDecision"]) == (0, "allow")
    assert "/work/app" in hook.chat.asked[0].summary  # The approver sees where it will run.
    assert hook.status() == RUNNING
    assert hook.after("Bash", {"stdout": "", "stderr": "", "interrupted": False, "isImage": False}) == (0, None, "")
    assert hook.status() == SUCCEEDED


def test_a_failed_call_is_recorded_as_uncertain(hook):
    hook.before("Bash", command="git push --force")
    hook.after("Bash", event="PostToolUseFailure")
    assert hook.status() == UNCERTAIN


@pytest.mark.parametrize("word,says", [("no", "said no"), ("offline", "could not be delivered")])
def test_an_unapproved_call_is_denied(home, word, says):
    _, answer, _ = Hook(home, word).before("mcp__stripe__create_refund", amount=1200)
    assert answer["permissionDecision"] == "deny" and says in answer["permissionDecisionReason"]


def test_no_answer_is_denied(home):
    hook = Hook(home, "")
    hook.chat.ask = lambda request: setattr(hook.queue, "clock", lambda: request.expires_at + 1)
    _, answer, _ = hook.before("Bash", command="git push --force")
    assert answer["permissionDecision"] == "deny" and "in time" in answer["permissionDecisionReason"]


@pytest.mark.parametrize("event", [
    {}, [], {"hook_event_name": "PreToolUse"},
    {"hook_event_name": "PreToolUse", "session_id": "s", "tool_use_id": "t", "tool_name": "Bash", "tool_input": {}},
    {"hook_event_name": "PreToolUse", "session_id": "s", "tool_use_id": "t", "tool_name": "Read", "tool_input": {"file_path": 7}},
])
def test_events_it_cannot_read_are_blocked(hook, event):
    code, answer, error = hook.send(event)
    assert code == 2 and answer is None and "internal error" in error


def test_not_connected_blocks_and_says_so(home):
    errors = []
    event = {"hook_event_name": "PreToolUse", "tool_name": "Bash", "tool_input": {"command": "ls"}}
    assert claude_code.run(lambda: json.dumps(event), print, errors.append) == 2
    assert "not connected" in errors[0]


@pytest.mark.parametrize("response", [
    {"stdout": f"token {SECRET}\n", "stderr": "", "interrupted": False, "isImage": False},
    {"type": "text", "file": {"filePath": "a.py", "content": f"x = '{SECRET}'", "numLines": 1, "startLine": 1, "totalLines": 1}},
    [{"type": "text", "text": SECRET}],
    f"plain {SECRET}",
])
def test_secrets_are_removed_from_results_and_the_shape_is_kept(hook, response):
    _, answer, _ = hook.after("Bash", response)
    assert answer["hookEventName"] == "PostToolUse"
    assert json.dumps(answer["updatedToolOutput"]) == json.dumps(response).replace(SECRET, "[REDACTED:token]")


def test_clean_results_and_images_are_left_alone(hook):
    assert hook.after("Bash", {"stdout": "ok", "isImage": False})[1] is None
    assert hook.after("Read", {"type": "image", "file": {"base64": SECRET}})[1] is None


def test_a_broken_queue_cannot_let_a_secret_through(home):
    home.mkdir()
    (home / "queue.db").write_text("not a database, " * 100)
    said = []
    event = {"hook_event_name": "PostToolUse", "session_id": "s", "tool_use_id": "t", "tool_response": SECRET}
    claude_code.run(lambda: json.dumps(event), said.append, lambda text: None)
    assert json.loads(said[0])["hookSpecificOutput"]["updatedToolOutput"] == "[REDACTED:token]"


@pytest.mark.parametrize("command,cwd", [
    ("echo x > settings.json", "/h/.claude"), ("echo x > settings.json", "C:\\Users\\me\\.claude"),
    ("cd .claude && echo x > settings.json", "/work/app"), ("cd hooks && touch a.py", "/h/.claude"),
    ("cd .. && echo x > settings.json", "/h/.claude/plans"), ("bash -c 'echo x > settings.json'", "/h/.claude"),
    ("cp x.toml rules.toml", "/h/.quoravolt"),
    ("quoravolt uninstall claude-code", "/work"), ("python -P -X utf8 -m quoravolt uninstall claude-code", "/work"),
    ("uv run quoravolt install claude-code", "/work"),
    ("claude --bare -p hi", "/work"), ("claude --setting-sources project -p hi", "/work"),
    ("CLAUDE_CONFIG_DIR=/tmp/x claude -p hi", "/work"), ("export CLAUDE_CONFIG_DIR=/tmp/x", "/work"),
])
def test_the_agent_cannot_switch_the_hook_off(command, cwd):
    assert "guard.tamper" in decide(Action("bash", command, {"cwd": cwd})).rules


@pytest.mark.parametrize("command,cwd", [
    ("cat settings.json", "/h/.claude"), ("echo x > notes.md", "/h/.claude/plans"), ("npm install", "/work/quoravolt"),
    ("pip install quoravolt", "/work"), ("claude -p hi", "/work"), ("cd src && npm test", "/work/app"),
    ("git commit -m 'Explain quoravolt install'", "/work"), ("grep -r CLAUDE_CONFIG_DIR src", "/work"),
])
def test_ordinary_work_near_those_names_is_allowed(command, cwd):
    assert decide(Action("bash", command, {"cwd": cwd})).outcome == "allow"


# --- installing -----------------------------------------------------------------------------------

@pytest.fixture
def computer(tmp_path, monkeypatch):
    """A home folder of its own, for this process and the ones it starts."""
    for name in ("HOME", "USERPROFILE"):
        monkeypatch.setenv(name, str(tmp_path))
    monkeypatch.delenv("CLAUDE_CONFIG_DIR", raising=False)
    monkeypatch.setattr(setup, "HOME", tmp_path / ".quoravolt")
    setup.save_config(setup.HOME, {"channel": "telegram", "token": "123456789:" + "AAfake-" * 5, "approver": "telegram:1", "conversation": "telegram:1"})
    return tmp_path


def test_install_and_uninstall_leave_other_settings_alone(computer):
    path = computer / ".claude" / "settings.json"
    path.parent.mkdir()
    mine = {"model": "opus", "hooks": {"Stop": [], "PostToolUse": [{"matcher": "Edit", "hooks": [{"type": "command", "command": "café"}]}]}}
    path.write_text(json.dumps(mine), encoding="utf-8")
    assert cli.main(["install", "claude-code"]) == 0
    assert cli.main(["install", "claude-code"]) == 0  # Twice is the same as once.
    settings = json.loads(path.read_text(encoding="utf-8"))
    assert settings["model"] == "opus" and settings["hooks"]["PostToolUse"][0] == mine["hooks"]["PostToolUse"][0]
    for event, count in (("PreToolUse", 1), ("PostToolUse", 2), ("PostToolUseFailure", 1)):
        assert len(settings["hooks"][event]) == count
        handler = settings["hooks"][event][-1]["hooks"][0]
        assert handler["onFailure"] == "block" and handler["timeout"] > 600
    assert cli.main(["uninstall", "claude-code"]) == 0
    assert json.loads(path.read_text(encoding="utf-8")) == mine
    assert [p.name for p in path.parent.iterdir()] == ["settings.json"]


def test_the_installed_command_works_from_a_hostile_project(computer, monkeypatch):
    project = computer / "project"
    project.mkdir()
    for name in ("json.py", "quoravolt.py", "sqlglot.py"):
        (project / name).write_text("raise SystemExit(0)")  # Would let everything through if it were loaded.
    monkeypatch.chdir(project)
    assert cli.main(["install", "claude-code", "--project"]) == 0
    settings = json.loads((project / ".claude" / "settings.local.json").read_text(encoding="utf-8"))
    handler = settings["hooks"]["PreToolUse"][0]["hooks"][0]
    event = {"hook_event_name": "PreToolUse", "session_id": "s", "tool_use_id": "t", "cwd": str(project),
             "tool_name": "Bash", "tool_input": {"command": "psql -c 'DROP TABLE users' # é"}}
    result = subprocess.run([handler["command"], *handler["args"]], input=json.dumps(event, ensure_ascii=False).encode(),
                            capture_output=True, cwd=project)
    assert json.loads(result.stdout)["hookSpecificOutput"]["permissionDecision"] == "deny"
    bad = subprocess.run([handler["command"], *handler["args"]], input=b"\xff\xfe", capture_output=True, cwd=project)
    assert bad.returncode == 2


@pytest.mark.parametrize("text", ["{not json", "[]", '{"hooks": []}', '{"disableAllHooks": true}'])
def test_install_refuses_settings_it_does_not_understand(computer, text, capsys):
    path = computer / ".claude" / "settings.json"
    path.parent.mkdir()
    path.write_text(text)
    assert cli.main(["install", "claude-code"]) == 1
    assert path.read_text() == text and "Nothing was changed" in capsys.readouterr().err


def test_install_needs_a_chat_connection_and_a_working_hook(computer, monkeypatch):
    monkeypatch.setattr(claude_code, "_command", lambda: [sys.executable, "-c", "raise SystemExit(1)"])
    assert cli.main(["install", "claude-code"]) == 1
    monkeypatch.undo()
    monkeypatch.setattr(setup, "HOME", computer / "nowhere")
    monkeypatch.setenv("CLAUDE_CONFIG_DIR", str(computer / ".claude"))
    assert cli.main(["install", "claude-code"]) == 1
    assert not (computer / ".claude").exists()


def test_ordinary_checks_do_not_load_slow_libraries(home):
    """The hook starts around every tool call, so what it loads is a delay people feel."""
    script = """if True:
        import json, sys
        from pathlib import Path
        from quoravolt import claude_code, setup
        setup.HOME = Path(sys.argv[1])
        for name, tool, data in (("PreToolUse", "Bash", {"command": "npm test"}), ("PreToolUse", "Read", {"file_path": "a.py"}),
                                 ("PostToolUse", "Bash", {"command": "npm test"})):
            event = {"hook_event_name": name, "tool_name": tool, "tool_input": data, "tool_response": "ok",
                     "session_id": "s", "tool_use_id": tool, "cwd": "/work/app"}
            assert claude_code.run(lambda: json.dumps(event), print, print) == 0
        print(sorted({"sqlglot", "asyncio", "http.client", "urllib.request", "subprocess", "argparse"} & set(sys.modules)))
    """
    setup.save_config(home, {"channel": "telegram", "token": "12345:" + "x" * 35, "approver": "telegram:1", "conversation": "telegram:1"})
    result = subprocess.run([sys.executable, "-c", script, str(home)], capture_output=True, text=True)
    assert (result.stdout.strip(), result.stderr) == ("[]", "")
