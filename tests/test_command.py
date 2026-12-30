import sys

import pytest

from quoravolt import cli
from quoravolt.command import command


STORE = "C:\\WindowsApps\\python.exe"


@pytest.mark.parametrize("started,program,found,platform,expected", [
    ("/bin/quoravolt", "/usr/bin/python3", {}, "linux", "quoravolt test"),
    ("/lib/quoravolt/__main__.py", "python", {}, "win32", "python -m quoravolt test"),
    ("/lib/quoravolt/__main__.py", STORE, {"python": STORE}, "win32", "python -m quoravolt test"),
    # Started with py, while plain python opens the Microsoft Store.
    ("/lib/quoravolt/__main__.py", "C:\\Python315\\python.exe", {"python": STORE}, "win32", "py -m quoravolt test"),
    ("/lib/quoravolt/__main__.py", "python3", {}, "linux", "python3 -m quoravolt test"),
    ("/lib/pytest/__main__.py", "python", {}, "linux", "quoravolt test"),
])
def test_suggested_commands_match_how_it_was_started(monkeypatch, started, program, found, platform, expected):
    monkeypatch.setattr(sys, "argv", [started])
    monkeypatch.setattr(sys, "orig_argv", [program])
    monkeypatch.setattr(sys, "platform", platform)
    monkeypatch.setattr("shutil.which", found.get)
    assert command("test") == expected


def test_no_command_shows_help(capsys):
    assert cli.main([]) == 2
    assert "Start with: quoravolt init" in capsys.readouterr().out
