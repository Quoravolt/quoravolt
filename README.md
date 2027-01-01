<h1>
  <picture>
    <source media="(prefers-color-scheme: dark)" srcset="brand/logo/quoravolt-logo-on-dark.svg">
    <img src="brand/logo/quoravolt-logo-on-light.svg" alt="Quoravolt" width="320">
  </picture>
</h1>

**A deterministic pre-execution firewall for Claude Code, Codex (early), MCP servers and Python agents.** It blocks destructive shell and SQL commands, keeps agents out of `.env` files, removes known secret formats from tool results, and holds risky actions until you approve them on Telegram or Slack with a one-time code.

**[Join the Quoravolt Cloud waitlist](https://quoravolt.in)**

The rules are ordinary code, not an AI model, so a prompt cannot talk them out of a decision.

> Quoravolt is an early release. See [what has been tested](#what-has-been-tested) and [its limits](#limits).

## Try it

![A terminal beside a Telegram chat. Quoravolt blocks rm -rf / and DROP TABLE customers, then sends a test refund to Telegram, where it is approved.](site/public/demo.gif)

*Recreated from Quoravolt's real output. `rm -rf /` and `DROP TABLE` are blocked outright. Only actions that need a decision reach your chat.*

Needs Python 3.11 or newer, and [Git](https://git-scm.com/downloads).

**Windows:**

```powershell
py -m pip install "git+https://github.com/quoravolt/quoravolt"
py -m quoravolt check "npm test"
```

On Windows, type `py -m quoravolt` wherever this page says `quoravolt`. The short form only works if Python's `Scripts` folder is on your `PATH`, and plain `python` may open the Microsoft Store instead. Keep the `-m`: without it, Python looks for a file called `quoravolt`.

**macOS and Linux:**

```bash
python3 -m pip install "git+https://github.com/quoravolt/quoravolt"
quoravolt check "npm test"
```

If `quoravolt` is not found, use `python3 -m quoravolt`.

`check` only reports a decision. It never runs the command.

```console
$ quoravolt check "npm test"
ALLOW  No rule matched

$ quoravolt check "git push --force"
ASK  Can discard commits or uncommitted work  [shell.git_destructive]

$ quoravolt check "psql -c 'DROP TABLE customers'"
BLOCK  Drops a table, schema or database  [sql.drop]
```

Use `--kind` for PowerShell, SQL, file reads and writes, URLs and tools. The second example needs [quoravolt.example.toml](quoravolt.example.toml) saved in your current folder:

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

## Approvals

When an action needs a person, it waits in a local SQLite file with a short code. The approver replies `ok 4F2A` or `no 4F2A`.

Connect Telegram or Slack, one at a time. Connecting one replaces the other.

**Telegram, with the shared Quoravolt bot:**

1. Run `quoravolt init`. It opens [@QuoravoltBot](https://t.me/QuoravoltBot) in Telegram.
2. Press **Start**, then confirm your name in the terminal.
3. Run `quoravolt test` to send yourself a pretend request.

You answer with the **Approve** and **Deny** buttons, or by typing the reply. Send the bot `/stop` to disconnect all your computers.

Requests pass through a small server run by the Quoravolt project, with known secret formats removed first. It passes the text on to Telegram without storing it. It does keep your Telegram user and chat number, a fingerprint of your computer's token, and each request's code and answer for about an hour after it expires. The server sleeps when unused, so the first request after a quiet spell can take a minute to arrive. Someone who broke into that server could read passing requests and approve ones that ask, but not ones your rules block. If that is not acceptable, use your own bot. The server's code is in [relay](relay).

**Telegram, with your own bot:** nothing passes through a Quoravolt server.

1. In Telegram, message [@BotFather](https://t.me/BotFather), send `/newbot`, and copy the token. Use a new bot just for this.
2. Run `quoravolt init --own-bot` and follow the steps. Your token stays on this computer, in `.quoravolt` in your home folder.
3. Run `quoravolt test` to send yourself a pretend request.

**Slack:** you create a private app in your own workspace. Some workspaces need an admin to allow it.

1. Run `quoravolt init --channel slack`. Your browser opens Slack's "create an app" page, already filled in.
2. Choose your workspace, create the app and install it.
3. Under **OAuth & Permissions**, copy the **Bot User OAuth Token** and paste it into the terminal.
4. In Slack, open the app's **Messages** tab and send it the `pair` message shown in the terminal.
5. Run `quoravolt test`.

Reply in Slack as a new message, not in a thread. The app can only send messages and see its own direct messages. Quoravolt reads that chat every 3 seconds while a request is waiting.

However you connect, the request itself, with known secret formats removed, passes through Telegram's or Slack's servers.

How it behaves:

- An approval runs the action shown once, and only counts from the chosen person in the chosen chat.
- It also allows **routine** actions in the same session for the next 10 minutes, without asking again: deleting ordinary files inside the project folder, adding or updating database rows, opening sites that are not on your list, and tools with names like `create_page` or `update_issue`.
- Everything else still asks each time, including anything near secrets, deleting outside the project, force pushes and lost git work, infrastructure, releases, uploads, deleting database rows or changing its structure, money, access, sending messages, hidden or unreadable commands, limits, and your own `[[tool]]` rules. Blocked actions stay blocked.
- Replying no to any request in that session ends the 10 minutes early. To change the length, or turn it off with 0, set `window_minutes` under `[approvals]` in your rules.
- No reply within 5 minutes means no. An approved action must start within a minute.
- If a program crashes partway through an approved action, that action is never repeated by itself.
- More than 50 actions in a minute, or an hourly total over your limit, pauses the agent and asks once.

## Claude Code

Needs Claude Code 2.1.295 or newer, and a chat connection from the section above.

```bash
quoravolt install claude-code            # everywhere on this computer
quoravolt install claude-code --project  # only in the current folder
```

Then start a new Claude Code session.

### Check that it works

Make an empty folder outside any Git project, and add a file called `.env` containing `TEST=not-a-secret`. Open a new Claude Code session there and ask Claude to:

1. **Read `.env`.** It should be blocked, and Claude should tell you why.
2. **Run `git push --force`.** A request should reach your chat. Deny it, and the command should not run. There is nothing to push in that folder anyway.

If Claude reads the file, or no request arrives, Quoravolt is not checking that session. Make sure the session is new and Claude Code is recent enough. Claude may also decline by itself, so look for Quoravolt's name in the reason.

### What happens on each call

- **Before** each shell command, file read or write, content search, web fetch and MCP tool call, Quoravolt checks it. Safe calls go on to Claude Code's normal permission rules. Risky ones wait for your reply in chat. Blocked ones never run, and Claude is told why.
- **After** each call, known secret formats are removed from the result before Claude sees it. Error text from a failed command, and anything you type yourself, cannot be cleaned.
- If Quoravolt crashes or cannot start, the call is blocked.
- It also works in Claude Code's "bypass permissions" mode: in a hands-on test on Windows, blocking, approvals and secret removal all still worked. That mode turns off Claude Code's own prompts, so whatever Quoravolt allows runs straight away.
- Each check starts a small Python program, which adds roughly 0.15 seconds before and after a call, or a little more when the command contains SQL.

`quoravolt uninstall claude-code` (with `--project` if you used it) takes it out again. If you removed Python or Quoravolt first and Claude Code now blocks everything, delete the entries containing `quoravolt` from the settings file that `install` printed.

## Codex (early)

Needs Codex 0.173.0 or newer, and a chat connection from the section above.

```bash
quoravolt install codex            # everywhere on this computer
quoravolt install codex --project  # only in the current folder
```

**Then turn it on inside Codex.** Codex skips a new hook until you trust it, and runs everything unchecked until then:

1. Start a new Codex session in a terminal.
2. Type `/hooks`, look at the Quoravolt entries and trust them.

Do this again if Codex says the hook changed. To check that it works, make an empty folder outside any Git project, start Codex there and ask it to run `git push --force`. A request should reach your chat. Deny it, and the command should not run.

What is checked: shell commands, file edits, images it opens and MCP tools, also in Codex's full-access mode. What is different from Claude Code:

- **Programs that wait for typed commands are blocked**, such as plain `cmd`, `bash`, `python` or `psql`. Codex can type into them without the hook seeing it. Codex is told to run each command by itself instead. To change this, set `"shell.terminal"` under `[outcomes]` in your rules file.
- Codex may still show its own approval prompt after you approve in chat.
- When a result contains a known secret format, Codex gets a cleaned copy as a message instead of the normal result. Newer models may see that as an error, so the message says the action already ran.
- Codex's built-in web search is not checked.
- Each check adds roughly half a second before and after a call on Windows.

`quoravolt uninstall codex` (with `--project` if you used it) takes it out again.

## Other agents through MCP

Any MCP client that starts local (stdio) servers can use Quoravolt. Put it in front of the server's own command:

```json
{
  "mcpServers": {
    "stripe": {
      "command": "quoravolt",
      "args": ["mcp", "--name", "stripe", "--", "npx", "-y", "your-mcp-server"]
    }
  }
}
```

- On Windows, if plain `quoravolt` does not work in your terminal, use `"command": "py"` and start `args` with `"-m", "quoravolt", "mcp"`.
- The agent sees the same tools. Risky calls wait for your reply, and known secret formats are removed from results.
- In your rules, the tools are called `mcp__stripe__create_refund` and so on, using the name you gave.
- Some clients give up on a call after a minute or so. If that happens, the request is withdrawn and does not run.
- Only that server's tools and local files it reads are checked, not the client's own shell or file tools. Servers reached by web address are not supported.
- In Claude Code, use either this or the hook, or you will be asked twice.

The [examples](examples) folder has a pretend shop server, ready to open in Claude Code. If plain `python` does not work on your computer, change it to `py` (Windows) or `python3` in both places in `examples/.mcp.json`.

## Python agents

```python
from quoravolt import NotAllowed, guard

@guard
def create_refund(customer: str, amount: float): ...
```

Each call is checked first, and waits if it needs approval. If it is refused, the function does not run and `NotAllowed` is raised with a reason you can show the agent. It works on `async` functions too. Your `[[tool]]` rules match the function's name, or the one you set with `@guard(name="...")`. Results are returned as they are, with nothing removed.

## What has been tested

- **Tried by hand, with little everyday use so far:** the Claude Code hook, and Telegram approvals through your own bot or the shared one.
- **Tried only with sample programs:** the MCP proxy and `@guard`.
- **Tried only with scripted tests:** the Codex hook. Codex 0.180.0 on Windows ran it correctly, but with a stand-in for the AI model and for the chat. Codex's trust screen, its desktop app, its subagents, macOS and Linux have not been tried.
- **Tried briefly in one real workspace:** Slack. Connecting, approving and refusing worked.

## Limits

Quoravolt is an extra layer, not a sandbox.

- In Claude Code and Codex, only the kinds of calls listed above are checked.
- In Codex, a program Quoravolt does not recognise as waiting for typed commands could still be typed into, unchecked.
- It judges the command it is shown. It cannot see what a script, `npm test` or a compiled program does once it starts.
- An agent that can edit its own MCP settings can take the proxy out.
- An agent with another way to reach your database or network can go around it.
- It runs as you, on your computer. Its rules stop an agent from editing the approval file, but a hidden script could still do it.
- A determined attacker may find a spelling the rules do not know. Please [report any you find privately](SECURITY.md).

Give agents limited database accounts and keep backups as well.

## Development

```bash
git clone https://github.com/quoravolt/quoravolt
cd quoravolt
pip install -e ".[dev]"
pytest
```

Install [pre-commit](https://pre-commit.com) and run `pre-commit install` to scan for secrets before each commit.

Licensed under [Apache 2.0](LICENSE).
