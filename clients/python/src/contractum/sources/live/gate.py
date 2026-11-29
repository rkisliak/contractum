"""The one place a live source sends a statement: ``execute_readonly``.

Every statement comes from a fixed template registered in ``TEMPLATES``. Before it is sent,
``check`` parses it with sqlglot in the template's dialect and requires exactly one statement
whose root is the template's root and whose whole syntax tree uses only the node types that
template allows. ``SELECT ... INTO``, ``FOR UPDATE``/``FOR SHARE`` and every function call are
refused (every template's function allow-list is empty, so no template may call a function, not
even a catalog helper such as ``format_type`` or a cast), as is any statement sqlglot can only
read as an opaque command unless a template registers that exact ``SHOW``/``DESCRIBE`` shape. A
data-changing CTE, a stacked second statement or a subquery cannot pass, because their nodes are
on no template's list, and no statement may hold another one of its own root type (T-SQL
``TOP (SELECT ...)`` parses without a subquery node). A refusal names only the template and the
offending node type, never the statement text (which may hold a hostile name).

This is defence in depth: identifiers in the text come from the catalog and are quoted by the
driver, PostgreSQL also runs the session read-only, and SQL Server needs a read-only login. No
other module under ``contractum.sources.live`` executes a statement
(``tests/unit/test_execute_choke_point.py``).
"""

from __future__ import annotations

import logging
import re
from collections.abc import Sequence
from dataclasses import dataclass
from typing import Any

from contractum.errors import ExtraNotInstalledError, SourceError

# The optional extra that brings sqlglot along with each dialect's driver.
# Each template allows exactly the nodes its statements use (a golden test pins this).
_EXTRA_OF_DIALECT = {"postgres": "postgres", "tsql": "sqlserver"}

_SELECT_CORE = frozenset({"Select", "From", "Table", "TableAlias", "Column", "Identifier"})
_FILTER = frozenset({"Where", "And", "EQ", "In", "Not", "Literal", "Placeholder"})
_JOIN = frozenset({"Join"})


@dataclass(frozen=True)
class Template:
    """What a template's statement may be.

    ``dialect`` is the sqlglot dialect the statement is parsed in, ``root`` the class name of the
    one statement's root node (``Select``, ``Show``, ``Describe`` or ``Command``), ``nodes`` the
    sqlglot expression class names allowed anywhere in the tree, ``functions`` the function class
    names allowed (empty for every template, pinned by a test) and ``command`` the exact shape of
    an opaque ``SHOW``/``DESCRIBE`` command, for a template whose root is ``Command``.
    """

    dialect: str
    root: str
    nodes: frozenset[str]
    functions: frozenset[str] = frozenset()
    command: re.Pattern[str] | None = None


@dataclass(frozen=True)
class Statement:
    """One statement to send: its template, dialect, the exact text and its bound parameters."""

    template_id: str
    dialect: str
    text: str
    params: tuple[object, ...] = ()


_CATALOG = _SELECT_CORE | _FILTER | _JOIN

TEMPLATES: dict[str, Template] = {
    # The schema, name and oid of a relation by its exact name (and schema, when given).
    "pg.resolve": Template("postgres", "Select", _CATALOG),
    # The relations of one schema (or of every user schema), for a case-insensitive match made
    # by the client (no case-folding function in SQL).
    "pg.names": Template("postgres", "Select", _CATALOG),
    # The columns of one relation by oid: name, type parts and NOT NULL. The type text is built
    # by the client from pg_type columns, not by format_type().
    "pg.columns": Template(
        "postgres", "Select", _CATALOG | frozenset({"Alias", "GT", "NEQ", "Order", "Ordered"})
    ),
    # The relation names of one schema, in name order (connection checks).
    "pg.tables": Template(
        "postgres", "Select", (_CATALOG - {"Not"}) | frozenset({"Order", "Ordered"})
    ),
    # The first rows of the listed columns of one table.
    "pg.sample": Template(
        "postgres", "Select", (_SELECT_CORE - {"TableAlias"}) | frozenset({"Limit", "Literal"})
    ),
    # SQL Server: the same shapes over sys.objects / sys.schemas and INFORMATION_SCHEMA.COLUMNS,
    # with ``?`` parameters. No template calls a function (no LOWER, no HAS_PERMS_BY_NAME).
    "mssql.resolve": Template("tsql", "Select", _CATALOG - {"Not"}),
    "mssql.names": Template("tsql", "Select", _CATALOG - {"Not"}),
    "mssql.tables": Template(
        "tsql", "Select", (_CATALOG - {"Not"}) | frozenset({"Order", "Ordered"})
    ),
    "mssql.columns": Template(
        "tsql",
        "Select",
        (_SELECT_CORE - {"TableAlias"})
        | frozenset({"Where", "And", "EQ", "Placeholder"})
        | frozenset({"Order", "Ordered"}),
    ),
    # SELECT TOP (n) of the listed columns of one table.
    "mssql.sample": Template(
        "tsql", "Select", (_SELECT_CORE - {"TableAlias"}) | frozenset({"Limit", "Literal"})
    ),
}


def allowed_nodes(template_id: str) -> frozenset[str]:
    """The sqlglot node class names ``template_id`` allows (its functions are not nodes here)."""
    return TEMPLATES[template_id].nodes


def check(statement: Statement) -> None:
    """Refuse ``statement`` unless its template allows every part of it.

    A refusal is a ``SourceError`` with code ``refused-statement`` that names only the template
    and what was refused.
    """
    template_id = statement.template_id
    template = TEMPLATES.get(template_id)
    if template is None:
        raise SourceError(
            "refused-statement", f"refused statement: unknown template {template_id!r}"
        )
    if statement.dialect != template.dialect:
        raise SourceError(
            "refused-statement", f"refused statement {template_id}: dialect {statement.dialect!r}"
        )
    sqlglot = _sqlglot(statement.dialect)
    trees = _parse(sqlglot, statement)
    if len(trees) != 1:
        raise SourceError(
            "refused-statement", f"refused statement {template_id}: not a single statement"
        )
    tree = trees[0]
    root = type(tree).__name__
    if root == "Command":
        _check_command(tree, template, template_id)
        return
    if root != template.root:
        raise SourceError("refused-statement", f"refused statement {template_id}: root {root}")
    for node in tree.walk():
        if node is not tree and type(node).__name__ == root:
            # A second statement nested inside the first, such as T-SQL ``TOP (SELECT ...)``.
            raise SourceError(
                "refused-statement", f"refused statement {template_id}: a nested {root}"
            )
        _check_node(node, template, template_id)


def execute_readonly(cursor: Any, statement: Statement, composed: Any = None) -> None:
    """Check ``statement``, then execute it on ``cursor`` with its parameters.

    ``composed`` is the driver's composed query object (psycopg ``sql.Composed``) when the driver
    wants one; it must render to exactly ``statement.text``, so the checked text is the text sent.
    This is the only function under ``contractum.sources.live`` that executes a statement.
    """
    check(statement)
    query: Any = statement.text
    if composed is not None:
        if composed.as_string(cursor) != statement.text:
            raise SourceError(
                "refused-statement", f"refused statement {statement.template_id}: text changed"
            )
        query = composed
    if statement.params:
        cursor.execute(query, statement.params)
    else:
        # Some drivers (mssql-python) would bind a None argument as a parameter.
        cursor.execute(query)


def _sqlglot(dialect: str) -> Any:
    try:
        import sqlglot
    except ImportError:
        extra = _EXTRA_OF_DIALECT.get(dialect, "sql")
        raise ExtraNotInstalledError(extra, "checking a live source statement") from None
    return sqlglot


def _parse(sqlglot: Any, statement: Statement) -> Sequence[Any]:
    # sqlglot logs a warning when it falls back to an opaque command; keep that off the output.
    logger = logging.getLogger("sqlglot")
    disabled = logger.disabled
    logger.disabled = True
    try:
        parsed = sqlglot.parse(statement.text, read=statement.dialect)
    except sqlglot.errors.SqlglotError:
        raise SourceError(
            "refused-statement", f"refused statement {statement.template_id}: cannot parse it"
        ) from None
    finally:
        logger.disabled = disabled
    return [tree for tree in parsed if tree is not None]


def _check_command(tree: Any, template: Template, template_id: str) -> None:
    keyword = str(tree.this).upper()
    # The rest of the command is a node or, in some dialects (T-SQL ``BEGIN``), plain text.
    expression = tree.args.get("expression")
    rest = getattr(expression, "name", expression) if expression is not None else ""
    if (
        not isinstance(rest, str)
        or template.root != "Command"
        or template.command is None
        or keyword not in ("SHOW", "DESCRIBE")
        or not template.command.fullmatch(rest)
    ):
        raise SourceError("refused-statement", f"refused statement {template_id}: a command")


def _check_node(node: Any, template: Template, template_id: str) -> None:
    name = type(node).__name__
    if node.args.get("into") is not None or node.args.get("locks"):
        raise SourceError(
            "refused-statement", f"refused statement {template_id}: INTO or a row lock"
        )
    if _is_function(node) and name not in template.functions:
        raise SourceError("refused-statement", f"refused statement {template_id}: function {name}")
    if name not in template.nodes and name not in template.functions:
        raise SourceError("refused-statement", f"refused statement {template_id}: {name}")


def _is_function(node: Any) -> bool:
    """A function call; sqlglot also models AND, OR and XOR as functions, which they are not."""
    from sqlglot import exp

    return isinstance(node, exp.Func) and not isinstance(node, exp.Connector)


__all__ = ["TEMPLATES", "Statement", "Template", "allowed_nodes", "check", "execute_readonly"]
