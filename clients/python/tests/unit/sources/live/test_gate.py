"""The statement gate: the fixed templates pass, every known way to smuggle a write is refused.

The golden test pins the node types each registered template parses to (a sqlglot upgrade that
changes a tree fails here), the mutation tests cover every verified bypass, and every refusal
happens before a cursor sees anything.
"""

from __future__ import annotations

import logging
import re
import threading
from typing import Any

import pytest

from contractum.errors import SourceError
from contractum.sources.live import databricks as dbx
from contractum.sources.live import gate
from contractum.sources.live import postgres as pg
from contractum.sources.live import snowflake as sf
from contractum.sources.live import sqlserver as ms

_SAMPLE = 'SELECT "id", "amount" FROM "public"."orders" LIMIT 10001'
_MSSQL_SAMPLE = "SELECT TOP 10001 [id], [amount] FROM [dbo].[orders]"
_SF_COLUMNS = 'SHOW COLUMNS IN TABLE "SHOP"."PUBLIC"."ORDERS"'
_SF_DESCRIBE = 'DESCRIBE TABLE "SHOP"."PUBLIC"."ORDERS"'
_SF_SAMPLE = 'SELECT "ID", "AMOUNT" FROM "SHOP"."PUBLIC"."ORDERS" LIMIT 10001'
_DBX_DESCRIBE = "DESCRIBE TABLE EXTENDED `main`.`sales`.`orders` AS JSON"
_DBX_SAMPLE = "SELECT `id`, `amount` FROM `main`.`sales`.`orders` LIMIT 10001"

# Every text each template sends, from the adapter that sends it.
_TEXTS: dict[str, tuple[str, ...]] = {
    "pg.resolve": (pg._RESOLVE_IN_SCHEMA, pg._RESOLVE_ANY_SCHEMA),
    "pg.names": (pg._NAMES_IN_SCHEMA, pg._NAMES_ANY_SCHEMA),
    "pg.columns": (pg._COLUMNS,),
    "pg.catalog": (pg._CATALOG_IN_SCHEMA, pg._CATALOG_ANY_SCHEMA),
    "pg.tables": (pg._TABLES,),
    "pg.sample": (_SAMPLE,),
    "mssql.resolve": (ms._RESOLVE_IN_SCHEMA, ms._RESOLVE_ANY_SCHEMA),
    "mssql.names": (ms._NAMES_IN_SCHEMA, ms._NAMES_ANY_SCHEMA),
    "mssql.columns": (ms._COLUMNS,),
    "mssql.tables": (ms._TABLES,),
    "mssql.catalog": (ms._CATALOG_IN_SCHEMA, ms._CATALOG_ANY_SCHEMA),
    "mssql.sample": (_MSSQL_SAMPLE,),
    "sf.tables": (sf._TABLES_IN_SCHEMA, sf._TABLES_IN_DATABASE),
    "sf.columns": (_SF_COLUMNS,),
    "sf.describe": (_SF_DESCRIBE,),
    "sf.catalog": (sf.catalog_text("SHOP", "PUBLIC"), sf.catalog_text("SHOP", None)),
    "sf.sample": (_SF_SAMPLE,),
    "dbx.tables": (dbx.tables_text("main", True), dbx.tables_text("main", False)),
    "dbx.describe_json": (_DBX_DESCRIBE,),
    "dbx.columns": (dbx.columns_text("main"),),
    "dbx.catalog": (dbx.catalog_text("main", True), dbx.catalog_text("main", False)),
    "dbx.sample": (_DBX_SAMPLE,),
}

_CATALOG = {
    "And",
    "Column",
    "EQ",
    "From",
    "Identifier",
    "In",
    "Join",
    "Literal",
    "Not",
    "Placeholder",
    "Select",
    "Table",
    "TableAlias",
    "Where",
}
# The node types the templates' statements parse to, written out by hand.
_GOLDEN: dict[str, set[str]] = {
    "pg.resolve": _CATALOG,
    "pg.names": _CATALOG,
    "pg.columns": _CATALOG | {"Alias", "GT", "NEQ", "Order", "Ordered"},
    "pg.catalog": _CATALOG | {"Alias", "GT", "NEQ", "Order", "Ordered"},
    "pg.tables": (_CATALOG - {"Not"}) | {"Order", "Ordered"},
    "pg.sample": {"Column", "From", "Identifier", "Limit", "Literal", "Select", "Table"},
    "mssql.resolve": _CATALOG - {"Not"},
    "mssql.names": _CATALOG - {"Not"},
    "mssql.columns": {
        "And",
        "Column",
        "EQ",
        "From",
        "Identifier",
        "Order",
        "Ordered",
        "Placeholder",
        "Select",
        "Table",
        "Where",
    },
    "mssql.tables": (_CATALOG - {"Not"}) | {"Order", "Ordered"},
    "mssql.catalog": (_CATALOG - {"Not"})
    | {"Cast", "Order", "Ordered", "DataType", "DataTypeParam"},
    "mssql.sample": {"Column", "From", "Identifier", "Limit", "Literal", "Select", "Table"},
    "sf.tables": {"Show"},
    "sf.columns": {"Identifier", "Show", "Table"},
    "sf.describe": {"Describe", "Identifier", "Table"},
    "sf.catalog": {"Identifier", "Show", "Table"},
    "sf.sample": {"Column", "From", "Identifier", "Limit", "Literal", "Select", "Table"},
    "dbx.tables": {
        "Column",
        "EQ",
        "From",
        "Identifier",
        "NEQ",
        "Order",
        "Ordered",
        "Placeholder",
        "Select",
        "Table",
        "Where",
    },
    "dbx.describe_json": {"Describe", "Identifier", "Table"},
    "dbx.columns": {
        "And",
        "Column",
        "EQ",
        "From",
        "Identifier",
        "Order",
        "Ordered",
        "Placeholder",
        "Select",
        "Table",
        "Where",
    },
    "dbx.catalog": {
        "Column",
        "EQ",
        "From",
        "Identifier",
        "NEQ",
        "Order",
        "Ordered",
        "Placeholder",
        "Select",
        "Table",
        "Where",
    },
    "dbx.sample": {"Column", "From", "Identifier", "Limit", "Literal", "Select", "Table"},
}

# Verified ways a statement that looks harmless (or is plainly not) could write, lock or run code.
_BYPASSES = [
    pytest.param("WITH x AS (DELETE FROM t RETURNING *) SELECT * FROM x", id="cte-dml"),
    pytest.param('SELECT "a" INTO newt FROM "t"', id="select-into"),
    pytest.param('SELECT "a" FROM "t" FOR UPDATE', id="for-update"),
    pytest.param('SELECT "a" FROM "t" FOR SHARE', id="for-share"),
    pytest.param("SELECT pg_terminate_backend(1)", id="function"),
    pytest.param('SELECT "a" FROM "t"; DROP TABLE "t"', id="stacked"),
    pytest.param("CALL sp()", id="call"),
    pytest.param("EXEC sp", id="exec"),
    pytest.param("SHOW search_path", id="command"),
    pytest.param("", id="empty"),
    pytest.param("-- only a comment", id="comment"),
    pytest.param("/* only a comment */", id="block-comment"),
    pytest.param("INSERT INTO t VALUES (1)", id="insert"),
    pytest.param("UPDATE t SET a = 1", id="update"),
    pytest.param("DELETE FROM t", id="delete"),
    pytest.param("MERGE INTO t USING s ON t.a = s.a WHEN MATCHED THEN DELETE", id="merge"),
    pytest.param("CREATE TEMPORARY TABLE x (a INT)", id="temp-table"),
    pytest.param("DROP TABLE t", id="drop"),
    pytest.param("TRUNCATE t", id="truncate"),
    pytest.param("GRANT SELECT ON t TO u", id="grant"),
    pytest.param("SET statement_timeout = 0", id="set"),
    pytest.param("BEGIN", id="transaction"),
    pytest.param("COPY t TO STDOUT", id="copy"),
    pytest.param("LOCK TABLE t", id="lock"),
    pytest.param("DO $$ BEGIN END $$", id="do-block"),
    pytest.param("PREPARE p AS SELECT 1", id="prepare"),
    pytest.param("SELECT * FROM t", id="star"),
    pytest.param('SELECT "a" FROM "t" UNION SELECT "b" FROM "u"', id="union"),
    pytest.param('SELECT "a" FROM "t" LIMIT (SELECT 1)', id="subquery"),
    pytest.param("SELECT (", id="unparsable"),
    # T-SQL shapes.
    pytest.param("EXEC xp_cmdshell 'dir'", id="tsql-exec"),
    pytest.param("SELECT TOP 1 [a] FROM [t] WITH (UPDLOCK)", id="tsql-lock-hint"),
    pytest.param("WAITFOR DELAY '00:00:10'", id="tsql-waitfor"),
    pytest.param("SELECT TOP 1 [a] FROM OPENROWSET('SQLNCLI', 'x', 'SELECT 1')", id="openrowset"),
    pytest.param("DECLARE @x INT", id="tsql-declare"),
    pytest.param("SELECT TOP 1 [a] FROM [t]; SHUTDOWN", id="tsql-stacked"),
    pytest.param("SELECT TOP 1 [a] INTO #tmp FROM [t]", id="tsql-select-into"),
    pytest.param("SELECT TOP 1 [a] FROM [t] FOR XML PATH", id="tsql-for-xml"),
    pytest.param("SELECT TOP 1 [a] FROM [t] OPTION (MAXDOP 1)", id="tsql-option"),
    pytest.param("SELECT TOP 1 [a] FROM [srv].[db].[dbo].[t]", id="tsql-linked-server"),
    pytest.param("SELECT TOP (SELECT 1) [a] FROM [t]", id="tsql-top-subquery"),
    pytest.param("SELECT TOP 1 [a] FROM OPENQUERY(srv, 'DELETE x')", id="openquery"),
    pytest.param("UPDATE TOP (1) [t] SET [a] = 1", id="tsql-update"),
    # Snowflake shapes: other SHOW and DESCRIBE forms, stored procedures, dynamic SQL.
    pytest.param("SHOW USERS", id="sf-show-users"),
    pytest.param("SHOW GRANTS", id="sf-show-grants"),
    pytest.param('SHOW TABLES HISTORY IN SCHEMA "D"."S"', id="sf-show-history"),
    pytest.param('SHOW TERSE TABLES IN SCHEMA "D"."S"', id="sf-show-terse"),
    pytest.param('SHOW TABLES IN SCHEMA "D"."S" LIMIT 5', id="sf-show-limit"),
    pytest.param('SHOW TABLES LIKE \'x\' IN SCHEMA "D"."S"', id="sf-show-like"),
    pytest.param("SHOW TABLES IN ACCOUNT", id="sf-show-account"),
    pytest.param('SHOW COLUMNS IN SCHEMA "D"."S"', id="sf-columns-of-schema"),
    pytest.param('SHOW VIEWS IN SCHEMA "D"."S"', id="sf-show-views"),
    pytest.param('DESCRIBE VIEW "D"."S"."V"', id="sf-describe-view"),
    pytest.param('DESCRIBE TABLE "D"."S"."T" TYPE = STAGE', id="sf-describe-stage"),
    pytest.param("DESCRIBE TABLE IDENTIFIER('x')", id="sf-dynamic-identifier"),
    pytest.param('SHOW TABLES IN DATABASE; DROP TABLE "x"', id="sf-stacked"),
    pytest.param("EXECUTE IMMEDIATE 'DROP TABLE x'", id="sf-execute-immediate"),
    pytest.param("SELECT SYSTEM$WAIT(10)", id="sf-system-function"),
    pytest.param('SELECT "A" FROM "T" AT(OFFSET => -60)', id="sf-time-travel"),
    # Databricks shapes: SHOW (an opaque command), other DESCRIBE forms, files, time travel.
    pytest.param("SHOW TABLES IN `main`.`sales`", id="dbx-show-tables"),
    pytest.param("DESCRIBE HISTORY `main`.`sales`.`orders`", id="dbx-describe-history"),
    pytest.param("DESCRIBE TABLE EXTENDED `main`.`sales`.`orders`", id="dbx-describe-text"),
    pytest.param("DESCRIBE TABLE `main`.`sales`.`orders` AS JSON", id="dbx-describe-plain"),
    pytest.param(
        "DESCRIBE TABLE EXTENDED `m`.`s`.`t` PARTITION (`p` = 1) AS JSON", id="dbx-partition"
    ),
    pytest.param("DESCRIBE TABLE EXTENDED IDENTIFIER('x') AS JSON", id="dbx-identifier"),
    pytest.param("SELECT `a` FROM read_files('s3://b/x') LIMIT 1", id="dbx-read-files"),
    pytest.param("SELECT `a` FROM `m`.`s`.`t` VERSION AS OF 1 LIMIT 1", id="dbx-time-travel"),
    pytest.param("SELECT `a` FROM `m`.`s`.`t` TABLESAMPLE (10 PERCENT) LIMIT 1", id="dbx-sample"),
    pytest.param("SELECT `a` FROM `m`.`s`.`t` LIMIT 1 OFFSET 2", id="dbx-offset"),
    pytest.param("SELECT `a` FROM `m`.`s`.`t` LIMIT 1; DROP TABLE `t`", id="dbx-stacked"),
]

# Functions no template may call, catalog helpers and casts included (D-27, strictest reading).
_PG_FUNCTIONS = [
    pytest.param("format_type(1, 2)", id="format_type"),
    pytest.param('lower("a")', id="lower"),
    pytest.param("pg_read_file('x')", id="pg_read_file"),
    pytest.param("pg_sleep(1)", id="pg_sleep"),
    pytest.param("pg_terminate_backend(1)", id="pg_terminate_backend"),
    pytest.param("now()", id="now"),
    pytest.param("current_user", id="current_user"),
    pytest.param('CAST("a" AS TEXT)', id="cast"),
    pytest.param('"a"::TEXT', id="cast-operator"),
]
_TSQL_FUNCTIONS = [
    pytest.param("HAS_PERMS_BY_NAME('dbo.t', 'OBJECT', 'INSERT')", id="has_perms_by_name"),
    pytest.param("LOWER([a])", id="lower"),
    pytest.param("OBJECT_ID('x')", id="object_id"),
    pytest.param("SUSER_NAME()", id="suser_name"),
    pytest.param("GETDATE()", id="getdate"),
    pytest.param("CAST([a] AS NVARCHAR(10))", id="cast"),
    pytest.param("CONVERT(NVARCHAR(10), [a])", id="convert"),
    pytest.param("DB_NAME()", id="db_name"),
    pytest.param("SYSTEM_USER", id="system_user"),
]
_SF_FUNCTIONS = [
    pytest.param('LOWER("a")', id="lower"),
    pytest.param("CURRENT_SCHEMA()", id="current_schema"),
    pytest.param("CURRENT_ROLE()", id="current_role"),
    pytest.param("SYSTEM$WAIT(10)", id="system_wait"),
    pytest.param("SYSTEM$CANCEL_ALL_QUERIES(1)", id="system_cancel_all_queries"),
    pytest.param("PARSE_JSON('x')", id="parse_json"),
    pytest.param('TO_VARCHAR("a")', id="to_varchar"),
    pytest.param('CAST("a" AS TEXT)', id="cast"),
    pytest.param("IDENTIFIER('x')", id="identifier"),
]
_DBX_FUNCTIONS = [
    pytest.param("lower(`a`)", id="lower"),
    pytest.param("current_user()", id="current_user"),
    pytest.param("current_schema()", id="current_schema"),
    pytest.param("read_files('s3://b/x')", id="read_files"),
    pytest.param("reflect('java.lang.Runtime', 'getRuntime')", id="reflect"),
    pytest.param("secret('scope', 'key')", id="secret"),
    pytest.param("http_request('x')", id="http_request"),
    pytest.param("CAST(`a` AS STRING)", id="cast"),
    pytest.param("`a`::STRING", id="cast-operator"),
]
_FUNCTIONS = {
    "postgres": _PG_FUNCTIONS,
    "tsql": _TSQL_FUNCTIONS,
    "snowflake": _SF_FUNCTIONS,
    "databricks": _DBX_FUNCTIONS,
}
_FIRST_COLUMN = re.compile(r"^SELECT (TOP \d+ )?")
_LAST_IDENTIFIER = re.compile(r'"[^"]*"$')


def _plant(text: str, function: str) -> str:
    """``text`` with ``function`` where its statement kind can hold one.

    A SELECT gets it as its first column; a SHOW with a named scope in place of the last name
    part; a SHOW over the session's schema or database as the scope; a DESCRIBE as an option,
    and a Databricks ``DESCRIBE ... AS JSON`` as a partition value.
    """
    if text.startswith("SELECT "):
        return _FIRST_COLUMN.sub(lambda match: f"{match.group(0)}{function}, ", text, count=1)
    if text.endswith(" AS JSON"):
        return text.removesuffix(" AS JSON") + f" PARTITION (`p` = {function}) AS JSON"
    if text.startswith("DESCRIBE "):
        return f"{text} TYPE = {function}"
    if _LAST_IDENTIFIER.search(text):
        return _LAST_IDENTIFIER.sub(function, text)
    return f"{text} {function}"


class _Cursor:
    def __init__(self) -> None:
        self.sent: list[tuple[Any, Any]] = []

    def execute(self, query: Any, params: Any = None) -> None:
        self.sent.append((query, params))


class _Composed:
    def __init__(self, text: str) -> None:
        self.text = text

    def as_string(self, context: Any) -> str:
        return self.text


def _refused(template_id: str, text: str, dialect: str = "postgres") -> SourceError:
    cursor = _Cursor()
    with pytest.raises(SourceError) as caught:
        gate.execute_readonly(cursor, gate.Statement(template_id, dialect, text))
    assert caught.value.code == "refused-statement"
    assert cursor.sent == []
    return caught.value


def test_the_golden_texts_cover_every_template() -> None:
    assert set(_TEXTS) == set(gate.TEMPLATES) == set(_GOLDEN)


@pytest.mark.parametrize("template_id", sorted(_TEXTS))
def test_every_template_parses_to_its_golden_root_and_nodes(template_id: str) -> None:
    import sqlglot

    template = gate.TEMPLATES[template_id]
    seen: set[str] = set()
    for text in _TEXTS[template_id]:
        tree = sqlglot.parse_one(text, read=template.dialect)
        assert type(tree).__name__ == template.root
        seen |= {type(node).__name__ for node in tree.walk()}
        gate.check(gate.Statement(template_id, template.dialect, text))

    # A template allows exactly the nodes (and functions) its own statements use: no spare room.
    allowed = set(gate.allowed_nodes(template_id)) | set(template.functions)
    assert seen == _GOLDEN[template_id] == allowed


def test_every_function_allow_list_is_empty_but_the_sql_server_catalog_cast() -> None:
    # sys.extended_properties.value is a sql_variant the driver cannot read: the catalog export
    # casts it to NVARCHAR, the one function any template may call.
    functions = {tid: t.functions for tid, t in gate.TEMPLATES.items() if t.functions}
    assert functions == {"mssql.catalog": frozenset({"Cast"})}
    assert all(template.command is None for template in gate.TEMPLATES.values())


def _cases(dialect: str) -> list[Any]:
    return [
        pytest.param(template_id, function.values[0], id=f"{template_id}-{function.id}")
        for template_id, template in sorted(gate.TEMPLATES.items())
        if template.dialect == dialect
        for function in _FUNCTIONS[dialect]
        # The one allowed function: a planted cast passes mssql.catalog by design.
        if not (template_id == "mssql.catalog" and function.id == "cast")
    ]


@pytest.mark.parametrize(
    ("template_id", "function"),
    _cases("postgres") + _cases("tsql") + _cases("snowflake") + _cases("databricks"),
)
def test_a_function_in_any_template_is_refused(template_id: str, function: str) -> None:
    dialect = gate.TEMPLATES[template_id].dialect
    for text in _TEXTS[template_id]:
        planted = _plant(text, function)
        assert planted != text

        error = _refused(template_id, planted, dialect)

        assert "function" in str(error)


@pytest.mark.parametrize("text", _BYPASSES)
@pytest.mark.parametrize("template_id", sorted(_TEXTS))
def test_every_verified_bypass_is_refused_before_execute(template_id: str, text: str) -> None:
    if (template_id, text) == ("sf.catalog", 'SHOW COLUMNS IN SCHEMA "D"."S"'):
        # The catalog export's own shape: a bypass for every other template, allowed here.
        gate.check(gate.Statement(template_id, "snowflake", text))
        return
    _refused(template_id, text, gate.TEMPLATES[template_id].dialect)


def test_the_sql_server_sample_is_what_the_adapter_builds() -> None:
    import pyarrow as pa

    from contractum.sources.live import TableRef

    ref = TableRef(("dbo", "orders"), "dbo.orders")
    fields = [pa.field("id", pa.int64()), pa.field("amount", pa.float64())]

    assert ms.sample_text(ref, fields, 10001) == _MSSQL_SAMPLE


def test_a_nested_select_is_refused_even_without_a_subquery_node() -> None:
    error = _refused("mssql.sample", "SELECT TOP (SELECT 1) [a] FROM [t]", "tsql")

    assert "a nested Select" in str(error)


@pytest.mark.parametrize(
    ("text", "reason"),
    [
        ('WITH x AS (DELETE FROM "t" RETURNING "a") SELECT "a" FROM "x" LIMIT 1', "With"),
        ('SELECT "a" INTO newt FROM "t"', "INTO or a row lock"),
        ('SELECT "a" FROM "t" FOR UPDATE', "INTO or a row lock"),
        ("SELECT pg_terminate_backend(1)", "function Anonymous"),
        ('SELECT lower("a") FROM "t" LIMIT 1', "function Lower"),
        ("SHOW search_path", "a command"),
        ("CALL sp()", "a command"),
        ('SELECT "a" FROM "t" LIMIT 1; DROP TABLE "t"', "not a single statement"),
        ("", "not a single statement"),
        ("-- only a comment", "not a single statement"),
        ("INSERT INTO t VALUES (1)", "root Insert"),
        ('SELECT "a" FROM "t" LIMIT (SELECT 1)', "Subquery"),
        ('SELECT "a" FROM "t" WHERE "a" = 1 LIMIT 1', "Where"),
        ("SELECT (", "cannot parse"),
    ],
)
def test_a_refusal_names_what_was_refused(text: str, reason: str) -> None:
    error = _refused("pg.sample", text)

    assert reason in str(error)


def test_a_sample_with_an_extra_function_is_refused_and_the_exact_text_passes() -> None:
    gate.check(gate.Statement("pg.sample", "postgres", _SAMPLE))

    _refused("pg.sample", 'SELECT "id", "amount", now() FROM "public"."orders" LIMIT 10001')


def test_a_refusal_never_quotes_the_statement_text() -> None:
    error = _refused("pg.sample", 'SELECT "hostile_marker" FROM "t; DROP" FOR UPDATE')

    assert "hostile_marker" not in str(error)
    assert "DROP" not in str(error)


def test_parallel_checks_leave_the_sqlglot_logger_switched_on(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import sqlglot

    real = sqlglot.parse
    second_parsing, first_done = threading.Event(), threading.Event()

    def parse(text: str, read: str | None = None) -> Any:
        # Interleave two checks: the first waits until the second parses (it never may while
        # the first holds the parse), the second until the first has finished.
        if threading.current_thread().name == "second":
            second_parsing.set()
            first_done.wait(5)
        else:
            second_parsing.wait(1)
        return real(text, read=read)

    def first() -> None:
        gate.check(gate.Statement("pg.sample", "postgres", _SAMPLE))
        first_done.set()

    monkeypatch.setattr(sqlglot, "parse", parse)
    threads = [threading.Thread(target=first, name="first")]
    threads.append(
        threading.Thread(
            target=gate.check,
            args=(gate.Statement("pg.sample", "postgres", _SAMPLE),),
            name="second",
        )
    )
    threads[0].start()
    threads[1].start()
    for thread in threads:
        thread.join(10)

    assert logging.getLogger("sqlglot").disabled is False


def test_an_unknown_template_is_refused() -> None:
    error = _refused("pg.anything", _SAMPLE)

    assert "unknown template" in str(error)


def test_a_statement_in_another_dialect_than_its_template_is_refused() -> None:
    error = _refused("pg.sample", _SAMPLE, dialect="tsql")

    assert "dialect" in str(error)


def test_a_command_passes_only_in_its_registered_shape(monkeypatch: pytest.MonkeyPatch) -> None:
    shape = re.compile(r"search_path")
    monkeypatch.setitem(
        gate.TEMPLATES, "x.show", gate.Template("postgres", "Command", frozenset(), command=shape)
    )
    monkeypatch.setitem(
        gate.TEMPLATES, "x.select", gate.Template("postgres", "Select", frozenset(), command=shape)
    )

    gate.check(gate.Statement("x.show", "postgres", "SHOW search_path"))
    for text in ("SHOW all", "CALL search_path()", "VACUUM search_path"):
        _refused("x.show", text)
    _refused("x.select", "SHOW search_path")


def test_show_and_describe_pass_only_as_their_registered_root(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    scoped = (("scope_kind", frozenset({"SCHEMA"})), ("scope", frozenset({"Table"})))
    monkeypatch.setitem(
        gate.TEMPLATES,
        "x.tables",
        gate.Template(
            "snowflake",
            "Show",
            frozenset({"Show", "Table", "Identifier"}),
            shape=(("this", frozenset({"TABLES"})), *scoped),
        ),
    )
    monkeypatch.setitem(
        gate.TEMPLATES,
        "x.describe",
        gate.Template(
            "snowflake",
            "Describe",
            frozenset({"Describe", "Table", "Identifier"}),
            shape=(("this", frozenset({"Table"})), ("kind", frozenset({"TABLE"}))),
        ),
    )
    show = 'SHOW TABLES IN SCHEMA "db"."s"'
    describe = 'DESCRIBE TABLE "db"."s"."t"'

    gate.check(gate.Statement("x.tables", "snowflake", show))
    gate.check(gate.Statement("x.describe", "snowflake", describe))
    assert "root Describe" in str(_refused("x.tables", describe, "snowflake"))
    assert "root Show" in str(_refused("x.describe", show, "snowflake"))
    assert "root Select" in str(_refused("x.tables", 'SELECT "a" FROM "t"', "snowflake"))


def test_a_show_or_describe_template_without_a_shape_passes_nothing(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setitem(
        gate.TEMPLATES, "x.show", gate.Template("snowflake", "Show", frozenset({"Show"}))
    )

    error = _refused("x.show", "SHOW TABLES IN SCHEMA", "snowflake")

    assert "Show this" in str(error)


@pytest.mark.parametrize(
    ("template_id", "text", "reason"),
    [
        ("sf.tables", "SHOW USERS", "Show this"),
        ("sf.tables", "SHOW TERSE TABLES IN SCHEMA", "Show terse"),
        ("sf.tables", "SHOW TABLES HISTORY IN SCHEMA", "Show history"),
        ("sf.tables", "SHOW TABLES IN ACCOUNT", "Show scope_kind"),
        ("sf.tables", "SHOW TABLES", "Show"),
        ("sf.columns", 'SHOW COLUMNS IN SCHEMA "D"."S"', "Show scope_kind"),
        ("sf.columns", 'SHOW COLUMNS IN VIEW "D"."S"."V"', "Show scope_kind"),
        ("sf.columns", 'SHOW COLUMNS LIKE \'a\' IN TABLE "D"."S"."T"', "Literal"),
        ("sf.describe", 'DESCRIBE VIEW "D"."S"."V"', "Describe kind"),
        ("sf.describe", 'DESCRIBE "D"."S"."T"', "Describe"),
        ("sf.describe", 'DESCRIBE TABLE "D"."S"."T" TYPE = STAGE', "Property"),
    ],
)
def test_a_snowflake_catalog_command_of_another_shape_is_refused(
    template_id: str, text: str, reason: str
) -> None:
    error = _refused(template_id, text, "snowflake")

    assert reason in str(error)


def test_the_snowflake_statements_are_what_the_adapter_builds() -> None:
    import pyarrow as pa

    from contractum.sources.live import TableRef

    ref = TableRef(("PUBLIC", "ORDERS"), "PUBLIC.ORDERS")
    fields = [pa.field("ID", pa.int64()), pa.field("AMOUNT", pa.float64())]

    assert sf.columns_text("SHOP", ref) == _SF_COLUMNS
    assert sf.describe_text("SHOP", ref) == _SF_DESCRIBE
    assert sf.sample_text("SHOP", ref, fields, 10001) == _SF_SAMPLE


@pytest.mark.parametrize(
    ("template_id", "text", "reason"),
    [
        ("dbx.describe_json", "DESCRIBE HISTORY `m`.`s`.`t`", "Describe as_json"),
        ("dbx.describe_json", "DESCRIBE TABLE EXTENDED `m`.`s`.`t`", "Describe as_json"),
        ("dbx.describe_json", "DESCRIBE TABLE `m`.`s`.`t` AS JSON", "Describe style"),
        ("dbx.describe_json", "DESCRIBE EXTENDED `m`.`s`.`t` AS JSON", "Describe kind"),
        ("dbx.describe_json", "DESCRIBE TABLE EXTENDED IDENTIFIER('x') AS JSON", "Schema"),
        ("dbx.describe_json", "DESCRIBE FUNCTION `f`", "Describe as_json"),
        ("dbx.tables", "SHOW TABLES IN `main`.`sales`", "a command"),
        ("dbx.sample", "SELECT `a` FROM `m`.`s`.`t` VERSION AS OF 1 LIMIT 1", "Version"),
    ],
)
def test_a_databricks_statement_of_another_shape_is_refused(
    template_id: str, text: str, reason: str
) -> None:
    error = _refused(template_id, text, "databricks")

    assert reason in str(error)


def test_every_databricks_function_plant_parses_to_a_function() -> None:
    import sqlglot
    from sqlglot import exp

    for template_id, template in gate.TEMPLATES.items():
        if template.dialect != "databricks":
            continue
        for text in _TEXTS[template_id]:
            for function in _DBX_FUNCTIONS:
                tree = sqlglot.parse_one(_plant(text, function.values[0]), read="databricks")
                assert any(isinstance(node, exp.Func) for node in tree.walk()), function.id


def test_the_databricks_statements_are_what_the_adapter_builds() -> None:
    import pyarrow as pa

    from contractum.sources.live import TableRef

    ref = TableRef(("sales", "orders"), "sales.orders")
    fields = [pa.field("id", pa.int64()), pa.field("amount", pa.float64())]

    assert dbx.describe_text("main", ref) == _DBX_DESCRIBE
    assert dbx.sample_text("main", ref, fields, 10001) == _DBX_SAMPLE
    assert dbx.tables_text("main", True) == (
        "SELECT table_schema, table_name FROM `main`.information_schema.tables "
        "WHERE table_schema = :schema ORDER BY table_name"
    )
    assert dbx.columns_text("main") == (
        "SELECT column_name, full_data_type, is_nullable FROM `main`.information_schema.columns "
        "WHERE table_schema = :schema AND table_name = :table ORDER BY ordinal_position"
    )


def test_a_catalog_name_is_quoted_as_one_identifier() -> None:
    text = dbx.tables_text("ma`in; DROP", True)

    assert "`ma``in; DROP`.information_schema.tables" in text
    gate.check(gate.Statement("dbx.tables", "databricks", text, {"schema": "s"}))


def test_execute_readonly_sends_named_parameters_as_a_mapping() -> None:
    cursor = _Cursor()
    text = dbx.columns_text("main")
    params = {"schema": "sales", "table": "orders"}

    gate.execute_readonly(cursor, gate.Statement("dbx.columns", "databricks", text, params))

    assert cursor.sent == [(text, params)]


def test_execute_readonly_sends_the_checked_statement_with_its_parameters() -> None:
    cursor = _Cursor()
    statement = gate.Statement("pg.columns", "postgres", pg._COLUMNS, (42,))
    composed = _Composed(pg._COLUMNS)

    gate.execute_readonly(cursor, statement, composed)

    assert cursor.sent == [(composed, (42,))]


def test_execute_readonly_sends_plain_text_without_parameters() -> None:
    cursor = _Cursor()

    gate.execute_readonly(cursor, gate.Statement("pg.sample", "postgres", _SAMPLE))

    assert cursor.sent == [(_SAMPLE, None)]


def test_execute_readonly_passes_no_parameter_argument_when_there_are_none() -> None:
    sent: list[tuple[Any, ...]] = []

    class _StrictCursor:
        def execute(self, *args: Any) -> None:
            sent.append(args)

    gate.execute_readonly(_StrictCursor(), gate.Statement("mssql.sample", "tsql", _MSSQL_SAMPLE))
    gate.execute_readonly(
        _StrictCursor(), gate.Statement("mssql.tables", "tsql", ms._TABLES, ("dbo",))
    )

    assert sent == [(_MSSQL_SAMPLE,), (ms._TABLES, ("dbo",))]


def test_execute_readonly_refuses_a_composed_query_that_renders_other_text() -> None:
    cursor = _Cursor()
    statement = gate.Statement("pg.sample", "postgres", _SAMPLE)

    composed = _Composed('DROP TABLE "orders"')
    with pytest.raises(SourceError, match="text changed"):
        gate.execute_readonly(cursor, statement, composed)

    assert cursor.sent == []


def test_a_tsql_statement_without_sqlglot_names_the_sqlserver_extra(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import builtins

    from contractum.errors import ExtraNotInstalledError

    real_import = builtins.__import__

    def no_sqlglot(name: str, *args: Any, **kwargs: Any) -> Any:
        if name == "sqlglot":
            raise ImportError(name)
        return real_import(name, *args, **kwargs)

    monkeypatch.setattr(builtins, "__import__", no_sqlglot)

    with pytest.raises(ExtraNotInstalledError, match="sqlserver"):
        gate.check(gate.Statement("mssql.sample", "tsql", _MSSQL_SAMPLE))


@pytest.mark.parametrize(
    "text",
    [
        # A sample read dressed as the catalog export: a table row instead of the catalog.
        'SELECT "id" FROM "public"."orders" LIMIT 1',
        # The comment read through a catalog helper function.
        pg._CATALOG_IN_SCHEMA.replace("d.description", "col_description(c.oid, a.attnum)", 1),
        # A table row instead of the comment (a subquery); stacking and row locks are in
        # _BYPASSES, which run against every template.
        pg._CATALOG_IN_SCHEMA.replace(
            "d.description", '(SELECT "email" FROM "public"."customers" LIMIT 1)', 1
        ),
    ],
)
def test_a_mutated_catalog_export_statement_is_refused(text: str) -> None:
    _refused("pg.catalog", text)


def test_the_catalog_export_statements_pass_the_gate() -> None:
    for text, params in ((pg._CATALOG_IN_SCHEMA, ("sales",)), (pg._CATALOG_ANY_SCHEMA, ())):
        cursor = _Cursor()
        gate.execute_readonly(cursor, gate.Statement("pg.catalog", "postgres", text, params))
        assert cursor.sent == [(text, params or None)]


def test_the_sql_server_catalog_allows_a_cast_and_no_other_function() -> None:
    text = ms._CATALOG_IN_SCHEMA
    gate.check(gate.Statement("mssql.catalog", "tsql", text, ("dbo",)))
    for function in ("CONVERT(NVARCHAR(10), ep.value)", "OBJECT_ID('x')", "SUSER_NAME()"):
        planted = text.replace("CAST(ep.value AS NVARCHAR(4000))", function, 1)
        assert planted != text
        assert "function" in str(_refused("mssql.catalog", planted, "tsql"))
    # A cast still cannot carry a subquery that reads a table row.
    sneaky = text.replace("ep.value", "(SELECT TOP 1 [email] FROM [dbo].[customers])", 1)
    _refused("mssql.catalog", sneaky, "tsql")


@pytest.mark.parametrize(
    "text",
    [
        'SHOW COLUMNS IN TABLE "SHOP"."PUBLIC"."ORDERS"',
        "SHOW COLUMNS IN ACCOUNT",
        "SHOW COLUMNS",
        'SHOW TERSE COLUMNS IN SCHEMA "SHOP"."PUBLIC"',
        'SHOW USERS IN SCHEMA "SHOP"."PUBLIC"',
    ],
)
def test_a_snowflake_catalog_export_of_another_shape_is_refused(text: str) -> None:
    _refused("sf.catalog", text, "snowflake")


def test_a_databricks_catalog_export_without_a_bound_schema_is_refused() -> None:
    text = dbx.catalog_text("main", True).replace(":schema", "'sales'", 1)
    _refused("dbx.catalog", text, "databricks")
