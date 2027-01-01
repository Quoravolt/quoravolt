"""The part of the SQL checks that needs sqlglot. Loading it is slow, so sql.py does that only for real SQL."""
from __future__ import annotations

import logging

import sqlglot
from sqlglot import exp
from sqlglot.errors import SqlglotError

from .rules import ALWAYS_ASK

# sqlglot logs a warning whenever it falls back; those cases become "ask" here.
logging.getLogger("sqlglot").setLevel(logging.ERROR)

READS = (exp.Query, exp.Show, exp.Describe, exp.Use, exp.Set, exp.Transaction, exp.Commit, exp.Rollback, exp.Pragma)
WRITES = (exp.Insert, exp.Merge, exp.Create, exp.Alter, exp.Copy, exp.LoadData, exp.Into)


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
            found |= {"sql.drop"} if whole else {"sql.write", ALWAYS_ASK}
        elif isinstance(node, exp.TruncateTable):
            found.add("sql.truncate")
        elif isinstance(node, exp.Delete):
            found |= {"sql.delete_all"} if _matches_everything(node.args.get("where")) else {"sql.write", ALWAYS_ASK}
        elif isinstance(node, exp.Update):
            found.add("sql.update_all" if _matches_everything(node.args.get("where")) else "sql.write")
        elif isinstance(node, WRITES):
            found.add("sql.write")
            if not isinstance(node, exp.Insert):  # Changes the structure, or reads and writes files.
                found.add(ALWAYS_ASK)
        elif isinstance(node, exp.Command):
            found.add("sql.unparsed")
    return found


def parse(sql: str, dialect: str | None) -> set[str] | None:
    try:
        statements = sqlglot.parse(sql, read=dialect)
    except (SqlglotError, RecursionError, ValueError):
        return None
    found = set()
    for statement in statements:
        if statement is not None:
            found |= _statement(statement)
    return found
