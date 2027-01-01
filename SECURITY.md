# Security

## Report a problem privately

Please do not open a public issue for a security problem. [Send a private report](https://github.com/quoravolt/quoravolt/security/advisories/new) instead. You need a GitHub account, and only the maintainers can see it.

Include:

- the exact command, SQL, file path, URL or tool call
- what Quoravolt decided, and what you expected
- your operating system, Python version and Quoravolt commit
- any rules you changed

Use made-up data. Never include real tokens, passwords or customer details.

Quoravolt is an early project looked after by one person, so there is no guaranteed reply time and no paid bounty.

## What counts

- A risky action that is allowed because it is spelled in an unusual way
- An approval that works for the wrong person, runs the action shown more than once, or covers another session or a high-risk action
- An action that runs after a refusal, a timeout or a crash
- A way to answer someone else's request, or send messages as the bot, through the shared bot's [server](relay)
- A secret in a known format that is not removed where the README says it is

The README lists [known limits](README.md#limits), such as not seeing what a script does once it starts. Those are not security problems by themselves, but a way to make them worse is worth reporting.

If a safe action is blocked or asks too often, a normal [issue](https://github.com/quoravolt/quoravolt/issues) is fine.

## Versions

There are no releases yet. Fixes go to the `main` branch only.
