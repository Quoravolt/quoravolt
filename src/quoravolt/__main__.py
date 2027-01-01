import sys

if sys.argv[1:] == ["hook"]:  # Runs around every tool call, so skip loading the other commands.
    from .claude_code import main
elif sys.argv[1:] == ["codex-hook"]:
    from .codex import main
else:
    from .cli import main

raise SystemExit(main())
