# Quoravolt

Checks what an AI agent is about to do, before it happens: **allow** it, **ask** a person, or **block** it.

> **Early development.** The rule engine works today. Approvals by Telegram and Slack, the Claude Code hook and the MCP proxy are not built yet, so nothing is protected automatically.

The rules are ordinary code, not an AI model, so a prompt cannot talk them out of a decision.

## Try it

Needs Python 3.11 or newer.

```bash
git clone https://github.com/quoravolt/quoravolt
pip install ./quoravolt
```

`check` only reports a decision. It never runs the command.

```console
$ quoravolt check "npm test"
ALLOW  No rule matched

$ quoravolt check "git push --force"
ASK  Can discard commits or uncommitted work  [shell.git_destructive]

$ quoravolt check "psql -c 'DROP TABLE customers'"
BLOCK  Drops a table, schema or database  [sql.drop]
```

Use `--kind` for PowerShell, SQL, file reads and writes, URLs and tools:

```bash
quoravolt check --kind sql "DELETE FROM users"
quoravolt check --kind tool create_refund --args '{"amount": 1200}' --rules quoravolt.example.toml
```

The exit code is 0 for allow, 10 for ask and 20 for block. `quoravolt scrub` removes secrets from any text you pipe into it.

## From Python

```python
from quoravolt import Action, decide

decision = decide(Action("sql", "DROP TABLE customers"))
print(decision.outcome, decision.reason)
```

## What it checks

- **SQL:** dropped or emptied tables, and deletes or updates without a real `WHERE`, are blocked. Other changes ask.
- **Shell:** wiping system, home or whole project folders, formatting disks, and piping downloads into a shell are blocked. Other recursive deletes, force pushes and infrastructure changes ask. Build folders such as `node_modules` are allowed.
- **Files:** `.env`, private keys and credential files are blocked.
- **Web:** URLs carrying secrets are blocked. Domains not on your list ask.
- **Tools:** read-only names are allowed. Others ask, unless you set a rule or an amount limit.

`quoravolt rules` lists every rule. Change them with a TOML file: see [quoravolt.example.toml](quoravolt.example.toml).

## Limits

Quoravolt is an extra layer, not a sandbox.

- It judges the command it is shown. It cannot see what a script, `npm test` or a compiled program does once it starts.
- An agent with another way to reach your database or network can go around it.
- A determined attacker may find a spelling the rules do not know. Please report any you find.

Give agents limited database accounts and keep backups as well.

## Development

```bash
pip install -e ".[dev]"
pytest
```

Install [pre-commit](https://pre-commit.com) and run `pre-commit install` to scan for secrets before each commit.

Licensed under [Apache 2.0](LICENSE).
