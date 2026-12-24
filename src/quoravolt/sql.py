"""SQL checks. Statements are parsed, not pattern-matched, so comments, odd
spacing and several statements in one string do not hide anything."""
from __future__ import annotations

import re

MAX_LENGTH = 50_000
SIDE_EFFECTS = re.compile(
    r"\b(pg_read_\w*file|pg_ls_dir|pg_terminate_backend|pg_cancel_backend|lo_import|lo_export|dblink\w*|"
    r"xp_cmdshell|sp_oacreate|load_file|load_extension|writefile|sys_exec|sys_eval|setval|"
    r"into\s+(?:outfile|dumpfile))\b", re.I)
LOOKS_LIKE_SQL = re.compile(
    r"^(?:\s|--[^\n]*(?:\n|$)|/\*.*?\*/|\()*(select|insert|update|delete|drop|truncate|alter|create|replace|merge|with|"
    r"grant|revoke|call|exec|execute|copy|begin|show|describe|explain|pragma|vacuum|set|use|attach)\b", re.I | re.S)


def looks_like_sql(text: str) -> bool:
    return bool(LOOKS_LIKE_SQL.match(text))


def inspect_sql(sql: str, dialect: str | None = None) -> set[str]:
    """Return the ids of every rule this SQL matches. Empty means read-only."""
    if len(sql) > MAX_LENGTH:
        return {"sql.unparsed"}
    from .sql_parser import parse  # Here because it takes longer to load than everything else together.

    # MySQL runs the contents of /*! ... */, which other parsers treat as a comment.
    executable = re.sub(r"/\*M?!\d*(.*?)\*/", r" \1 ", sql, flags=re.S)
    versions = [sql] if executable == sql else [sql, executable]
    dialects = [dialect]
    # Databases disagree on what ends a string or comment. When the text uses one of those
    # characters and we were not told the database, take the strictest reading.
    if dialect is None and re.search(r"[\\`#$]", sql):
        dialects += ["mysql", "postgres"]
    results = [parse(text, d) for text in versions for d in dialects]
    parsed = [r for r in results if r is not None]
    found = set().union(*parsed) if parsed else {"sql.unparsed"}
    if SIDE_EFFECTS.search(sql):
        found.add("sql.side_effect")
    return found
