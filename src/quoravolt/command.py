"""How to write a Quoravolt command so that it works on this person's computer."""
from __future__ import annotations

import os
import shutil
import sys
from pathlib import Path


def command(rest: str) -> str:
    """`python -m quoravolt` users may not have a plain `quoravolt`, so repeat the form they used."""
    started = Path(sys.argv[0])
    if (started.parent.name, started.name) != ("quoravolt", "__main__.py"):
        return f"quoravolt {rest}"
    program = sys.orig_argv[0]
    for name in ("python", "python3"):  # PowerShell passes the full path, so look up which name leads to it.
        if program == name or os.path.normcase(shutil.which(name) or "") == os.path.normcase(program):
            return f"{name} -m quoravolt {rest}"
    return f"{'py' if sys.platform == 'win32' else 'python3'} -m quoravolt {rest}"
