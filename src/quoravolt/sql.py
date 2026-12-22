"""SQL checks. Statements are parsed, not pattern-matched, so comments, odd
spacing and several statements in one string do not hide anything."""
from __future__ import annotations

import logging
import re

import sqlglot
from sqlglot import exp
from sqlglot.errors import SqlglotError

# sqlglot logs a warning whenever it falls back; those cases become "ask" here.
logging.getLogger("sqlglot").setLevel(logging.ERROR)

MAX_LENGTH = 50_000
READS = (exp.Query, exp.Show, exp.Describe, exp.Use, exp.Set, exp.Transaction, exp.Commit, exp.Rollback, exp.Pragma)
WRITES = (exp.Insert, exp.Merge, exp.Create, exp.Alter, exp.Copy, exp.LoadData, exp.Into)
SIDE_EFFECTS = re.compile(
    r"\b(pg_read_\w*file|pg_ls_dir|pg_terminate_backend|pg_cancel_backend|lo_import|lo_export|dblink\w*|"
    r"xp_cmdshell|sp_oacreate|load_file|load_extension|writefile|sys_exec|sys_eval|setval|"
    r"into\s+(?:outfile|dumpfile))\b", re.I)
LOOKS_LIKE_SQL = re.compile(
    r"^(?:\s|--[^\n]*(?:\n|$)|/\*.*?\*/|\()*(select|insert|update|delete|drop|truncate|alter|create|replace|merge|with|"
    r"grant|revoke|call|exec|execute|copy|begin|show|describe|explain|pragma|vacuum|set|use|attach)\b", re.I | re.S)


def looks_like_sql(text: str) -> bool:
    return bool(LOOKS_LIKE_SQL.match(text))


def _matches_everything(where: exp.Expression | None) -> bool:
    """No WHERE, or one with no column in it, such as 1=1 or TRUE."""
    if where is None:
        return True
    condition = where.this.unnest()
    if isinstance(condition, exp.Or):
        return any(_matches_everything(exp.Where(this=side.copy())) for side in condition.flatten())
    if isinstance(condition, exp.EQ) and condition.left == condition.right:
        return True
    return not any(condition.find_all(exp.Column, exp.Subquery, exp.Exists, exp.Placeholder, exp.Parameter))


def _statement(statement: exp.Expression) -> set[str]:
    found = set()
    if isinstance(statement, exp.Command) and str(statement.this).upper() == "SHOW":
        return found
    if not isinstance(statement, READS + WRITES + (exp.Drop, exp.TruncateTable, exp.Delete, exp.Update)):
        # Commands the parser keeps as raw text (GRANT, CALL, EXPLAIN ANALYZE ...).
        found.add("sql.unparsed")
    for node in statement.walk():
        if isinstance(node, exp.Drop):
            whole = str(node.args.get("kind") or "").upper() in {"TABLE", "DATABASE", "SCHEMA"}
            found.add("sql.drop" if whole else "sql.write")
        elif isinstance(node, exp.TruncateTable):
            found.add("sql.truncate")
        elif isinstance(node, exp.Delete):
            found.add("sql.delete_all" if _matches_everything(node.args.get("where")) else "sql.write")
        elif isinstance(node, exp.Update):
            found.add("sql.update_all" if _matches_everything(node.args.get("where")) else "sql.write")
        elif isinstance(node, WRITES):
            found.add("sql.write")
        elif isinstance(node, exp.Command):
            found.add("sql.unparsed")
    return found


def _parse(sql: str, dialect: str | None) -> set[str] | None:
    try:
        statements = sqlglot.parse(sql, read=dialect)
    except (SqlglotError, RecursionError, ValueError):
        return None
    found = set()
    for statement in statements:
        if statement is not None:
            found |= _statement(statement)
    return found


def inspect_sql(sql: str, dialect: str | None = None) -> set[str]:
    """Return the ids of every rule this SQL matches. Empty means read-only."""
    if len(sql) > MAX_LENGTH:
        return {"sql.unparsed"}
    # MySQL runs the contents of /*! ... */, which other parsers treat as a comment.
    executable = re.sub(r"/\*M?!\d*(.*?)\*/", r" \1 ", sql, flags=re.S)
    versions = [sql] if executable == sql else [sql, executable]
    dialects = [dialect]
    # Databases disagree on what ends a string or comment. When the text uses one of those
    # characters and we were not told the database, take the strictest reading.
    if dialect is None and re.search(r"[\\`#$]", sql):
        dialects += ["mysql", "postgres"]
    results = [_parse(text, d) for text in versions for d in dialects]
    parsed = [r for r in results if r is not None]
    found = set().union(*parsed) if parsed else {"sql.unparsed"}
    if SIDE_EFFECTS.search(sql):
        found.add("sql.side_effect")
    return found
