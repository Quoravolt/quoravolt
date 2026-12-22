"""Split Bash or PowerShell text into the commands it would run.

This is a reader for safety checks, not a full shell. Commands nested in
$(...), backticks, <(...) and blocks are all collected. Anything it cannot
follow raises ParseError, which callers treat as "ask a person".
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field


class ParseError(ValueError):
    pass


@dataclass
class Word:
    text: str = ""
    dynamic: bool = False  # Contains a variable or command output, unknown until it runs.
    glob: bool = False     # Contains an unquoted wildcard or brace list.
    subs: list["Command"] = field(default_factory=list)


@dataclass
class Command:
    words: list[Word] = field(default_factory=list)
    writes: list[Word] = field(default_factory=list)
    reads: list[Word] = field(default_factory=list)
    stdin: Word | None = None          # Heredoc or <<< text.
    piped: "Command | None" = None     # The command whose output feeds this one.
    called: bool = False               # PowerShell's & operator came first.


REDIRECT = re.compile(r"(?:\d+(?=[<>])|\*(?=>)|&(?=>))?(<<<|<<-?|<>|<&|<\(|>\(|>>|>\||>&|>|<)")
VARIABLE = re.compile(r"\$(?:\w+(?::\w+)?|[@*#?!$-])")


class Parser:
    def __init__(self, text: str, powershell: bool = False):
        self.text, self.ps, self.i = text.replace("\r\n", "\n"), powershell, 0
        self.all: list[Command] = []
        self.heredocs: list[tuple[Command, str, bool, bool]] = []
        self.stops = " \t\n;&|()<>" + ("{}," if powershell else "")

    def run(self) -> list[Command]:
        self.block("")
        if self.heredocs:
            raise ParseError("heredoc without a body")
        return self.all

    def at(self, value: str) -> bool:
        return self.text.startswith(value, self.i)

    def until(self, value: str, start: int) -> int:
        end = self.text.find(value, start)
        if end < 0:
            raise ParseError(f"missing {value}")
        return end

    def block(self, closer: str) -> list[Command]:
        found: list[Command] = []
        command, source = Command(), None

        def finish(pipe: bool = False) -> None:
            nonlocal command, source
            command.piped = source
            if command.words or command.writes or command.reads or command.stdin:
                found.append(command)
                self.all.append(command)
                source = command if pipe else None
            else:
                source = source if pipe else None
            command = Command()

        while True:
            if self.i >= len(self.text):
                if closer:
                    raise ParseError(f"missing {closer}")
                finish()
                return found
            c = self.text[self.i]
            if closer and c == closer:
                self.i += 1
                finish()
                return found
            if c in " \t" or c == "," and self.ps:
                self.i += 1
            elif self.ps and self.at("<#"):
                self.i = self.until("#>", self.i) + 2
            elif c == "#":
                end = self.text.find("\n", self.i)
                self.i = len(self.text) if end < 0 else end
            elif c == "\n":
                self.i += 1
                if self.heredocs:
                    self.read_heredocs()
                # In PowerShell a line may start with the pipe that continues the last one.
                finish(pipe=self.ps and re.match(r"\s*\|(?!\|)", self.text[self.i:]) is not None)
            elif match := REDIRECT.match(self.text, self.i):
                self.redirect(command, match)
            elif self.at("&&") or self.at("||"):
                self.i += 2
                finish()
            elif c == "|":
                self.i += 2 if self.at("|&") else 1
                finish(pipe=True)
            elif c in ";&()" or self.ps and c in "{}":
                self.i += 1
                finish()
                command.called = c == "&"
            else:
                command.words.append(self.word())

    def redirect(self, command: Command, match: re.Match[str]) -> None:
        kind = match[1]
        self.i = match.end()
        if kind in ("<(", ">("):
            command.words.append(Word("<(...)", dynamic=True, subs=self.block(")")))
            return
        while self.i < len(self.text) and self.text[self.i] in " \t":
            self.i += 1
        start = self.i
        target = self.word()
        if self.i == start:
            raise ParseError("redirect without a target")
        if kind.startswith("<<") and kind != "<<<":
            quoted = any(q in self.text[start:self.i] for q in "'\"\\")
            self.heredocs.append((command, target.text, kind == "<<-", quoted))
        elif kind == "<<<":
            command.stdin = target
        elif kind.startswith(">") or kind == "<>":
            if not (kind == ">&" and re.fullmatch(r"\d+|-", target.text)):
                command.writes.append(target)
        elif kind == "<":
            command.reads.append(target)

    def read_heredocs(self) -> None:
        for command, end_word, strip_tabs, quoted in self.heredocs:
            lines = []
            while True:
                if self.i >= len(self.text):
                    raise ParseError("heredoc without an end")
                end = self.text.find("\n", self.i)
                end = len(self.text) if end < 0 else end
                line = self.text[self.i:end]
                self.i = end + 1
                line = line.lstrip("\t") if strip_tabs else line
                if line == end_word:
                    self.i = end  # Leave the newline, which ends the command.
                    break
                lines.append(line)
            body = Word("\n".join(lines))
            if not quoted:
                inner = Parser(body.text)
                body = Word()
                inner.expand(body, "")
                self.all += inner.all
            command.stdin = body
        self.heredocs = []

    def word(self) -> Word:
        word = Word()
        while self.i < len(self.text):
            c = self.text[self.i]
            if c in self.stops:
                break
            if self.ps and c == "@" and self.text[self.i + 1:self.i + 3] in ("'\n", '"\n'):
                quote = self.text[self.i + 1]
                end = self.until("\n" + quote + "@", self.i + 2)
                body = self.text[self.i + 3:end]
                word.text += body
                word.dynamic |= quote == '"' and "$" in body
                if quote == '"' and "$(" in body:
                    raise ParseError("command inside a here-string")
                self.i = end + 3
            elif c == ("`" if self.ps else "\\"):
                if self.text[self.i + 1:self.i + 2] != "\n":
                    word.text += self.text[self.i + 1:self.i + 2]
                self.i += 2
            elif c == "'":
                end = self.until("'", self.i + 1)
                word.text += self.text[self.i + 1:end]
                self.i = end + 1
                if self.ps and self.at("'"):
                    word.text += "'"
                    continue  # '' inside a string: carry on from the second quote.
            elif c == '"':
                self.i += 1
                self.expand(word, '"')
            elif c == "$":
                self.dollar(word, quoted=False)
            elif c == "`":
                self.backtick(word)
            else:
                word.glob |= c in "*?[" or c == "{" and not self.ps
                word.text += c
                self.i += 1
        return word

    def expand(self, word: Word, closer: str) -> None:
        """Read double-quoted text, where variables and commands still run."""
        escape = "`" if self.ps else "\\"
        while True:
            if self.i >= len(self.text):
                if closer:
                    raise ParseError("missing closing quote")
                return
            c = self.text[self.i]
            if closer and c == closer:
                self.i += 1
                if self.ps and self.at(closer):
                    word.text += closer
                    self.i += 1
                    continue
                return
            if c == escape:
                following = self.text[self.i + 1:self.i + 2]
                if self.ps or following in ("$", "`", '"', "\\"):
                    word.text += following
                elif following != "\n":
                    word.text += c + following
                self.i += 2
            elif c == "$":
                self.dollar(word, quoted=True)
            elif c == "`":
                self.backtick(word)
            else:
                word.text += c
                self.i += 1

    def dollar(self, word: Word, quoted: bool) -> None:
        if self.at("$(("):
            end = self.text.find("))", self.i)
            if end > 0 and not re.search(r"\$\(|`", self.text[self.i + 3:end]):
                word.text += self.text[self.i:end + 2]
                word.dynamic = True
                self.i = end + 2
                return
        if self.at("$("):
            self.i += 2
            word.subs += self.block(")")
            word.text += "$(...)"
            word.dynamic = True
        elif self.at("${"):
            end = self.until("}", self.i)
            inside = self.text[self.i:end + 1]
            if "$(" in inside or "`" in inside:
                raise ParseError("command inside a variable")
            word.text += inside
            word.dynamic = True
            self.i = end + 1
        elif not self.ps and not quoted and self.at("$'"):
            match = re.compile(r"\$'((?:[^'\\]|\\.)*)'", re.S).match(self.text, self.i)
            if not match:
                raise ParseError("missing closing quote")
            try:
                word.text += match[1].encode("latin-1", "backslashreplace").decode("unicode_escape")
            except UnicodeDecodeError:
                raise ParseError("unreadable escape") from None
            self.i = match.end()
        elif not self.ps and not quoted and self.at('$"'):
            self.i += 1
        elif match := VARIABLE.match(self.text, self.i):
            word.text += match[0]
            word.dynamic = word.dynamic or not (self.ps and match[0].lower() in ("$true", "$false", "$null"))
            self.i = match.end()
        else:
            word.text += "$"
            self.i += 1

    def backtick(self, word: Word) -> None:
        match = re.compile(r"`((?:[^`\\]|\\.)*)`", re.S).match(self.text, self.i)
        if not match:
            raise ParseError("missing closing backtick")
        inner = Parser(re.sub(r"\\([`\\$])", r"\1", match[1]))
        word.subs += inner.block("")
        self.all += inner.all
        word.text += "$(...)"
        word.dynamic = True
        self.i = match.end()


def parse_shell(text: str, powershell: bool = False) -> list[Command]:
    try:
        return Parser(text, powershell).run()
    except RecursionError:
        raise ParseError("nested too deeply") from None
