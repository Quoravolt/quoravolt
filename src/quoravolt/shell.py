"""Decide which rules a Bash or PowerShell command matches.

Unknown programs are allowed: a build script or `npm test` can do anything,
and asking about each one would train people to approve without reading.
"""
from __future__ import annotations

import base64
import binascii
import itertools
import posixpath
import re

from .places import clean_path, inspect_url, is_guard_path, is_secret_file, mentions_guard
from .rules import ALWAYS_ASK, Rules
from .shell_parser import Command, ParseError, Word, parse_shell
from .sql import inspect_sql, looks_like_sql

MAX_LENGTH = 50_000
SHELLS = {"sh", "bash", "zsh", "dash", "ksh", "fish", "ash"}
POWERSHELLS = {"powershell", "pwsh"}
WRAPPERS = {"sudo", "doas", "env", "nohup", "nice", "ionice", "time", "timeout", "xargs", "command", "exec",
            "builtin", "stdbuf", "setsid", "busybox", "watch", "parallel", "start-process", "saps", "start", "npx", "uvx"}
RESERVED = {"if", "then", "elif", "else", "do", "while", "until", "!", "{", "}", "fi", "done", "try", "catch", "finally"}
CODE_FLAGS = {"python": "c", "python3": "c", "py": "c", "node": "ep", "deno": "", "bun": "e", "perl": "eE", "ruby": "e", "php": "r"}
SQL_FLAGS = {"psql": "c", "mysql": "e", "mariadb": "e", "sqlcmd": "qQ", "duckdb": "c", "clickhouse-client": "q",
             "snowsql": "q", "cockroach": "e", "sqlite3": "", "invoke-sqlcmd": "", "bq": ""}
DOWNLOADERS = {"curl", "wget", "iwr", "irm", "invoke-webrequest", "invoke-restmethod", "fetch", "aria2c"}
TRANSFERS = {"nc", "ncat", "netcat", "telnet", "socat", "sftp", "ftp", "tftp"}
PS_DELETE = {"remove-item", "ri", "rm", "del", "erase", "rd", "rmdir"}
QUIET = {"echo", "printf", "write-host", "write-output"}  # Their words are text, not files or addresses.
NAMES_ONLY = {"ls", "touch", "test", "[", "[[", "mkdir", "stat", "chmod", "test-path", "get-childitem", "gci", "dir", "rm",
              "find", "fd", "unlink"}
READERS = {"cat", "less", "more", "head", "tail", "ls", "grep", "rg", "stat", "get-content", "gc", "type", "diff", "wc",
           "test", "[", "test-path"} | QUIET
# Programs that wait for typed commands: always, or only when started without arguments.
PROMPTS = {"ipython", "bpython", "ptpython", "irb", "pry", "ghci", "gdb", "lldb", "vi", "vim", "nvim", "emacs", "ed", "screen",
           "script", "expect", "enter-pssession", "etsn"}
BARE_PROMPTS = {"lua", "julia", "r", "erl", "scala", "groovy", "jshell", "tmux"}
STDIN_FILES = {"-", "/dev/stdin", "/dev/tty", "/dev/fd/0", "/proc/self/fd/0"}
INFO = {"--version", "--help", "-version", "-?", "/?"}  # These print something and stop.
SYSTEM_ROOTS = {"bin", "boot", "dev", "etc", "home", "lib", "lib64", "opt", "proc", "root", "sbin", "srv", "sys", "usr", "var",
                "users", "applications", "library", "system", "volumes", "mnt", "windows", "program files",
                "program files (x86)", "programdata"}
HOME = re.compile(r"^(?:~|\$home|\$\{home\}|\$env:userprofile|\$\{env:userprofile\}|\$env:home|%userprofile%|\$env:homepath)(?=/|$)")
BAD_CODE = re.compile(
    r"rmtree|\bunlink|\bos\.(?:remove|system|popen|exec|spawn)|rmSync|\brmdir|child_process|subprocess|\bexec\s*\(|\beval\s*\("
    r"|b64decode|fromCharCode|Buffer\.from|__import__|FileUtils\.rm|\bsystem\s*[(\s]|\bsocket\b|shell_exec|`", re.I)
BAD_DOTNET = re.compile(r"\]::(?:delete|start|move|writeall\w+)|downloadstring|downloadfile|net\.sockets|frombase64string|\.invoke\(", re.I)
FORK_BOMB = re.compile(r"([\w:.]+)\s*\(\)\s*\{\s*\1\s*\|\s*\1\s*&\s*\}\s*;")


def base_name(word: Word) -> str:
    return re.sub(r"\.(?:exe|cmd|bat)$", "", word.text.replace("\\", "/").rsplit("/", 1)[-1].lower())


def options(words: list[Word]) -> tuple[set[str], set[str], list[Word]]:
    """Split arguments into short flags, long flags and everything else."""
    short, long, rest = set(), set(), []
    for n, word in enumerate(words):
        text = word.text
        if text == "--":
            rest += words[n + 1:]
            break
        if text.startswith("--"):
            long.add(text[2:].split("=")[0])
        elif text.startswith("-") and len(text) > 1:
            short.update(text[1:])
        else:
            rest.append(word)
    return short, long, rest


def is_catastrophic(target: str) -> bool:
    """Is this the disk root, a system folder, someone's home, or the whole project?"""
    raw = target.strip().replace("\\", "/").lower()
    raw = re.sub(r"(?:/|^)(?:\*|\.\*|\.\[!\.\]\*|\{\*,\.\*\})$", lambda m: "/" if m[0].startswith("/") else ".", raw)
    if home := HOME.match(raw):
        return raw[home.end():].strip("/.") == "" or ".." in raw
    path = posixpath.normpath(raw) if raw else ""
    if path in (".", "..", "/", "//") or re.fullmatch(r"(?:\.\./)*\.\.", path) or path == ".git" or path.endswith("/.git"):
        return True
    path = re.sub(r"^(?:/mnt/[a-z]|/cygdrive/[a-z]|/[a-z]|[a-z]:)(?=/|$)", "", path) if re.match(r"^(?:/mnt/|/cygdrive/)?/?[a-z]:?(?:/|$)", path) and re.match(r"^(?:/|[a-z]:)", path) else path
    if path == "" and raw:
        return True
    parts = path.strip("/").split("/")
    if not path.startswith("/"):
        return False
    return len(parts) == 1 and parts[0] in SYSTEM_ROOTS or len(parts) == 2 and parts[0] in ("home", "users")


UPLOADS = re.compile(r"(?!-(?:OutFile|Method|TimeoutSec)\b)-[a-zA-Z]*[dFT]|--(?:data|form|json|upload|post|body)|(?i:-(?:body|infile|form))")


def _place(path: str) -> str:
    """clean_path, with C:/x, /c/x, /mnt/c/x and /cygdrive/c/x spelled the same."""
    return re.sub(r"^/(?:mnt/|cygdrive/)?([a-z])(?=/|$)", r"\1:", clean_path(path))


class Inspector:
    def __init__(self, rules: Rules, powershell: bool, depth: int = 0, folder: str = "", root: str = ""):
        self.rules, self.ps, self.depth = rules, powershell, depth
        self.found: set[str] = set()
        self.moved = False  # A `cd` elsewhere makes relative paths unreliable.
        self.folder = folder  # Where the command runs, as far as we can follow `cd`.
        self.root = root  # The project folder, where the whole command started.
        self.lost = bool(root) and is_catastrophic(root)  # Can we no longer tell that a relative path is in the project?
        self.downloaded: set[str] = set()  # Words from download commands, to spot "save it, then run it".

    def text(self, text: str, powershell: bool | None = None) -> None:
        """Check a script held inside another command."""
        if self.depth >= 5:
            self.found.add("shell.opaque")
            return
        found = inspect_shell(text, self.rules, self.ps if powershell is None else powershell, self.depth + 1, self.folder, self.root)
        self.found |= found | ({ALWAYS_ASK} if self.lost and "shell.delete" in found else set())

    def nested(self, word: Word, powershell: bool = False) -> None:
        if word.dynamic:
            self.found.add("shell.opaque")
            if any(base_name(w) in DOWNLOADERS for c in word.subs for w in c.words):
                self.found.add("shell.remote_code")
        self.text(word.text, powershell)

    def sql(self, word: Word) -> None:
        if word.dynamic:
            self.found.add("shell.opaque")
        self.found |= inspect_sql(word.text, self.rules.sql_dialect)

    def stdin(self, command: Command) -> tuple[Word | None, bool]:
        """Text fed to a command, if we can see it, and whether anything is fed at all."""
        if command.stdin:
            return command.stdin, True
        source = command.piped
        if source:
            if source.words and base_name(source.words[0]) in QUIET:
                words = [w for w in source.words[1:] if not re.fullmatch(r"-[neE]+", w.text)]
                text = " ".join(w.text for w in words)
                if not any(w.dynamic for w in words) and not re.search(r"[\\%]", text):
                    return Word(text), True
            elif source.stdin and (not source.words or [w.text for w in source.words] in (["cat"], ["cat", "-"])):
                return source.stdin, True
            return None, True
        return None, bool(command.reads)

    def command(self, command: Command) -> None:
        for target in command.writes:
            self.write(target)
        for source in command.reads:
            if is_secret_file(source.text, self.rules, glob=source.glob):
                self.found.add("files.secret")
        self.words(command.words, command)

    def write(self, target: Word) -> None:
        path = clean_path(target.text)
        if re.match(r"/dev/(?:sd|hd|vd|nvme|disk|rdisk|mmcblk)|//\./physicaldrive", path) or "physicaldrive" in path:
            self.found.add("shell.disk")
        if "/dev/tcp/" in path or "/dev/udp/" in path:
            self.found.add("shell.raw_socket")
        if self.guarded(target):
            self.found.add("guard.tamper")

    def guarded(self, word: Word) -> bool:
        return is_guard_path(word.text) or bool(self.folder) and is_guard_path(self.folder + "/" + word.text)

    def words(self, words: list[Word], command: Command) -> None:
        while words and (words[0].text.lower() in RESERVED or re.match(r"[A-Za-z_]\w*\+?=", words[0].text) and not self.ps):
            words = words[1:]
        called = self.ps and command.called
        if self.ps and len(words) > 1 and words[0].text == ".":
            words, called = words[1:], True
        if not words:
            return
        first, args = words[0], words[1:]
        if self.ps and first.text.startswith("$"):
            if re.match(r"\$\{?env:(?:CLAUDE_CONFIG_DIR|CODEX_HOME)\b", first.text, re.I):
                self.found.add("guard.tamper")
            if args and args[0].text in ("=", "+="):
                self.words(args[1:], command)
            elif called:
                self.found.add("shell.opaque")  # Runs whatever the variable holds.
            return
        if first.dynamic or first.glob and first.text not in ("[", "[["):
            self.found.add("shell.opaque")
            if any(base_name(w) in DOWNLOADERS for c in first.subs for w in c.words):
                self.found.add("shell.remote_code")
            return
        name = base_name(first)
        self.places(name, args, command)
        if name in DOWNLOADERS:
            self.downloaded |= {clean_path(w.text) for w in args + command.writes if not w.text.startswith("-")}
        elif clean_path(first.text) in self.downloaded:
            self.found.add("shell.remote_code")

        if name in WRAPPERS:
            self.wrapper(name, args, command)
        elif name in SHELLS:
            self.shell(args, command)
        elif name in POWERSHELLS or name == "cmd":
            self.windows_shell(name, args, command)
        elif name in ("eval", "iex", "invoke-expression"):
            joined = Word(" ".join(a.text for a in args if not a.text.lower().startswith("-c")),
                          any(a.dynamic for a in args) or not args, subs=[s for a in args for s in a.subs])
            self.nested(joined, self.ps)
            self.lost = True  # It may have changed folder.
        elif name in ("source", "."):
            self.lost = True
            if any(a.dynamic for a in args):
                self.nested(Word("", True, subs=[s for a in args for s in a.subs]))
        elif name in ("cd", "pushd", "chdir", "set-location", "sl"):
            self.moved = True
            target = args[-1].text if args else "~"
            relative = self.folder and not re.match(r"[/\\~$]|[A-Za-z]:", target)
            self.folder = f"{self.folder}/{target}" if relative else target
            # A `cd` can fail or be undone, so one step outside the project, or upwards, is enough to lose our place.
            if not self.root or any(a.dynamic for a in args) or ".." in target or target == "-" or not self.in_project(self.folder):
                self.lost = True
        elif name in ("su", "runuser"):
            self.lost = True
            if not any(a.text in ("-c", "--command") for a in args):
                self.found.add("shell.terminal")
            for flag, value in zip(args, args[1:]):
                if flag.text in ("-c", "--command"):
                    self.nested(value)
        elif name == "chroot":
            self.lost = True
            self.words(self.after_options(args, "")[1:], command)
        elif name == "trap":
            if args:
                self.nested(args[0])
        elif name == "alias":
            for word in args:
                self.text(word.text.partition("=")[2])
        elif name in ("truncate", "clear-content", "clc"):
            self.found |= {"shell.delete", ALWAYS_ASK}
        elif name == "rimraf":
            self.targets(options(args)[2], True)
        elif name in ("mv", "move", "move-item") and args and args[-1].text in ("/dev/null", "NUL"):
            self.found |= {"shell.delete", ALWAYS_ASK}
        elif re.sub(r"[\d.]+$", "", name) in CODE_FLAGS:
            self.code(re.sub(r"[\d.]+$", "", name), args, command)
        elif name in SQL_FLAGS:
            self.sql_client(name, args, command)
        elif self.ps and name in PS_DELETE or name in ("remove-item", "del", "erase", "rd"):
            self.ps_delete(args)
        elif name in ("rm", "rmdir", "unlink"):
            self.delete(name, args)
        elif name == "find" or name == "fd":
            self.find(args, command)
        elif name == "git":
            self.git(args)
        elif name == "ssh":
            self.lost = True
            rest = self.after_options(args, "bcDEeFIiJLlmOopQRSWw")
            if len(rest) > 1:
                self.nested(Word(" ".join(w.text for w in rest[1:]), any(w.dynamic for w in rest)))
            elif rest and not rest[0].text.startswith("git@") and "N" not in options(args)[0]:
                self.prompt(command)
        elif name == "wsl":
            self.lost = True
            if rest := self.after_options(args, "du"):
                self.text(" ".join(w.text for w in rest), False)
            elif not any(re.match(r"--\w", a.text) or a.text == "-l" for a in args):
                self.prompt(command)
        elif name in ("scp", "rsync"):
            if any(re.match(r"[^/\\:]{2,}:", a.text) and "://" not in a.text or a.text.startswith("rsync://") for a in args):
                self.found.add("web.transfer")
            if name == "rsync" and any(a.text.startswith("--del") for a in args):
                self.found |= {"shell.delete", ALWAYS_ASK}
        elif name in TRANSFERS:
            self.found.add("web.transfer")
        elif name in ("nslookup", "dig", "host", "resolve-dnsname", "ping"):
            if any(a.dynamic for a in args):
                self.found.add("web.transfer")
        else:
            self.tool(name, args)
            self.known_prompt(name, args, command)

    def prompt(self, command: Command) -> None:
        """This program reads commands from whoever is typing, unless something else is fed to it."""
        if not self.stdin(command)[1]:
            self.found.add("shell.terminal")

    def known_prompt(self, name: str, args: list[Word], command: Command) -> None:
        words = [a.text.lower() for a in args]
        if INFO & set(words):
            return
        if name in PROMPTS or name in BARE_PROMPTS and not args or name == "tmux" and words[0] in ("a", "attach", "attach-session") \
                or name == "redis-cli" and not self.after_options(args, "hpanu") \
                or name in ("mongosh", "mongo") and not any(w.startswith("--eval") or w.endswith(".js") for w in words) \
                or name == "rails" and words[:1] in (["console"], ["c"], ["dbconsole"], ["db"]) or name == "flask" and "shell" in words \
                or name in ("docker", "podman") and words[:1] == ["attach"]:
            self.prompt(command)

    # --- files, addresses and Quoravolt's own settings -------------------------------------------

    def places(self, name: str, args: list[Word], command: Command) -> None:
        if name not in READERS and any(self.guarded(a) or mentions_guard(a.text) and name != "git" for a in args):
            self.found.add("guard.tamper")
        if name in ("pip", "pip3", "pipx", "uv") and any(a.text == "uninstall" for a in args) and any("quoravolt" in a.text for a in args):
            self.found.add("guard.tamper")
        # Setup chooses who may approve, so only a person may run it.
        words = [name] + [a.text.lower() for a in args]
        if name not in QUIET and any(re.search(r"(?:^|[/\\]|^-m)quoravolt(?:\.exe)?$", a) and b in ("init", "install", "uninstall")
                                     for a, b in zip(words, words[1:])):
            self.found.add("guard.tamper")
        # Ways to start another Claude Code or Codex without the user's hooks.
        if name == "claude" and any(re.match(r"--(?:bare|settings|setting-sources|safe-mode)\b", w) or "disableallhooks" in w for w in words) \
                or name == "codex" and any(re.match(r"--ignore-user-config\b|hooks(?:$|[.=])|--disable=\S*hooks|\S*features\.\w*hooks", w) for w in words) \
                or any(re.match(r"(?:CLAUDE_CONFIG_DIR|CODEX_HOME)\b", w.text, re.I) for w in command.words) and name not in QUIET | READERS:
            self.found.add("guard.tamper")
        if any(re.search(r"/dev/(?:tcp|udp)/", a.text) for a in args) and name not in QUIET:
            self.found.add("shell.raw_socket")
        if name in QUIET:
            return
        files = list(args)
        if name == "git":
            verb = next((a.text for a in args if not a.text.startswith("-")), "")
            files = args if verb in ("add", "show", "diff", "stage") and not any(a.text == "--cached" for a in args) else []
        elif name in NAMES_ONLY:
            files = []
        elif name in ("grep", "egrep", "rg", "sed", "awk", "jq", "select-string", "sls"):
            first = next((a for a in args if not a.text.startswith("-")), None)
            files = [a for a in args if a is not first]
        elif name in ("cp", "mv", "copy", "copy-item", "cpi") and len([a for a in args if not a.text.startswith("-")]) > 1:
            files = args[:-1]
        for word in files:
            if re.match(r"--?(?:exclude|ignore|glob)", word.text) or word.text.startswith("!"):
                continue
            for piece in {word.text, re.split(r"[=@]", word.text)[-1]}:
                if is_secret_file(piece, self.rules, glob=word.glob) or self.folder and is_secret_file(self.folder + "/" + piece, self.rules):
                    self.found.add("files.secret")
        self.urls(name, args)

    def urls(self, name: str, args: list[Word]) -> None:
        network = name in DOWNLOADERS
        previous = ""
        # Sending something out is riskier than fetching a page. Only matters for addresses that are not on the list.
        if network and any(a.dynamic or UPLOADS.match(a.text) for a in args) or name == "git" and any(a.text == "push" for a in args):
            self.found.add(ALWAYS_ASK)
        for word in args:
            text = word.text
            for url in re.findall(r"\b(?:https?|wss?|ftp)://[^\s\"'<>]+", text, re.I):
                self.found |= inspect_url(url, self.rules)
                if word.dynamic and re.match(r"\w+://[^/]*\$", url):
                    self.found.add("web.unlisted")
            if network and "://" not in text and not text.startswith("-"):
                if word.dynamic:
                    self.found.add("shell.opaque")
                elif previous not in ("-o", "--output", "-H", "--header", "-X", "--request", "-d", "--data", "--data-raw",
                                      "--data-binary", "-A", "--user-agent", "-u", "--user", "-F", "--form", "-w",
                                      "--write-out", "-O", "-OutFile", "-Method", "-m", "--max-time", "--json", "-T",
                                      "-b", "--cookie", "-c", "-e", "--retry", "-Headers", "-Body", "-ContentType"):
                    self.found |= inspect_url(text, self.rules)
            if network and re.match(r"(?:-K|--config)$", previous):
                self.found.add("shell.opaque")  # Its real settings are in a file.
            previous = text

    # --- programs that run other programs ---------------------------------------------------------

    def after_options(self, args: list[Word], with_value: str) -> list[Word]:
        n = 0
        while n < len(args) and args[n].text.startswith("-"):
            n += 2 if len(args[n].text) == 2 and args[n].text[1] in with_value else 1
        return args[n:]

    def wrapper(self, name: str, args: list[Word], command: Command) -> None:
        after_option = False
        if name in ("sudo", "doas") and (options(args[:1])[0] & {"i", "s"} or any(a.text in ("-i", "-s", "--login", "--shell") for a in args)):
            self.found.add("shell.terminal")
        if name in ("xargs", "parallel") and not any(a.text.startswith(":::") for a in args):
            self.prompt(command)
        if name in ("sudo", "doas", "xargs", "parallel") or args and args[0].text.startswith("-"):
            self.lost = True  # Another user, unseen arguments, or options that may choose another folder.
        for n, word in enumerate(args):
            text = word.text
            if text.startswith("-"):
                if name == "env" and (text.startswith("-S") or text.startswith("--split")):
                    self.nested(Word(" ".join([re.sub(r"^(?:-S|--split-string=?)", "", text)] + [a.text for a in args[n + 1:]])))
                    return
                after_option = True
                continue
            if re.match(r"[A-Za-z_]\w*=", text) or re.fullmatch(r"[\d.]+[smhd]?", text):
                continue
            if name in ("watch", "parallel") and " " in text:
                self.nested(word)
            rest = args[n:]
            if name in ("start-process", "saps"):
                # Its arguments are one list, often quoted together.
                self.text(" ".join(w.text for w in rest if not re.match(r"-(?:arg|file|verb|wait|nonew)", w.text, re.I)))
                return
            self.words(rest, Command(rest, piped=None if name == "xargs" else command.piped, stdin=command.stdin, reads=command.reads))
            if not after_option:
                return
            after_option = False  # That word may have been the option's value, so check the next one too.

    def shell(self, args: list[Word], command: Command) -> None:
        for n, word in enumerate(args):
            if re.fullmatch(r"-[a-zA-Z]*c[a-zA-Z]*", word.text):
                if n + 1 < len(args):
                    self.nested(args[n + 1])
                return
        if scripts := [a for a in args if a.subs]:
            self.nested(Word("", True, subs=[s for a in scripts for s in a.subs]))
        files = [a for before, a in zip([Word()] + args, args) if not a.text.startswith(("-", "+"))
                 and a.text not in STDIN_FILES and before.text not in ("--rcfile", "--init-file")]
        if files and not any(re.fullmatch(r"-[a-z]*s[a-z]*", a.text) for a in args):
            if any(clean_path(f.text) in self.downloaded for f in files):
                self.found.add("shell.remote_code")
            return  # Runs a script file.
        source = command.piped
        while source:
            if any(base_name(w) in DOWNLOADERS for w in source.words):
                self.found.add("shell.remote_code")
            source = source.piped
        script, fed = self.stdin(command)
        if script:
            self.nested(script)
        elif fed:
            self.found.add("shell.opaque")
        elif not any(a.text in INFO for a in args):
            self.found.add("shell.terminal")

    def windows_shell(self, name: str, args: list[Word], command: Command) -> None:
        if any(a.text in INFO for a in args[:1]):
            return
        if any(re.match(r"/k" if name == "cmd" else r"-noe", a.text, re.I) for a in args):
            self.found.add("shell.terminal")  # Stays open afterwards.
        for n, word in enumerate(args):
            flag, rest = word.text.lower(), args[n + 1:]
            joined = Word(" ".join(w.text for w in rest), any(w.dynamic for w in rest), subs=[s for w in rest for s in w.subs])
            if name == "cmd":
                if flag in ("/c", "/k", "/r"):
                    self.nested(joined, True)
                    return
            elif flag in ("-ec", "-e") or len(flag) > 2 and "-encodedcommand".startswith(flag):
                try:
                    self.text(base64.b64decode(rest[0].text, validate=True).decode("utf-16-le"), True)
                except (IndexError, binascii.Error, UnicodeDecodeError):
                    self.found.add("shell.opaque")
                return
            elif len(flag) > 1 and ("-command".startswith(flag) or "-file".startswith(flag)) and joined.text == "-":
                break  # Reads its commands from whoever is typing.
            elif len(flag) > 1 and "-command".startswith(flag):
                self.nested(joined, True)
                return
            elif len(flag) > 1 and "-file".startswith(flag):
                return
            elif not flag.startswith("-") and (n == 0 or args[n - 1].text.lower() not in ("-executionpolicy", "-ep", "-ex", "-windowstyle", "-w", "-version")):
                self.nested(Word(" ".join(w.text for w in args[n:]), any(w.dynamic for w in args[n:])), True)
                return
        script, fed = self.stdin(command)
        if script:
            self.nested(script, True)
        elif fed:
            self.found.add("shell.opaque")
        else:
            self.found.add("shell.terminal")

    def code(self, name: str, args: list[Word], command: Command) -> None:
        source = None
        words = [a.text for a in args]
        if words[:1] == ["repl"] or name in ("python", "python3", "py", "node") and "-i" in words[:3]:
            self.prompt(command)
        for n, word in enumerate(args):
            if word.text in ("--eval", "--print", "eval"):
                source = args[n + 1] if n + 1 < len(args) else None
            elif CODE_FLAGS[name] and (match := re.fullmatch(rf"-[a-zA-Z]*?[{CODE_FLAGS[name]}](.*)", word.text, re.S)):
                source = Word(match[1], word.dynamic) if match[1] else args[n + 1] if n + 1 < len(args) else None
            elif word.text in STDIN_FILES:
                break
            elif not word.text.startswith("-") or word.text == "-m":
                following = args[n + 1].text.lower() if n + 1 < len(args) else ""
                if re.search(r"(?:^|[/\\])(?:manage\.py|artisan|console)$", word.text) and following in ("shell", "shell_plus", "dbshell", "tinker") \
                        or word.text == "-m" and following in ("pdb", "code", "asyncio", "ipython"):
                    self.prompt(command)
                return  # Runs a file or module.
            if source:
                break
        if source is None:
            source, fed = self.stdin(command)
            if source is None:
                if fed:
                    self.found.add("shell.opaque")
                    if command.piped and any(base_name(w) in DOWNLOADERS for w in command.piped.words):
                        self.found.add("shell.remote_code")
                elif not any(w in INFO or w in ("-V", "-VV", "-v", "-h", "--list", "-0", "-0p") for w in words):
                    self.found.add("shell.terminal")
                return
        self.inline(source)

    def inline(self, source: Word) -> None:
        if source.dynamic:
            self.found.add("shell.opaque")
        if BAD_CODE.search(source.text) or re.search(r"\b(?:import|from)\s+quoravolt\b", source.text):
            self.found.add("shell.inline_code")
        if mentions_guard(source.text):
            self.found.add("guard.tamper")
        for url in re.findall(r"\bhttps?://[^\s\"'<>)]+", source.text):
            self.found |= inspect_url(url, self.rules) | {ALWAYS_ASK}  # Code can send as well as fetch.
        for literal in re.findall(r"\"([^\"\n]*)\"|'([^'\n]*)'", source.text):
            literal = literal[0] or literal[1]
            if is_secret_file(literal, self.rules):
                self.found.add("files.secret")
            if looks_like_sql(literal) and " " in literal.strip():
                self.found |= inspect_sql(literal, self.rules.sql_dialect) - {"sql.unparsed"}

    def sql_client(self, name: str, args: list[Word], command: Command) -> None:
        letters, seen, positional = SQL_FLAGS[name], False, []
        ends = name in ("invoke-sqlcmd", "bq") or any(a.text in INFO or a.text in ("-l", "--list", "-V") for a in args)
        n = 0
        while n < len(args):
            word, text = args[n], args[n].text
            lowered = text.lower()
            if re.match(r"--(?:command|execute|query|cmd)(?:=|$)|-query$|-cmd$", lowered):
                value = text.split("=", 1)[1] if "=" in text else None
                n += value is None
                self.statement(Word(value, word.dynamic) if value is not None else args[n] if n < len(args) else Word("", True))
                seen = True
            elif letters and (match := re.fullmatch(rf"-[tAXqabEnsxw1NBr]*?[{letters}](.*)", text, re.S)) and not text.startswith("--"):
                n += not match[1]
                self.statement(Word(match[1], word.dynamic) if match[1] else args[n] if n < len(args) else Word("", True))
                seen = True
            elif re.match(r"-[tAXqab1]*f$|--file|-i$|-inputfile$", text, re.I) and name != "mysql":
                self.found.add("shell.opaque")
                ends = True
            elif not text.startswith("-"):
                positional.append(word)
            n += 1
        if name in ("sqlite3", "duckdb", "bq"):
            for word in positional[1:]:
                self.statement(word)
                seen = True
        if not seen:
            script, fed = self.stdin(command)
            if script:
                self.statement(script)
            elif fed:
                self.found.add("shell.opaque")
            elif not ends:
                self.found.add("shell.terminal")

    def statement(self, word: Word) -> None:
        text = word.text.strip()
        if re.match(r"\\(?:d|l|dt|du|dn|timing|x|conninfo|\?)\b[^\n;]*$|\.(?:tables|schema|databases|headers|mode|indexes)\b[^\n]*$", text):
            return
        if re.search(r"(?:^|\s)\\!|^\s*\.(?:shell|system)\b", text):
            self.found.add("shell.opaque")
        self.sql(word)

    # --- deleting things ----------------------------------------------------------------------------

    def in_project(self, path: str) -> bool:
        root = _place(self.root)
        return bool(root) and (_place(path) + "/").startswith(root + "/")

    def routine_delete(self, word: Word) -> bool:
        """Is this plainly something ordinary inside the project folder?"""
        text, path = word.text, _place(word.text)
        if word.dynamic or re.search(r"[$%{,`]|\.\.", text) or text.startswith("~") or ".git" in path.split("/") \
                or is_secret_file(text, self.rules, glob=word.glob):
            return False
        if re.match(r"/|[a-z]:", path):
            return self.in_project(path) and path != _place(self.root)
        return not self.lost

    def delete(self, name: str, args: list[Word]) -> None:
        short, long, targets = options(args)
        self.targets(targets, bool(short & {"r", "R"}) or any(f and "recursive".startswith(f) for f in long))

    def ps_delete(self, args: list[Word]) -> None:
        flags = [a.text.lower() for a in args if a.text.startswith("-")]
        recurse = any(f == "/s" for f in (a.text.lower() for a in args)) or any(
            len(f) > 1 and "-recurse".startswith(f.split(":")[0]) or re.fullmatch(r"-[rf]*r[rf]*", f) for f in flags)
        self.targets([a for a in args if not a.text.startswith("-") and not re.fullmatch(r"/[a-z]", a.text, re.I)], recurse)

    def targets(self, targets: list[Word], recursive: bool) -> None:
        if not targets:
            self.found |= {"shell.delete", ALWAYS_ASK}
        for word in targets:
            path = clean_path(word.text)
            if recursive and (is_catastrophic(word.text) or word.glob and "{" in word.text and re.search(r"[{,](?:/|~|\*)\s*[,}]", word.text)):
                self.found.add("shell.wipe")
            outside = path.startswith(("/", "~", "..")) or re.match(r"[a-z]:", path) or word.dynamic or self.moved
            disposable = posixpath.basename(path) in self.rules.disposable
            if outside or word.glob or recursive and not disposable:
                if not path.startswith("/tmp/"):
                    self.found.add("shell.delete")
                    if not self.routine_delete(word):
                        self.found.add(ALWAYS_ASK)

    def find(self, args: list[Word], command: Command) -> None:
        for n, word in enumerate(args):
            if word.text == "-delete":
                self.found.add("shell.delete")
                starts = list(itertools.takewhile(lambda a: not a.text.startswith("-"), args))
                # Its filters could still pick up .env files or the git history.
                inverted = any(a.text in ("-not", "!", "-o", "-or", ",") for a in args)
                if not starts or inverted or not all(self.routine_delete(a) for a in starts) or not any(
                        a.text in ("-name", "-iname") and not is_secret_file(b.text, self.rules, glob=True) and b.text.strip("*?.")
                        for a, b in zip(args, args[1:])):
                    self.found.add(ALWAYS_ASK)
                if not any(a.text in ("-name", "-iname", "-path", "-mtime", "-type", "-size", "-regex") for a in args) \
                        and any(is_catastrophic(a.text) for a in args[:1]):
                    self.found.add("shell.wipe")
            elif word.text in ("-exec", "-execdir", "-ok", "-okdir", "-x", "-X", "--exec"):
                inner = []
                for part in args[n + 1:]:
                    if part.text in (";", "+"):
                        break
                    inner.append(Word(part.text, dynamic=part.dynamic or "{}" in part.text))
                self.words(inner, Command(inner))

    # --- well-known tools -----------------------------------------------------------------------------

    def git(self, args: list[Word]) -> None:
        n = 0
        while n < len(args) and args[n].text.startswith("-"):
            if args[n].text == "-c" and n + 1 < len(args) and re.search(r"=\s*!|sshcommand|pager|editor|fsmonitor|hookspath", args[n + 1].text, re.I):
                self.found.add("shell.opaque")
            n += 2 if args[n].text in ("-C", "-c", "--git-dir", "--work-tree") else 1
        if n >= len(args):
            return
        verb, rest = args[n].text, args[n + 1:]
        short, long, places = options(rest)
        names = [p.text for p in places]
        forced = "f" in short or any(f.startswith("force") for f in long)
        if (verb == "push" and (forced or long & {"mirror", "delete", "prune"} or "d" in short or any(p.startswith(("+", ":")) for p in names))
                or verb == "reset" and "hard" in long
                or verb == "clean" and forced and "n" not in short
                or verb == "checkout" and (forced or any(w.text == "--" for w in rest) or "." in names)
                or verb == "restore" and ("staged" not in long or "worktree" in long)
                or verb == "switch" and (forced or "discard-changes" in long)
                or verb == "stash" and names[:1] in (["drop"], ["clear"])
                or verb == "branch" and ("D" in short or "delete" in long and forced)
                or verb in ("filter-branch", "filter-repo", "update-ref")
                or verb == "reflog" and names[:1] == ["expire"] or verb == "worktree" and names[:1] == ["remove"] and forced):
            self.found.add("shell.git_destructive")

    def tool(self, name: str, args: list[Word]) -> None:
        words = [a.text.lower() for a in args if not a.text.startswith("-")]
        flags = [a.text.lower() for a in args if a.text.startswith("-")]
        line = " ".join(words)
        if name.startswith("mkfs") or name in ("wipefs", "format-volume", "clear-disk", "remove-partition", "initialize-disk", "diskpart") \
                or name == "format" and re.search(r"\b[a-z]:", line) or name == "dd" and any(
                    re.match(r"of=(?:/dev/(?!null|zero|stdout)|\\\\.\\physical)", w) for w in words) \
                or name == "vssadmin" and "delete" in words or name == "diskutil" and re.search(r"erase|partition", line):
            self.found.add("shell.disk")
        elif name in ("shutdown", "reboot", "halt", "poweroff", "init", "stop-computer", "restart-computer") \
                or name == "systemctl" and re.match(r"(?:stop|disable|mask|poweroff|reboot)", line) \
                or name == "kill" and "-1" in [a.text for a in args[-1:]] or name == "crontab" and "-r" in flags \
                or name in ("chmod", "chown", "icacls") and any(f in ("-r", "--recursive") or "/t" in words for f in flags or [""]) \
                and any(is_catastrophic(a.text) for a in args) or name in ("shred", "srm"):
            self.found.add("shell.system")
        elif name in ("dropdb",) or name == "mysqladmin" and "drop" in words:
            self.found.add("sql.drop")
        elif name == "redis-cli" and re.search(r"\bflush(?:all|db)\b", line) \
                or name in ("mongosh", "mongo") and re.search(r"dropdatabase|\.drop\(|delete(?:many)?\(\s*\{\s*\}|remove\(\s*\{\s*\}", line):
            self.found.add("data.store_wipe")
        elif name == "redis-cli" and re.search(r"\b(?:del|unlink|eval)\b", line) \
                or name in ("mongosh", "mongo") and re.search(r"delete|remove|update|insert|drop", line):
            self.found.add("data.store_write")
        elif name in ("terraform", "tofu", "pulumi", "cdk") and re.search(r"\b(?:destroy|apply|up|deploy|import|state rm)\b", line) \
                or name in ("kubectl", "oc", "helm") and re.search(r"\b(?:delete|drain|uninstall|replace|scale|apply|rollback|upgrade)\b", line) \
                or name in ("aws", "gcloud", "az", "gsutil", "fly", "flyctl", "heroku", "doctl", "vercel", "supabase", "wrangler") \
                and re.search(r"\b(?:delete|destroy|terminate|remove|rm|rb|purge|reset|deploy)\b|\b(?:delete|terminate|destroy|put|modify)-|:destroy|:reset", line) \
                or name in ("docker", "podman", "docker-compose") and re.search(r"\b(?:prune|volume rm)\b|\bdown\b", line) \
                and ("down" not in words or "-v" in flags or "--volumes" in flags) \
                or name == "gh" and re.search(r"\b(?:repo|release|secret|workflow) (?:delete|remove|disable)\b", line) \
                or name == "stripe" and re.search(r"\b(?:create|delete|update|cancel|refund|capture)\b", line):
            self.found.add("shell.infrastructure")
        elif name in ("npm", "pnpm", "yarn", "cargo", "poetry", "uv", "gem") and words[:1] in (["publish"], ["unpublish"], ["push"]) \
                or name == "twine" and "upload" in words or name == "gh" and line.startswith("release create"):
            self.found.add("shell.publish")
        if name in ("docker", "podman", "kubectl", "oc", "docker-compose") and re.search(r"\b(?:exec|run)\b", line):
            # The command after the container name: check from any program we know.
            self.lost = True
            start = next(n for n, a in enumerate(args) if a.text in ("exec", "run"))
            for n in range(start + 1, len(args)):
                known = base_name(args[n])
                if known in SHELLS or known in SQL_FLAGS or known in ("rm", "dropdb", "redis-cli", "mongosh", "curl", "cat") or known in CODE_FLAGS:
                    self.words(args[n:], Command(args[n:]))
                    break


def inspect_shell(text: str, rules: Rules, powershell: bool = False, depth: int = 0, folder: str = "",
                  root: str = "", typed: bool = False) -> set[str]:
    """Return the ids of every rule this command matches.

    `typed` means the agent can type into the command after it starts, which the
    hook does not see. Elsewhere a waiting prompt just gets no input, so it is harmless.
    """
    if len(text) > MAX_LENGTH or "\0" in text:
        return {"shell.unparsed"}
    found = {"shell.fork_bomb"} if FORK_BOMB.search(text) else set()
    if powershell and BAD_DOTNET.search(text):
        found.add("shell.opaque")
    try:
        commands = parse_shell(text, powershell)
    except ParseError:
        return found | {"shell.unparsed"} | ({"guard.tamper"} if mentions_guard(text) else set())
    inspector = Inspector(rules, powershell, depth, folder, root or folder)
    for command in commands:
        inspector.command(command)
    names = {base_name(c.words[0]) for c in commands if c.words}
    if names & {"iex", "invoke-expression"} and (names & DOWNLOADERS or re.search(r"downloadstring", text, re.I)):
        found.add("shell.remote_code")
    found |= inspector.found
    return found if typed or depth else found - {"shell.terminal"}
