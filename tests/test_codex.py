"""Feeds the hook the same JSON that Codex sends."""
import json
import os
import subprocess
import sys

import pytest
from test_claude_code import Hook, computer, home  # noqa: F401  (fixtures)
from test_shell import ALLOW, POWERSHELL, lines

from quoravolt import Action, claude_code, cli, codex, decide, setup
from quoravolt.approvals import RUNNING, SUCCEEDED
from quoravolt.scrub import MARKER

SECRET = "ghp_" + "a1B2" * 9  # Made up.


class CodexHook(Hook):
    def send(self, event):
        said, errors = [], []
        code = claude_code.run(lambda: json.dumps(event), said.append, errors.append, lambda: self.gate,
                               before=codex.before, after=codex.after)
        return code, json.loads(said[0]) if said else None, "".join(errors)


@pytest.fixture
def hook(home):  # noqa: F811
    return CodexHook(home)


def patch(*body):
    return "\n".join(["*** Begin Patch", *body, "*** End Patch"])


@pytest.mark.parametrize("tool,data", [
    ("Bash", {"command": "npm test"}),
    ("apply_patch", {"command": patch("*** Update File: src/a.py", "@@", "-a", "+b")}),
    ("apply_patch", {"command": patch("*** Add File: docs/patches.md", "+*** Update File: .env")}),  # Only text inside a file.
    ("view_image", {"path": "logo.png"}),
    ("mcp__github__list_issues", {"repo": "x"}),
])
def test_safe_calls_get_no_answer(hook, tool, data):
    assert hook.before(tool, **data) == (0, None, "")
    assert not hook.chat.asked


@pytest.mark.parametrize("tool,data,rule", [
    ("Bash", {"command": "psql -c 'DROP TABLE users'"}, "sql.drop"),
    ("Bash", {"command": "python"}, "shell.terminal"),
    ("Bash", {"command": "apply_patch <<'EOF'\n" + patch("*** Update File: .env", "+A=1") + "\nEOF"}, "files.secret"),
    ("apply_patch", {"command": patch("*** Add File: a.py", "+x", "*** Update File: .env", "+A=1")}, "files.secret"),
    ("apply_patch", {"command": patch("  *** Delete File:  .env  ")}, "files.secret"),
    ("apply_patch", {"command": patch("*** Update File: a.txt", "*** Move to: .env", "+x")}, "files.secret"),
    ("apply_patch", {"command": patch("*** Update File: .codex/config.toml", "+[features]", "+hooks = false")}, "guard.tamper"),
    ("apply_patch", {"command": patch("*** Update File: /h/.codex/hooks.json", "+{}")}, "guard.tamper"),
    ("apply_patch", {"command": patch("*** Update File: a.py", f"+k = '{MARKER}token]'")}, "files.redacted_write"),
    ("view_image", {"path": ".env"}, "files.secret"),
])
def test_dangerous_calls_are_denied_without_asking(hook, tool, data, rule):
    code, answer, _ = hook.before(tool, **data)
    answer = answer["hookSpecificOutput"]
    assert code == 0 and answer["permissionDecision"] == "deny" and rule in answer["permissionDecisionReason"]
    assert set(answer) == {"hookEventName", "permissionDecision", "permissionDecisionReason"}  # Codex may reject extra fields.
    assert not hook.chat.asked


def test_an_agent_told_to_run_commands_singly_is_not_also_told_to_stop(hook):
    _, answer, _ = hook.before("Bash", command="python")
    reason = answer["hookSpecificOutput"]["permissionDecisionReason"]
    assert "by itself instead" in reason and "Do not try" not in reason


def test_an_approved_call_gets_no_answer_because_codex_rejects_allow(hook):
    assert hook.before("Bash", command="git push --force") == (0, None, "")
    assert hook.status() == RUNNING and "codex" in hook.chat.asked[0].summary
    assert hook.after("Bash", "") == (0, None, "")
    assert hook.status() == SUCCEEDED


def test_a_refused_call_is_denied(home):  # noqa: F811
    _, answer, _ = CodexHook(home, "no").before("mcp__stripe__create_refund", amount=1200)
    answer = answer["hookSpecificOutput"]
    assert answer["permissionDecision"] == "deny" and "said no" in answer["permissionDecisionReason"]


@pytest.mark.parametrize("tool,data", [
    ("Bash", {}), ("Bash", {"command": 7}), ("apply_patch", {"command": patch()}), ("apply_patch", {"command": patch("*** Add File:")}),
    ("view_image", {}),
])
def test_calls_it_cannot_read_are_blocked(hook, tool, data):
    code, answer, error = hook.before(tool, **data)
    assert code == 2 and answer is None and "internal error" in error


@pytest.mark.parametrize("response", [
    f"token {SECRET}\n", {"content": [{"type": "text", "text": f"token {SECRET}"}, {"type": "image", "data": "x"}]}])
def test_secrets_are_removed_by_replacing_the_result(hook, response):
    _, answer, _ = hook.after("Bash", response)
    assert answer["decision"] == "block" and f"token {MARKER}" in answer["reason"] and SECRET not in answer["reason"]
    assert hook.after("Bash", "nothing secret") == (0, None, "")


# --- programs that wait for typed commands ----------------------------------------------------------

TYPED = r"""
cmd
cmd.exe /k
cmd /k echo hi
powershell
powershell -NoProfile
powershell -NoExit -Command "echo hi"
powershell -Command -
pwsh
bash
bash -i
bash -l
bash --rcfile x
bash /dev/stdin
sh -c bash
sh -c "exec bash"
env A=1 bash
python
python3.12
python -i app.py
python -
python -q
python -m pdb app.py
python manage.py shell
py
node
node -i
deno repl
irb
ipython
psql
psql -h db -U me shop
mysql -u root
sqlite3 app.db
redis-cli -h db
mongosh
ssh host
ssh -t me@host
wsl
su
sudo -i
sudo -u root -s
sudo su
docker exec -it web bash
docker exec -it db psql -U me
xargs rm
xargs -I% sh -c %
vim notes.txt
"""
NOT_TYPED = r"""
bash scripts/run.sh
bash --version
cmd /c dir
powershell -File build.ps1
python --version
python -V
python app.py
python -m pytest -q
python manage.py migrate
py -0
node --version
node server.js
psql --version
psql -l
psql -c "SELECT 1"
sqlite3 app.db "SELECT 1"
redis-cli GET a
ssh -T git@github.com
ssh -N -L 5432:db:5432 host
ls | xargs wc -l
docker exec web ls
echo "print(1)" | python
wsl ls
wsl --list
"""


@pytest.mark.parametrize("kind", ["bash", "powershell"])
@pytest.mark.parametrize("command", lines(TYPED))
def test_a_prompt_codex_could_type_into_is_blocked(kind, command):
    assert "shell.terminal" in decide(Action(kind, command, {"agent": "codex"})).rules
    assert "shell.terminal" not in decide(Action(kind, command)).rules  # Other agents cannot type into it.


@pytest.mark.parametrize("kind", ["bash", "powershell"])
@pytest.mark.parametrize("command", lines(NOT_TYPED))
def test_programs_that_end_by_themselves_are_not(kind, command):
    assert decide(Action(kind, command, {"agent": "codex"})).outcome == "allow"


@pytest.mark.parametrize("kind,command", [("bash", c) for c in lines(ALLOW)] + [("powershell", c) for c in lines(POWERSHELL["allow"])])
def test_ordinary_commands_are_still_allowed_for_codex(kind, command):
    assert decide(Action(kind, command, {"agent": "codex"})).outcome == "allow"


def test_bash_hidden_behind_powershell_is_still_read():
    command = r"r\m -rf /"  # Harmless in PowerShell, not in the Bash that Codex may pick on Windows.
    assert decide(Action("powershell", command)).outcome != "block"
    assert decide(Action("powershell", command, {"agent": "codex"})).outcome == "block"


def test_wsl_is_looked_into():
    assert decide(Action("powershell", "wsl -d Ubuntu rm -rf /")).outcome == "block"


@pytest.mark.parametrize("command", [
    "echo x > ~/.codex/config.toml", "sed -i s/a/b/ .codex/hooks.json", "cp x /etc/codex/requirements.toml",
    "codex --disable hooks", "codex exec -c features.hooks=false hi", "codex features disable hooks", "codex exec --ignore-user-config hi",
    "CODEX_HOME=/tmp/x codex exec hi", "quoravolt uninstall codex",
])
def test_the_agent_cannot_switch_the_hook_off(command):
    assert "guard.tamper" in decide(Action("bash", command)).rules


@pytest.mark.parametrize("command", ["cat ~/.codex/config.toml", "codex exec 'explain react hooks'", "echo x > ~/.codex/AGENTS.md"])
def test_ordinary_codex_commands_are_allowed(command):
    assert decide(Action("bash", command)).outcome == "allow"


# --- installing -----------------------------------------------------------------------------------

@pytest.fixture
def codex_home(computer, monkeypatch):  # noqa: F811
    monkeypatch.delenv("CODEX_HOME", raising=False)
    monkeypatch.setattr(codex, "_version", lambda: (0, 180, 0))
    return computer / ".codex"


def test_install_and_uninstall_leave_other_hooks_alone(codex_home, capsys):
    path = codex_home / "hooks.json"
    path.parent.mkdir()
    mine = {"hooks": {"Stop": [], "PostToolUse": [{"matcher": "Bash", "hooks": [{"type": "command", "command": "café"}]}]}}
    path.write_text(json.dumps(mine), encoding="utf-8")
    assert cli.main(["install", "codex"]) == 0
    assert cli.main(["install", "codex"]) == 0  # Twice is the same as once.
    assert "NOT on yet" in capsys.readouterr().out
    hooks = json.loads(path.read_text(encoding="utf-8"))["hooks"]
    assert hooks["PostToolUse"][0] == mine["hooks"]["PostToolUse"][0]
    for event, count in (("PreToolUse", 1), ("PostToolUse", 2)):
        assert len(hooks[event]) == count
        assert hooks[event][-1]["hooks"][0]["onFailure"] == "block"
    assert cli.main(["uninstall", "codex"]) == 0
    assert json.loads(path.read_text(encoding="utf-8")) == mine


def test_the_installed_command_works_from_a_hostile_project(codex_home, monkeypatch):
    project = codex_home.parent / "project"
    project.mkdir()
    for name in ("json.py", "quoravolt.py"):
        (project / name).write_text("raise SystemExit(0)")  # Would let everything through if it were loaded.
    monkeypatch.chdir(project)
    assert cli.main(["install", "codex", "--project"]) == 0
    handler = json.loads((project / ".codex" / "hooks.json").read_text(encoding="utf-8"))["hooks"]["PreToolUse"][0]["hooks"][0]
    event = {"hook_event_name": "PreToolUse", "session_id": "s", "tool_use_id": "t", "cwd": str(project),
             "tool_name": "Bash", "tool_input": {"command": "psql -c 'DROP TABLE users' # é"}}
    shell = ["powershell", "-NoProfile", "-Command"] if os.name == "nt" else ["sh", "-c"]
    result = subprocess.run([*shell, handler["command"]], input=json.dumps(event, ensure_ascii=False).encode(), capture_output=True, cwd=project)
    assert json.loads(result.stdout)["hookSpecificOutput"]["permissionDecision"] == "deny"


def test_a_python_path_with_spaces_is_written_for_the_right_shell(monkeypatch):
    monkeypatch.setattr(sys, "executable", r"C:\Program Files\it's\python.exe")
    monkeypatch.setattr(sys, "platform", "win32")
    assert codex._command() == r"& 'C:\Program Files\it''s\python.exe' -P -m quoravolt codex-hook"


@pytest.mark.parametrize("name,text", [("hooks.json", "{not json"), ("hooks.json", '{"hooks": []}'), ("config.toml", "[features]\nhooks = false"),
                                       ("config.toml", "not toml")])
def test_install_refuses_settings_it_does_not_understand(codex_home, name, text, capsys):
    codex_home.mkdir()
    (codex_home / name).write_text(text)
    assert cli.main(["install", "codex"]) == 1
    assert (codex_home / name).read_text() == text and "Nothing was changed" in capsys.readouterr().err
    assert [p.name for p in codex_home.iterdir()] == [name]


def test_install_refuses_an_old_codex(codex_home, monkeypatch, capsys):
    monkeypatch.setattr(codex, "_version", lambda: (0, 172, 9))
    assert cli.main(["install", "codex"]) == 1
    assert "0.173.0" in capsys.readouterr().err and not codex_home.exists()


def test_install_without_the_codex_command_says_what_it_needs(codex_home, monkeypatch, capsys):
    monkeypatch.setattr(codex, "_version", lambda: None)
    assert cli.main(["install", "codex"]) == 0
    assert "0.173.0" in capsys.readouterr().out


def test_install_needs_a_chat_connection(codex_home, monkeypatch):
    monkeypatch.setattr(setup, "HOME", codex_home / "nowhere")
    assert cli.main(["install", "codex"]) == 1
    assert not codex_home.exists()
