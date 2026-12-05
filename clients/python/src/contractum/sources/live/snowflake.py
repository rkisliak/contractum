"""A live Snowflake table (the optional ``snowflake`` extra, snowflake-connector-python 5.x).

``SnowflakeSource`` is a ``SqlSource`` over ``SnowflakeAdapter``; the shared flow (name
resolution, row, byte and time bounds, the staged probe and the error boundary) is in ``sqlbase``.

Sign-in (``auth`` in the URL or profile) is one of two methods, both without a browser:

- ``keypair`` (the default when ``private_key_file`` is given): key-pair authentication with the
  private key file named in the URL or profile. A key passphrase, if the key has one, comes from
  ``credentials.resolve_secrets`` (``CONTRACTUM_SOURCE_KEY_PASSPHRASE`` or the keyring).
- ``pat``: a programmatic access token from ``CONTRACTUM_SOURCE_TOKEN`` or the keyring.

Every connection setting is passed to the connector as an explicit keyword (``connect_kwargs``),
and no saved connection is named, so the connector loads no profile from ``connections.toml``.
Temporary credentials are never stored in the OS credential store
(``client_store_temporary_credential=False``). Transport security is the connector's default
(HTTPS with a verified server certificate).

Schema-only runs need no running warehouse: tables are listed with ``SHOW TABLES`` in the
session's schema or database, and columns are read with ``SHOW COLUMNS IN TABLE`` (documented by
Snowflake as needing no warehouse), with ``DESCRIBE TABLE`` as the fallback when that fails.
``SHOW`` takes no bound parameter, so a contract's table name never enters SQL text: it is matched
by the client against the names Snowflake returns (exact spelling first, then one
case-insensitive match, so ``orders`` finds the upper-case ``ORDERS``). Only names the catalog
returned are quoted (with sqlglot, as Snowflake identifiers) into the statements. A ``SHOW``
answer of exactly 10,000 rows is Snowflake's output limit, so the list may be cut: that is an
error, never a silent partial list.

A sample needs a named warehouse, and before its statement one notice names the warehouse,
which starts if it is suspended and may be billed. Time bounds: connecting and signing in are
bounded by ``login_timeout``; every statement by the server's ``STATEMENT_TIMEOUT_IN_SECONDS`` and
the connector's ``query_timeout`` (the largest ``--timeout``, as a backstop); the client deadline
aborts a running query by its query id (``abort_query``), or closes the session when the query
id is not known yet. Nothing is retried after a timeout. These behaviours follow the connector's
source and Snowflake's documentation; they are tested against a faithful fake, not a live account.
"""

from __future__ import annotations

import contextlib
import dataclasses
import json
import os
import threading
from collections.abc import Callable, Iterator, Sequence
from typing import Any

import pyarrow as pa

from contractum.errors import DataLoadError, ExtraNotInstalledError, SourceError, UsageError
from contractum.sources.live import SourceDescriptor, TableRef, gate, typemap
from contractum.sources.live.catalog import CatalogColumn
from contractum.sources.live.credentials import SecretValues, missing_secret_hint, resolve_secrets
from contractum.sources.live.limits import CONNECT_TIMEOUT, MAX_TIMEOUT
from contractum.sources.live.redact import Redactor
from contractum.sources.live.spec import SourceSpec
from contractum.sources.live.sqlbase import (
    CatalogRow,
    ConnectFailure,
    SqlAdapter,
    SqlSource,
    cast_to_schema,
)

DIALECT = "snowflake"
# Every statement stops after the largest --timeout (server and connector backstop).
STATEMENT_TIMEOUT = MAX_TIMEOUT
SHOW_LIMIT = 10_000
"""Snowflake returns at most this many rows for a SHOW command."""
DEFAULT_SCHEMA = "PUBLIC"
TLS_DEFAULT = "HTTPS, server certificate verified (connector default)"

KEYPAIR_AUTHENTICATOR = "SNOWFLAKE_JWT"
PAT_AUTHENTICATOR = "PROGRAMMATIC_ACCESS_TOKEN"

# SHOW TABLES with no name lists the session's current schema or database.
_TABLES_IN_SCHEMA = "SHOW TABLES IN SCHEMA"
_TABLES_IN_DATABASE = "SHOW TABLES IN DATABASE"

# A cancelled statement (by the client or by a statement timeout): SQLSTATE 57014, and
# Snowflake's own error numbers for "SQL execution canceled" and "statement reached its timeout".
_CANCEL_STATE = "57014"
_CANCEL_ERRNOS = frozenset({604, 630})
# Snowflake's error numbers and words for a refused sign-in.
_SIGN_IN_ERRNOS = frozenset({390100, 390144, 394304, 394400})
_SIGN_IN_WORDS = (
    "incorrect username or password",
    "jwt token is invalid",
    "authentication",
    "private key",
    "decrypt",
    "access token",
)
_TRUE = frozenset({"true", "y", "yes"})

_SHOW_COLUMNS = "SHOW COLUMNS"
_NULL_FLAG = "null?"


class _Cancelled(Exception):
    """The client deadline stopped the running statement."""


class SnowflakeAdapter(SqlAdapter):
    """The Snowflake side of a ``SqlSource``: connection, catalog statements and the sample."""

    label = "Snowflake"
    missing_table_hint = (
        "pass --table SCHEMA.TABLE; Snowflake lists only the tables the role may see, so grant "
        "the role USAGE on the database and schema and SELECT on the table"
    )

    def __init__(self, spec: SourceSpec, *, connect: Callable[..., Any] | None = None) -> None:
        """Check ``spec`` and load its secrets; the connection opens in ``connect()``.

        ``connect`` replaces ``snowflake.connector.connect`` (tests pass a fake); it gets the
        same keyword arguments.
        """
        account, database = spec.account, spec.database
        if account is None or database is None:
            raise UsageError("a Snowflake source needs an account and a database")
        if not spec.username:
            raise UsageError(
                "a Snowflake source needs a user name",
                hint="add USER@ to --source or username to the profile",
            )
        auth = _checked_auth(spec)
        spec = dataclasses.replace(spec, auth=auth)
        driver = _snowflake()
        self.redactor = Redactor()
        self._secrets = resolve_secrets(spec, self.redactor)
        if auth == "pat" and self._secrets.token is None:
            raise UsageError(
                "auth=pat needs a programmatic access token", hint=missing_secret_hint(spec)
            )
        self._spec = spec
        self._auth = auth
        self.user: str | None = spec.username
        self.default_schema = spec.schema or DEFAULT_SCHEMA
        self.statement_timeout = STATEMENT_TIMEOUT
        self.descriptor = SourceDescriptor(
            kind="snowflake",
            host=account,
            port=None,
            database=database,
            schema=spec.schema,
            auth=auth,
            tls=TLS_DEFAULT,
        )
        self._opener = connect if connect is not None else driver.connect
        self._conn: Any = None
        self._lock = threading.Lock()
        self._cursor: Any = None
        self._cancelled = False
        self._listings: dict[str, list[CatalogRow]] = {}
        self._databases: dict[tuple[str, ...], str] = {}

    def __repr__(self) -> str:
        return f"SnowflakeAdapter({self.descriptor.host!r}, {self.descriptor.database!r})"

    def connect(self) -> None:
        self._conn = self._opener(
            **connect_kwargs(self._spec, self._secrets, timeout=self.statement_timeout)
        )

    def notice_before_sample(self) -> str | None:
        warehouse = self._spec.warehouse
        if not warehouse:
            raise UsageError(
                "reading a sample from Snowflake needs a warehouse",
                hint="add ?warehouse=NAME to --source or warehouse to the profile, "
                "or test the schema only with --schema-only",
            )
        return (
            f"Snowflake: the sample runs on warehouse {warehouse}; if it is suspended, it "
            "starts, and Snowflake may bill for it"
        )

    def limit_statements(self, seconds: int) -> None:
        """A new bounded read or check starts: forget an earlier cancel.

        The server and connector timeouts are fixed when the session opens (the largest
        ``--timeout``); the client deadline aborts the running query.
        """
        with self._lock:
            self._cancelled = False

    def classify_connect_error(self, exc: Exception) -> ConnectFailure:
        if getattr(exc, "errno", None) in _SIGN_IN_ERRNOS:
            return "sign-in"
        text = str(exc).lower()
        return "sign-in" if any(word in text for word in _SIGN_IN_WORDS) else "connect"

    def is_cancelled(self, exc: Exception) -> bool:
        if isinstance(exc, _Cancelled) or self._cancelled:
            return True
        return (
            getattr(exc, "sqlstate", None) == _CANCEL_STATE
            or getattr(exc, "errno", None) in _CANCEL_ERRNOS
        )

    def sign_in_hint(self) -> str:
        secret = missing_secret_hint(self._spec)
        if self._auth == "pat":
            return f"check the user name and the token; {secret}"
        return (
            "check the user name, the private key file and that the user's public key matches "
            f"it; if the key has a passphrase, {secret}"
        )

    def resolve_rows(self, schema: str | None, table: str) -> list[CatalogRow]:
        return [
            row
            for row in self._listing(schema)
            if row[1] == table and (schema is None or row[0] == schema)
        ]

    def name_rows(self, schema: str | None) -> list[CatalogRow]:
        rows = self._listing(schema)
        if schema is None:
            return rows
        exact = [row for row in rows if row[0] == schema]
        return exact or [row for row in rows if row[0].casefold() == schema.casefold()]

    def table_rows(self, schema: str) -> list[str]:
        return sorted(row[1] for row in self.name_rows(schema))

    def columns(self, ref: TableRef, handle: object) -> pa.Schema:
        database = str(handle)
        self._databases[ref.parts] = database
        return self.table_columns(ref, database)

    def table_columns(self, ref: TableRef, database: str) -> pa.Schema:
        """The columns of ``ref`` from ``SHOW COLUMNS``, or from ``DESCRIBE TABLE`` when the
        ``SHOW`` statement fails (the one seam that picks the catalog command)."""
        errors = _snowflake_errors()
        try:
            rows, names = self._query("sf.columns", columns_text(database, ref))
        except errors.ProgrammingError:
            if self._cancelled:
                raise
            return self._described(ref, database)
        _check_limit(rows, _SHOW_COLUMNS, f"the column list of {ref.display}")
        column, data_type, nullable = (
            _index(names, key, _SHOW_COLUMNS) for key in ("column_name", "data_type", _NULL_FLAG)
        )
        return self._schema(
            ref,
            [(row[column], _type_json(row[data_type]), _flag(row[nullable])) for row in rows],
        )

    def catalog_columns(self, schema: str | None) -> list[CatalogColumn]:
        """The columns of every table of ``schema`` (the source's schema when not given, else
        the whole database) from one ``SHOW COLUMNS``, with their comments; no warehouse runs.

        The schema is quoted as given, so it must be spelled as the catalog spells it.
        """
        database = self.descriptor.database
        wanted = schema if schema is not None else self._spec.schema
        rows, names = self._query("sf.catalog", catalog_text(database, wanted))
        _check_limit(rows, _SHOW_COLUMNS, "the column list")
        at = {
            key: _index(names, key, _SHOW_COLUMNS)
            for key in (
                "schema_name",
                "table_name",
                "column_name",
                "data_type",
                _NULL_FLAG,
                "comment",
            )
        }
        # SHOW COLUMNS has no column position: a stable sort by table keeps each table's order.
        rows = sorted(
            rows, key=lambda row: (str(row[at["schema_name"]]), str(row[at["table_name"]]))
        )
        return [
            CatalogColumn(
                str(row[at["schema_name"]]),
                str(row[at["table_name"]]),
                str(row[at["column_name"]]),
                typemap.mapping(DIALECT, _type_json(row[at["data_type"]])).native,
                _flag(row[at[_NULL_FLAG]]),
                _comment(row[at["comment"]]),
            )
            for row in rows
        ]

    def sample(self, ref: TableRef, fields: Sequence[pa.Field], rows: int) -> Iterator[pa.Table]:
        """The first ``rows`` rows of ``fields``, as Arrow batches cast to the catalog types."""
        conn = self._connection()
        database = self._databases.get(ref.parts)
        if database is None:
            raise UsageError(f"the columns of {ref.display} were not read by this source")
        statement = gate.Statement(
            "sf.sample", DIALECT, sample_text(database, ref, fields, rows), ()
        )
        schema = pa.schema(fields)
        cursor = self._start(conn)
        try:
            gate.execute_readonly(cursor, statement)
            for batch in cursor.fetch_arrow_batches():
                yield cast_to_schema(batch, schema)
            if self._cancelled:
                raise _Cancelled("the read was cancelled")
        except GeneratorExit:
            self._finish(cursor)
            raise
        except BaseException:
            with contextlib.suppress(Exception):
                self._finish(cursor)
            raise
        self._finish(cursor)

    def cancel(self) -> None:
        """Stop the running statement; called from the watchdog thread.

        A query whose id is known is aborted. A query that Snowflake reports as already done
        (its rows are downloading) or whose id is not known yet (the statement is still being
        sent) is stopped by closing the session.
        """
        with self._lock:
            self._cancelled = True
            cursor = self._cursor
            conn = self._conn
        if cursor is None:
            return
        query_id = getattr(cursor, "sfqid", None)
        aborted = False
        if query_id:
            try:
                aborted = bool(cursor.abort_query(query_id))
            except Exception:
                aborted = False
        if not aborted and conn is not None:
            conn.close(retry=False)

    def close(self) -> None:
        conn, self._conn = self._conn, None
        if conn is not None:
            conn.close()

    def _listing(self, schema: str | None) -> list[CatalogRow]:
        """The tables of the session's schema (when ``schema`` is that schema or not given and
        the source names one) or of the session's database, read once per connection."""
        own = self._spec.schema
        in_schema = own is not None and (schema is None or schema.casefold() == own.casefold())
        scope = "SCHEMA" if in_schema else "DATABASE"
        cached = self._listings.get(scope)
        if cached is not None:
            return cached
        text = _TABLES_IN_SCHEMA if in_schema else _TABLES_IN_DATABASE
        rows, names = self._query("sf.tables", text)
        _check_limit(rows, "SHOW TABLES", "the table list")
        name, schema_name, database = (
            _index(names, key, "SHOW TABLES") for key in ("name", "schema_name", "database_name")
        )
        listing: list[CatalogRow] = [
            (str(row[schema_name]), str(row[name]), str(row[database])) for row in rows
        ]
        self._listings[scope] = listing
        return listing

    def _described(self, ref: TableRef, database: str) -> pa.Schema:
        rows, names = self._query("sf.describe", describe_text(database, ref))
        _check_limit(rows, "DESCRIBE TABLE", f"the column list of {ref.display}")
        column, kind, nullable = (
            _index(names, key, "DESCRIBE TABLE") for key in ("name", "type", _NULL_FLAG)
        )
        return self._schema(
            ref, [(row[column], str(row[kind]), _flag(row[nullable])) for row in rows]
        )

    def _schema(self, ref: TableRef, columns: list[tuple[Any, str, bool]]) -> pa.Schema:
        if not columns:
            raise SourceError(
                "read-access",
                f"the role cannot read the columns of {ref.display}",
                hint="grant the role SELECT on the table",
            )
        return pa.schema(
            [
                typemap.mapping(DIALECT, native).field(str(name), nullable, DIALECT)
                for name, native, nullable in columns
            ]
        )

    def _connection(self) -> Any:
        if self._conn is None:
            raise UsageError("the Snowflake connection is not open")
        return self._conn

    def _start(self, conn: Any) -> Any:
        cursor = conn.cursor()
        with self._lock:
            self._cursor = cursor
        return cursor

    def _finish(self, cursor: Any) -> None:
        with self._lock:
            if self._cursor is cursor:
                self._cursor = None
        cursor.close()

    def _query(self, template_id: str, text: str) -> tuple[list[tuple[Any, ...]], list[str]]:
        cursor = self._start(self._connection())
        try:
            gate.execute_readonly(cursor, gate.Statement(template_id, DIALECT, text))
            names = [str(column[0]).lower() for column in cursor.description or ()]
            rows = [tuple(row) for row in cursor.fetchall()]
        finally:
            self._finish(cursor)
        return rows, names


class SnowflakeSource(SqlSource):
    """A read-only connection to one Snowflake database."""

    def __init__(
        self,
        spec: SourceSpec,
        *,
        connect: Callable[..., Any] | None = None,
        notice: Callable[[str], None] | None = None,
    ) -> None:
        super().__init__(SnowflakeAdapter(spec, connect=connect), notice=notice)


def connect_kwargs(
    spec: SourceSpec, secrets: SecretValues, *, timeout: int = STATEMENT_TIMEOUT
) -> dict[str, Any]:
    """The keyword arguments for ``snowflake.connector.connect``; they hold the secret.

    Every keyword is a field of the connector's ``ConnectionConfig`` (a unit test checks it
    against the installed connector, which accepts unknown names silently). No saved connection
    is named, so no ``connections.toml`` profile is loaded, and temporary credentials are not
    stored. ``timeout`` bounds each statement on the server and in the connector.
    """
    kwargs: dict[str, Any] = {
        "account": spec.account,
        "user": spec.username,
        "database": spec.database,
        "login_timeout": CONNECT_TIMEOUT,
        "connect_timeout": CONNECT_TIMEOUT,
        "query_timeout": timeout,
        "session_parameters": {"STATEMENT_TIMEOUT_IN_SECONDS": timeout},
        "timezone": "UTC",
        "client_store_temporary_credential": False,
        "arrow_number_to_decimal": True,
        "force_microsecond_precision": True,
    }
    for key in ("schema", "warehouse", "role"):
        value = getattr(spec, key)
        if value:
            kwargs[key] = value
    if spec.auth == "pat":
        kwargs["authenticator"] = PAT_AUTHENTICATOR
        kwargs["token"] = secrets.token
    else:
        kwargs["authenticator"] = KEYPAIR_AUTHENTICATOR
        kwargs["private_key_file"] = os.path.expanduser(spec.private_key_file or "")
        if secrets.key_passphrase is not None:
            kwargs["private_key_password"] = secrets.key_passphrase
    return kwargs


def table_of(database: str, ref: TableRef) -> Any:
    """``"DATABASE"."SCHEMA"."TABLE"`` as a sqlglot table, every part quoted as it is spelled."""
    from sqlglot import exp

    return exp.Table(
        this=exp.to_identifier(ref.parts[1], quoted=True),
        db=exp.to_identifier(ref.parts[0], quoted=True),
        catalog=exp.to_identifier(database, quoted=True),
    )


def columns_text(database: str, ref: TableRef) -> str:
    """``SHOW COLUMNS IN TABLE "DATABASE"."SCHEMA"."TABLE"``."""
    from sqlglot import exp

    show = exp.Show(this="COLUMNS", scope=table_of(database, ref), scope_kind="TABLE")
    return str(show.sql(dialect=DIALECT))


def catalog_text(database: str, schema: str | None) -> str:
    """``SHOW COLUMNS IN SCHEMA "DATABASE"."SCHEMA"`` (``IN DATABASE`` without a schema)."""
    from sqlglot import exp

    if schema is None:
        scope = exp.Table(this=exp.to_identifier(database, quoted=True))
        kind = "DATABASE"
    else:
        scope = exp.Table(
            this=exp.to_identifier(schema, quoted=True),
            db=exp.to_identifier(database, quoted=True),
        )
        kind = "SCHEMA"
    show = exp.Show(this="COLUMNS", scope=scope, scope_kind=kind)
    return str(show.sql(dialect=DIALECT))


def describe_text(database: str, ref: TableRef) -> str:
    """``DESCRIBE TABLE "DATABASE"."SCHEMA"."TABLE"``."""
    from sqlglot import exp

    return str(exp.Describe(this=table_of(database, ref), kind="TABLE").sql(dialect=DIALECT))


def sample_text(database: str, ref: TableRef, fields: Sequence[pa.Field], rows: int) -> str:
    """``SELECT "col", ... FROM "DATABASE"."SCHEMA"."TABLE" LIMIT rows``, quoted by sqlglot."""
    from sqlglot import exp

    columns = [exp.column(exp.to_identifier(field.name, quoted=True)) for field in fields]
    select = exp.select(*columns).from_(table_of(database, ref)).limit(rows)
    return str(select.sql(dialect=DIALECT))


def _checked_auth(spec: SourceSpec) -> str:
    auth = spec.auth or ("keypair" if spec.private_key_file else None)
    if auth is None:
        raise UsageError(
            "a Snowflake source needs a sign-in method",
            hint="add auth=keypair with private_key_file=PATH, or auth=pat, to --source or the "
            "profile",
        )
    if auth == "keypair":
        if not spec.private_key_file:
            raise UsageError(
                "auth=keypair needs private_key_file, the path of the private key file",
                hint="add private_key_file=PATH to --source or the profile",
            )
        if not os.path.isfile(os.path.expanduser(spec.private_key_file)):
            raise UsageError(f"the private key file {spec.private_key_file!r} does not exist")
    elif spec.private_key_file:
        raise UsageError(f"auth={auth} takes no private_key_file (only auth=keypair does)")
    return auth


def _check_limit(rows: list[tuple[Any, ...]], command: str, what: str) -> None:
    if len(rows) >= SHOW_LIMIT:
        raise SourceError(
            "truncated-catalog",
            f"{command} returned {SHOW_LIMIT:,} rows, Snowflake's output limit, so {what} may be "
            "cut short",
            hint="name the schema in --source (snowflake://USER@ACCOUNT/DATABASE/SCHEMA)",
        )


def _index(names: list[str], key: str, command: str) -> int:
    try:
        return names.index(key)
    except ValueError:
        raise DataLoadError(f"the answer of {command} has no {key!r} column") from None


def _type_json(value: object) -> str:
    """The ``data_type`` of a ``SHOW COLUMNS`` row as JSON text (a driver may parse it)."""
    return value if isinstance(value, str) else json.dumps(value)


def _comment(value: object) -> str | None:
    """A ``comment`` of ``SHOW COLUMNS``: empty or missing is no comment."""
    if value is None or value == "":
        return None
    return str(value)


def _flag(value: object) -> bool:
    """A ``null?`` value of ``SHOW COLUMNS`` (``true``/``false``) or ``DESCRIBE`` (``Y``/``N``)."""
    return str(value).strip().lower() in _TRUE


def _snowflake() -> Any:
    try:
        import snowflake.connector
    except ImportError:
        raise ExtraNotInstalledError("snowflake", "reading a live Snowflake table") from None
    return snowflake.connector


def _snowflake_errors() -> Any:
    from snowflake.connector import errors

    return errors


__all__ = [
    "DEFAULT_SCHEMA",
    "SHOW_LIMIT",
    "TLS_DEFAULT",
    "SnowflakeAdapter",
    "SnowflakeSource",
    "columns_text",
    "connect_kwargs",
    "describe_text",
    "sample_text",
    "table_of",
]
