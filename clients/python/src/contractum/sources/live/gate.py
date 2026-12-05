"""The one place a live source sends a statement: ``execute_readonly``.

Every statement comes from a fixed template registered in ``TEMPLATES``. Before it is sent,
``check`` parses it with sqlglot in the template's dialect and requires exactly one statement whose
root is the template's root and whose whole syntax tree uses only the node types that template
allows. ``SELECT ... INTO``, ``FOR UPDATE``/``FOR SHARE`` and every function call are refused
(every template's function allow-list is empty but one, so no template may call a function, not
even a catalog helper such as ``format_type``; the one exception is ``mssql.catalog``, which may
cast the ``sql_variant`` column comment to text), as is any statement sqlglot can only read as an
opaque command unless a template registers that exact ``SHOW``/``DESCRIBE`` shape. A parsed
``SHOW`` or ``DESCRIBE`` (Snowflake, Databricks) must also match its template's shape: the object
kind (``TABLES``, ``COLUMNS``), the scope and every option are pinned, so ``SHOW USERS``, ``SHOW
TABLES HISTORY`` or ``DESCRIBE HISTORY`` never pass a template of another shape. A function is
reported before any other refused node. A data-changing CTE, a stacked second statement or a
subquery cannot pass, because their nodes are on no template's list, and no statement may hold
another one of its own root type (T-SQL ``TOP (SELECT ...)`` parses without a subquery node). A
refusal names only the template and the offending node type, never the statement text (which may
hold a hostile name).

This is defence in depth: identifiers in the text come from the catalog and are quoted by the
driver, PostgreSQL also runs the session read-only, and SQL Server, Snowflake and Databricks need a
read-only login, role or principal. No other module under ``contractum.sources.live`` executes a
statement (``tests/unit/test_execute_choke_point.py``).
"""

from __future__ import annotations

import logging
import re
import threading
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from typing import Any

from contractum.errors import ExtraNotInstalledError, SourceError

# The optional extra that brings sqlglot along with each dialect's driver.
# Each template allows exactly the nodes its statements use (a golden test pins this).
_EXTRA_OF_DIALECT = {
    "postgres": "postgres",
    "tsql": "sqlserver",
    "snowflake": "snowflake",
    "databricks": "databricks",
}

# Parsing switches the sqlglot logger off and back on; one parse at a time, so two sources in two
# threads cannot leave it switched off for the rest of the process.
_PARSE_LOCK = threading.Lock()

_SELECT_CORE = frozenset({"Select", "From", "Table", "TableAlias", "Column", "Identifier"})
_FILTER = frozenset({"Where", "And", "EQ", "In", "Not", "Literal", "Placeholder"})
_JOIN = frozenset({"Join"})


@dataclass(frozen=True)
class Template:
    """What a template's statement may be.

    ``dialect`` is the sqlglot dialect the statement is parsed in, ``root`` the class name of the
    one statement's root node (``Select``, ``Show``, ``Describe`` or ``Command``), ``nodes`` the
    sqlglot expression class names allowed anywhere in the tree, ``functions`` the function class
    names allowed (empty for every template but ``mssql.catalog``, pinned by a test),
    ``command`` the exact shape of an opaque ``SHOW``/``DESCRIBE`` command, for a template whose
    root is ``Command``, and ``shape`` the root arguments of a parsed ``Show`` or ``Describe``:
    each listed argument must be set to one of its values (a text value in upper case, a node by
    its class name), and an argument not listed must be unset; a ``Show`` or ``Describe``
    template without a shape passes nothing.
    """

    dialect: str
    root: str
    nodes: frozenset[str]
    functions: frozenset[str] = frozenset()
    command: re.Pattern[str] | None = None
    shape: tuple[tuple[str, frozenset[str]], ...] = ()


@dataclass(frozen=True)
class Statement:
    """One statement to send: its template, dialect, the exact text and its bound parameters.

    ``params`` are positional (a tuple) or named (a mapping, for Databricks ``:name`` markers).
    """

    template_id: str
    dialect: str
    text: str
    params: tuple[object, ...] | Mapping[str, object] = ()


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
    # The columns of every relation of one schema (or of every user schema) for a catalog
    # export: names, type parts, NOT NULL and the column comment from pg_description, in schema,
    # table and column order. No table row is read and no function is called; the type text is
    # built by the client as for pg.columns.
    "pg.catalog": Template(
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
    # The columns of every table and view of one schema (or of every schema) for a catalog
    # export: sys.columns with its type, nullability and the MS_Description extended property.
    # The property is a sql_variant, which the driver cannot read, so it is cast to NVARCHAR:
    # ``Cast`` is the one function any template allows (pinned by the gate test).
    "mssql.catalog": Template(
        "tsql",
        "Select",
        (_CATALOG - {"Not"}) | frozenset({"Order", "Ordered", "DataType", "DataTypeParam"}),
        functions=frozenset({"Cast"}),
    ),
    # SELECT TOP (n) of the listed columns of one table.
    "mssql.sample": Template(
        "tsql", "Select", (_SELECT_CORE - {"TableAlias"}) | frozenset({"Limit", "Literal"})
    ),
    # Snowflake: SHOW and DESCRIBE take no bound parameter, so no contract name is ever in them.
    # The tables of the session's schema or database, matched by the client.
    "sf.tables": Template(
        "snowflake",
        "Show",
        frozenset({"Show"}),
        shape=(("this", frozenset({"TABLES"})), ("scope_kind", frozenset({"SCHEMA", "DATABASE"}))),
    ),
    # The columns of one table, named as the catalog spells it (no running warehouse needed).
    "sf.columns": Template(
        "snowflake",
        "Show",
        frozenset({"Show", "Table", "Identifier"}),
        shape=(
            ("this", frozenset({"COLUMNS"})),
            ("scope_kind", frozenset({"TABLE"})),
            ("scope", frozenset({"Table"})),
        ),
    ),
    # The columns of every table of one schema (or of the session's database) for a catalog
    # export, with their comments; the scope is quoted, never bound.
    "sf.catalog": Template(
        "snowflake",
        "Show",
        frozenset({"Show", "Table", "Identifier"}),
        shape=(
            ("this", frozenset({"COLUMNS"})),
            ("scope_kind", frozenset({"SCHEMA", "DATABASE"})),
            ("scope", frozenset({"Table"})),
        ),
    ),
    # The fallback when SHOW COLUMNS fails.
    "sf.describe": Template(
        "snowflake",
        "Describe",
        frozenset({"Describe", "Table", "Identifier"}),
        shape=(("this", frozenset({"Table"})), ("kind", frozenset({"TABLE"}))),
    ),
    # The first rows of the listed columns of one table (runs on the warehouse).
    "sf.sample": Template(
        "snowflake", "Select", (_SELECT_CORE - {"TableAlias"}) | frozenset({"Limit", "Literal"})
    ),
    # Databricks: Unity Catalog's information schema with named parameters (``:schema``), and
    # DESCRIBE TABLE EXTENDED ... AS JSON. SHOW TABLES parses only as an opaque command, so no
    # template uses it. The tables of one schema, or of every schema but the information schema.
    "dbx.tables": Template(
        "databricks",
        "Select",
        (_SELECT_CORE - {"TableAlias"})
        | frozenset({"Where", "EQ", "NEQ", "Placeholder", "Order", "Ordered"}),
    ),
    # The columns of one table with their nullability (Databricks SQL or Runtime 16.2 and later).
    "dbx.describe_json": Template(
        "databricks",
        "Describe",
        frozenset({"Describe", "Table", "Identifier"}),
        shape=(
            ("this", frozenset({"Table"})),
            ("kind", frozenset({"TABLE"})),
            ("style", frozenset({"EXTENDED"})),
            ("as_json", frozenset({"TRUE"})),
        ),
    ),
    # The fallback: the columns of one table from the information schema, in column order.
    "dbx.columns": Template(
        "databricks",
        "Select",
        (_SELECT_CORE - {"TableAlias"})
        | frozenset({"Where", "And", "EQ", "Placeholder", "Order", "Ordered"}),
    ),
    # The columns of every table of one schema (``:schema``), or of every schema but the
    # information schema (``:skip``), with their comments, for a catalog export.
    "dbx.catalog": Template(
        "databricks",
        "Select",
        (_SELECT_CORE - {"TableAlias"})
        | frozenset({"Where", "EQ", "NEQ", "Placeholder", "Order", "Ordered"}),
    ),
    # The first rows of the listed columns of one table (runs on the SQL warehouse or cluster).
    "dbx.sample": Template(
        "databricks", "Select", (_SELECT_CORE - {"TableAlias"}) | frozenset({"Limit", "Literal"})
    ),
}


def allowed_nodes(template_id: str) -> frozenset[str]:
    """The sqlglot node class names ``template_id`` allows (its functions are not nodes here)."""
    return TEMPLATES[template_id].nodes


def _check_nodes(tree: Any, template: Template, template_id: str) -> None:
    """Refuse a function, node, nested statement, INTO or lock the template does not allow."""
    root = type(tree).__name__
    nodes = list(tree.walk())
    for node in nodes:
        name = type(node).__name__
        if _is_function(node) and name not in template.functions:
            raise SourceError(
                "refused-statement", f"refused statement {template_id}: function {name}"
            )
    for node in nodes:
        name = type(node).__name__
        if node is not tree and name == root:
            # A second statement nested inside the first, such as T-SQL ``TOP (SELECT ...)``.
            raise SourceError(
                "refused-statement", f"refused statement {template_id}: a nested {root}"
            )
        if node.args.get("into") is not None or node.args.get("locks"):
            raise SourceError(
                "refused-statement", f"refused statement {template_id}: INTO or a row lock"
            )
        if name not in template.nodes and name not in template.functions:
            raise SourceError("refused-statement", f"refused statement {template_id}: {name}")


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
    _check_nodes(tree, template, template_id)
    if root in ("Show", "Describe"):
        _check_shape(tree, template, template_id)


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
    with _PARSE_LOCK:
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


def _check_shape(tree: Any, template: Template, template_id: str) -> None:
    """Refuse a ``Show``/``Describe`` whose kind, scope or options its template does not list."""
    from sqlglot import exp

    shape = dict(template.shape)
    given = {key for key, value in tree.args.items() if value not in (None, False, [])}
    # The object kind (``this``) first, so ``SHOW USERS`` is refused for what it shows.
    for key in sorted(given | set(shape), key=lambda name: (name != "this", name)):
        value = tree.args.get(key)
        if key not in given:
            found = ""  # a listed argument that is not set matches no allowed value
        elif isinstance(value, exp.Expression):
            found = type(value).__name__
        else:
            found = str(value).upper()
        if found not in shape.get(key, frozenset()):
            raise SourceError(
                "refused-statement", f"refused statement {template_id}: {template.root} {key}"
            )


def _is_function(node: Any) -> bool:
    """A function call; sqlglot also models AND, OR and XOR as functions, which they are not."""
    from sqlglot import exp

    return isinstance(node, exp.Func) and not isinstance(node, exp.Connector)


__all__ = ["TEMPLATES", "Statement", "Template", "allowed_nodes", "check", "execute_readonly"]
