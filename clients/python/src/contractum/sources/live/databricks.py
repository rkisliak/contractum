"""A live Databricks table (the optional ``databricks`` extra).

``open_databricks(spec)`` is the registry target. A source with a workspace host
(``databricks://HOST/CATALOG/SCHEMA?http_path=...``) reads through databricks-sql-connector 4.x
on a SQL warehouse or cluster (``DatabricksSource``, a ``SqlSource`` over ``DatabricksAdapter``).
A source without one (``databricks:///CATALOG/SCHEMA``) means the Spark session of the Databricks
runtime the code runs in (``databricks_spark``), with no credentials.

Sign-in (``auth`` in the URL or profile) is one of two methods, both without a browser:

- ``pat`` (the default without ``client_id``): a personal access token from
  ``CONTRACTUM_SOURCE_TOKEN`` or the keyring, passed as ``access_token``.
- ``m2m`` (the default with ``client_id``): an OAuth service principal. Its secret comes from
  ``CONTRACTUM_SOURCE_CLIENT_SECRET`` or the keyring; databricks-sdk's ``oauth_service_principal``
  turns it into tokens, through a ``Config`` that reads no environment variable and no config file
  (``ExplicitConfig``, ``config_file`` set to the null device), so ``~/.databrickscfg`` and
  ``DATABRICKS_*`` variables are never used.

Without the token or the secret the source is refused before connecting, so the connector never
falls back to its browser sign-in. Telemetry is off (``enable_telemetry=False``). Transport
security is the connector's default (HTTPS with a verified server certificate).

Catalog reads go through Unity Catalog's information schema with named parameters: the tables of
the schema (``<catalog>.information_schema.tables``), matched by the client (exact spelling first,
then one case-insensitive match), and the columns with ``DESCRIBE TABLE EXTENDED ... AS JSON``
(Databricks SQL or Runtime 16.2 and later), whose answer has each column's nullability. When that
statement fails or its answer cannot be read, ``<catalog>.information_schema.columns`` answers
instead, and the descriptor says which one did (``columns_from``). Plain ``DESCRIBE TABLE`` has no
nullability and is never used.

Every statement runs on the SQL warehouse or cluster named by ``http_path``, which starts if it is
stopped and may be billed, so one notice names it before the connection opens. Time bounds: the
server stops each statement after the largest ``--timeout`` (``STATEMENT_TIMEOUT``), the
connector's socket timeout and retry loop are cut to fit the default read timeout (by default the
connector retries for 15 minutes), and the client deadline cancels the running statement
(``cursor.cancel``). Nothing is retried after a timeout. These behaviours follow the connector's
source and Databricks' documentation; they are tested against a faithful fake, not a live
workspace.
"""

from __future__ import annotations

import contextlib
import dataclasses
import functools
import json
import os
import re
import threading
from collections.abc import Callable, Iterator, Mapping, Sequence
from typing import Any

import pyarrow as pa

from contractum.errors import ExtraNotInstalledError, SourceError, UsageError
from contractum.sources.live import LiveSource, SourceDescriptor, TableRef, gate, typemap
from contractum.sources.live.catalog import CatalogColumn
from contractum.sources.live.credentials import SecretValues, missing_secret_hint, resolve_secrets
from contractum.sources.live.limits import CONNECT_TIMEOUT, DEFAULT_TIMEOUT, MAX_TIMEOUT
from contractum.sources.live.redact import Redactor
from contractum.sources.live.spec import SourceSpec
from contractum.sources.live.sqlbase import (
    CatalogRow,
    ConnectFailure,
    SqlAdapter,
    SqlSource,
    cast_to_schema,
    stderr_notice,
)

DIALECT = "databricks"
# Every statement stops after the largest --timeout on the server (a backstop to the client).
STATEMENT_TIMEOUT = MAX_TIMEOUT
DEFAULT_SCHEMA = "default"
TLS_DEFAULT = "HTTPS, server certificate verified (connector default)"
COLUMNS_FROM_JSON = "DESCRIBE TABLE EXTENDED AS JSON"
COLUMNS_FROM_INFORMATION_SCHEMA = "information_schema.columns"
INFORMATION_SCHEMA = "information_schema"
FETCH_ROWS = 10_000
"""Rows asked for per ``fetchmany_arrow`` call of a sample."""

# The connector retries failed requests for up to 15 minutes by default (30 attempts); these
# keep every retry loop, socket wait included, inside the default read timeout.
SOCKET_TIMEOUT = DEFAULT_TIMEOUT
RETRY_ATTEMPTS = 5
RETRY_SECONDS = float(DEFAULT_TIMEOUT)
RETRY_DELAY_MAX = 5.0

# Words of a statement stopped by the client or by the server's STATEMENT_TIMEOUT.
_CANCEL_WORDS = ("statement_timeout", "timed out", "timeout", "canceled", "cancelled")
# Words of a refused sign-in (HTTP 401/403 from the workspace, an OAuth client refused).
_SIGN_IN_WORDS = (
    "401",
    "403",
    "unauthorized",
    "unauthenticated",
    "forbidden",
    "invalid access token",
    "invalid_client",
    "authentication",
    "credential",
)
_WAREHOUSE_PATH = re.compile(r"/sql/1\.0/(?:warehouses|endpoints)/([A-Za-z0-9]+)/?")
_CLUSTER_PATH = re.compile(r"/sql/protocolv1/o/\d+/([A-Za-z0-9-]+)/?", re.ASCII)


class _Cancelled(Exception):
    """The client deadline stopped the running statement."""


class DatabricksAdapter(SqlAdapter):
    """The Databricks SQL side of a ``SqlSource``: connection, catalog statements, the sample."""

    label = "Databricks"
    missing_table_hint = (
        "pass --table SCHEMA.TABLE; Databricks lists only the tables the principal may see, so "
        "grant it USE CATALOG, USE SCHEMA and SELECT"
    )

    def __init__(
        self,
        spec: SourceSpec,
        *,
        connect: Callable[..., Any] | None = None,
        notice: Callable[[str], None] | None = None,
    ) -> None:
        """Check ``spec`` and load its secrets; the connection opens in ``connect()``.

        ``connect`` replaces ``databricks.sql.connect`` (tests pass a fake) and gets the same
        keyword arguments; ``notice`` shows the compute notice (one line on stderr by default).
        """
        host, catalog = spec.host, spec.catalog
        if host is None or catalog is None:
            raise UsageError("a Databricks SQL source needs a workspace host and a catalog")
        if not spec.http_path:
            raise UsageError(
                "a Databricks source needs http_path, the SQL warehouse or cluster to run on",
                hint="add ?http_path=/sql/1.0/warehouses/ID to --source or http_path to the "
                "profile (the warehouse's connection details show it)",
            )
        auth = _checked_auth(spec)
        spec = dataclasses.replace(spec, auth=auth)
        driver = _databricks_sql()
        self.redactor = Redactor()
        self._secrets = resolve_secrets(spec, self.redactor)
        if auth == "pat" and self._secrets.token is None:
            raise UsageError(
                "auth=pat needs a personal access token", hint=missing_secret_hint(spec)
            )
        if auth == "m2m":
            if self._secrets.client_secret is None:
                raise UsageError(
                    "auth=m2m needs the OAuth secret of the service principal",
                    hint=missing_secret_hint(spec),
                )
            _databricks_sdk()
        self._spec = spec
        self._auth = auth
        self.user: str | None = (
            f"service principal {spec.client_id}" if auth == "m2m" else "personal access token"
        )
        self.default_schema = spec.schema or DEFAULT_SCHEMA
        self.statement_timeout = STATEMENT_TIMEOUT
        self.descriptor = SourceDescriptor(
            kind="databricks",
            host=host,
            port=None,
            database=catalog,
            schema=spec.schema,
            auth=auth,
            tls=TLS_DEFAULT,
        )
        self._catalog = catalog
        self._opener = connect if connect is not None else driver.connect
        self._notice = notice if notice is not None else stderr_notice
        self._conn: Any = None
        self._lock = threading.Lock()
        self._cursor: Any = None
        self._cancelled = False
        self._listings: dict[str | None, list[CatalogRow]] = {}

    def __repr__(self) -> str:
        return f"DatabricksAdapter({self.descriptor.host!r}, {self._catalog!r})"

    def connect(self) -> None:
        self._notice(compute_notice(self._spec.http_path or ""))
        self._conn = self._opener(**connect_kwargs(self._spec, self._secrets))

    def notice_before_sample(self) -> str | None:
        # The compute notice is shown once before the connection opens (every statement runs on
        # the warehouse or cluster, catalog reads included).
        return None

    def limit_statements(self, seconds: int) -> None:
        """A new bounded read or check starts: forget an earlier cancel.

        The server's statement timeout is fixed when the session opens (the largest
        ``--timeout``); the client deadline cancels the running statement.
        """
        with self._lock:
            self._cancelled = False

    def classify_connect_error(self, exc: Exception) -> ConnectFailure:
        text = str(exc).lower()
        return "sign-in" if any(word in text for word in _SIGN_IN_WORDS) else "connect"

    def is_cancelled(self, exc: Exception) -> bool:
        if isinstance(exc, _Cancelled) or self._cancelled:
            return True
        errors = _databricks_errors()
        text = str(exc).lower()
        return isinstance(exc, errors.Error) and any(word in text for word in _CANCEL_WORDS)

    def sign_in_hint(self) -> str:
        secret = missing_secret_hint(self._spec)
        if self._auth == "m2m":
            return (
                "check client_id and that the service principal has this OAuth secret and access "
                f"to the workspace; {secret}"
            )
        return f"check the personal access token and that it has not expired; {secret}"

    def resolve_rows(self, schema: str | None, table: str) -> list[CatalogRow]:
        return [row for row in self._listing(schema) if row[1] == table]

    def name_rows(self, schema: str | None) -> list[CatalogRow]:
        return self._listing(schema)

    def table_rows(self, schema: str) -> list[str]:
        return sorted(row[1] for row in self._listing(schema))

    def columns(self, ref: TableRef, handle: object) -> pa.Schema:
        errors = _databricks_errors()
        try:
            rows, names = self._query("dbx.describe_json", describe_text(self._catalog, ref))
            described = _described(rows, names)
        except errors.DatabaseError:
            if self._cancelled:
                raise
            described = None
        if described is not None:
            self.descriptor = dataclasses.replace(self.descriptor, columns_from=COLUMNS_FROM_JSON)
            return _schema(ref, described)
        params = {"schema": ref.parts[0], "table": ref.parts[1]}
        rows, names = self._query("dbx.columns", columns_text(self._catalog), params)
        column, kind, nullable = (
            _index(names, key) for key in ("column_name", "full_data_type", "is_nullable")
        )
        self.descriptor = dataclasses.replace(
            self.descriptor, columns_from=COLUMNS_FROM_INFORMATION_SCHEMA
        )
        return _schema(
            ref,
            [(row[column], str(row[kind]), str(row[nullable]).upper() == "YES") for row in rows],
        )

    def catalog_columns(self, schema: str | None) -> list[CatalogColumn]:
        """The columns of every table of ``schema`` (the source's schema when not given, else of
        every schema but the information schema), with their comments, from the information
        schema; no table row is read."""
        wanted = schema if schema is not None else self._spec.schema
        if wanted is None:
            params = {"skip": INFORMATION_SCHEMA}
        else:
            # Unity Catalog keeps schema names in lower case and matches them that way.
            params = {"schema": wanted.lower()}
        rows, names = self._query(
            "dbx.catalog", catalog_text(self._catalog, wanted is not None), params
        )
        at = {
            key: _index(names, key)
            for key in (
                "table_schema",
                "table_name",
                "column_name",
                "full_data_type",
                "is_nullable",
                "comment",
            )
        }
        return [
            CatalogColumn(
                str(row[at["table_schema"]]),
                str(row[at["table_name"]]),
                str(row[at["column_name"]]),
                str(row[at["full_data_type"]]),
                str(row[at["is_nullable"]]).upper() == "YES",
                None if row[at["comment"]] in (None, "") else str(row[at["comment"]]),
            )
            for row in rows
        ]

    def sample(self, ref: TableRef, fields: Sequence[pa.Field], rows: int) -> Iterator[pa.Table]:
        """The first ``rows`` rows of ``fields``, as Arrow batches cast to the catalog types."""
        conn = self._connection()
        statement = gate.Statement(
            "dbx.sample", DIALECT, sample_text(self._catalog, ref, fields, rows)
        )
        schema = pa.schema(fields)
        cursor = self._start(conn)
        try:
            gate.execute_readonly(cursor, statement)
            while True:
                batch = cursor.fetchmany_arrow(min(rows, FETCH_ROWS))
                if batch.num_rows == 0:
                    break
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
        """Cancel the running statement; called from the watchdog thread."""
        with self._lock:
            self._cancelled = True
            cursor = self._cursor
        if cursor is not None:
            cursor.cancel()

    def close(self) -> None:
        conn, self._conn = self._conn, None
        if conn is not None:
            conn.close()

    def _listing(self, schema: str | None) -> list[CatalogRow]:
        """The tables of ``schema`` (the source's schema when not given), or of every schema
        when neither names one; read once per schema and connection."""
        wanted = schema if schema is not None else self._spec.schema
        cached = self._listings.get(wanted)
        if cached is not None:
            return cached
        if wanted is None:
            params = {"skip": INFORMATION_SCHEMA}
        else:
            # Unity Catalog keeps schema names in lower case and matches them that way.
            params = {"schema": wanted.lower()}
        rows, names = self._query(
            "dbx.tables", tables_text(self._catalog, wanted is not None), params
        )
        schema_at, name_at = _index(names, "table_schema"), _index(names, "table_name")
        listing: list[CatalogRow] = [(str(row[schema_at]), str(row[name_at]), None) for row in rows]
        self._listings[wanted] = listing
        return listing

    def _connection(self) -> Any:
        if self._conn is None:
            raise UsageError("the Databricks connection is not open")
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

    def _query(
        self, template_id: str, text: str, params: Mapping[str, object] | None = None
    ) -> tuple[list[tuple[Any, ...]], list[str]]:
        cursor = self._start(self._connection())
        try:
            gate.execute_readonly(
                cursor, gate.Statement(template_id, DIALECT, text, dict(params or {}))
            )
            names = [str(column[0]).lower() for column in cursor.description or ()]
            rows = [tuple(row) for row in cursor.fetchall()]
        finally:
            self._finish(cursor)
        return rows, names


class DatabricksSource(SqlSource):
    """A read-only connection to one Databricks catalog through a SQL warehouse or cluster."""

    def __init__(
        self,
        spec: SourceSpec,
        *,
        connect: Callable[..., Any] | None = None,
        notice: Callable[[str], None] | None = None,
    ) -> None:
        super().__init__(DatabricksAdapter(spec, connect=connect, notice=notice), notice=notice)


def open_databricks(spec: SourceSpec) -> LiveSource:
    """The source for ``spec``: the running Spark session for ``databricks:///CATALOG/SCHEMA``
    (no host; refused outside a Databricks runtime), the SQL connector otherwise."""
    if spec.host is None:
        from contractum.sources.live import databricks_spark

        return databricks_spark.open_spark(spec)
    return DatabricksSource(spec)


def compute_notice(http_path: str) -> str:
    """The one line shown before connecting: which compute runs the statements."""
    warehouse = _WAREHOUSE_PATH.fullmatch(http_path)
    cluster = _CLUSTER_PATH.fullmatch(http_path)
    if warehouse is not None:
        compute = f"SQL warehouse {warehouse.group(1)}"
    elif cluster is not None:
        compute = f"cluster {cluster.group(1)}"
    else:
        compute = f"the compute at {http_path}"
    return (
        f"Databricks: every statement runs on {compute}; if it is stopped, it starts, and "
        "Databricks may bill for it"
    )


def connect_kwargs(spec: SourceSpec, secrets: SecretValues) -> dict[str, Any]:
    """The keyword arguments for ``databricks.sql.connect``; they hold the secret.

    Every keyword is one the installed connector reads (a unit test checks it, because the
    connector accepts unknown names silently). The token or the service-principal provider is
    always given, so the connector never starts its browser sign-in.
    """
    kwargs: dict[str, Any] = {
        "server_hostname": spec.host,
        "http_path": spec.http_path,
        "session_configuration": {"STATEMENT_TIMEOUT": str(STATEMENT_TIMEOUT)},
        "enable_telemetry": False,
        "_socket_timeout": SOCKET_TIMEOUT,
        "_retry_stop_after_attempts_count": RETRY_ATTEMPTS,
        "_retry_stop_after_attempts_duration": RETRY_SECONDS,
        "_retry_delay_max": RETRY_DELAY_MAX,
    }
    if spec.auth == "m2m":
        kwargs["credentials_provider"] = m2m_credentials(
            spec.host or "", spec.client_id or "", secrets.client_secret or ""
        )
    else:
        kwargs["access_token"] = secrets.token
    return kwargs


def m2m_credentials(
    host: str, client_id: str, client_secret: str
) -> Callable[[], Callable[[], dict[str, str]]]:
    """The connector's ``credentials_provider`` for an OAuth service principal.

    The connector calls it once when it connects; it builds an ``ExplicitConfig`` whose
    credentials strategy is databricks-sdk's ``oauth_service_principal`` and returns that
    config's header factory (fresh ``Authorization`` headers on every call).
    """

    def provider() -> Callable[[], dict[str, str]]:
        from databricks.sdk.core import oauth_service_principal

        config = explicit_config()(
            host=f"https://{host}",
            client_id=client_id,
            client_secret=client_secret,
            auth_type="oauth-m2m",
            config_file=os.devnull,
            credentials_strategy=oauth_service_principal,
            http_timeout_seconds=CONNECT_TIMEOUT,
            retry_timeout_seconds=CONNECT_TIMEOUT,
        )
        authenticate: Callable[[], dict[str, str]] = config.authenticate
        return authenticate

    return provider


@functools.cache
def explicit_config() -> type[Any]:
    """databricks-sdk's ``Config`` without its implicit sources: it reads no ``DATABRICKS_*``
    (or other) environment variable and no ``~/.databrickscfg``; only the given values count."""
    from databricks.sdk.core import Config

    class ExplicitConfig(Config):
        """A ``Config`` of the given values only."""

        @classmethod
        def attributes(cls) -> Any:
            return Config.attributes()

        def _load_from_env(self) -> None:
            return None

        def _known_file_config_loader(self) -> None:
            return None

    return ExplicitConfig


def table_of(catalog: str, ref: TableRef) -> Any:
    """```catalog`.`schema`.`table``` as a sqlglot table, every part quoted as it is spelled."""
    from sqlglot import exp

    return exp.Table(
        this=exp.to_identifier(ref.parts[1], quoted=True),
        db=exp.to_identifier(ref.parts[0], quoted=True),
        catalog=exp.to_identifier(catalog, quoted=True),
    )


def _information_schema(catalog: str, view: str) -> Any:
    """```catalog`.information_schema.view`` as a sqlglot table (only the catalog is quoted)."""
    from sqlglot import exp

    return exp.Table(
        this=exp.to_identifier(view),
        db=exp.to_identifier(INFORMATION_SCHEMA),
        catalog=exp.to_identifier(catalog, quoted=True),
    )


def _bound(column: str, name: str, *, equal: bool = True) -> Any:
    """``column = :name`` (or ``<>``) with a named parameter marker."""
    from sqlglot import exp

    node = exp.EQ if equal else exp.NEQ
    return node(this=exp.column(column), expression=exp.Placeholder(this=name))


def tables_text(catalog: str, in_schema: bool) -> str:
    """The tables of one schema (``:schema``) or of every schema but ``:skip``, by name."""
    from sqlglot import exp

    where = (
        _bound("table_schema", "schema")
        if in_schema
        else _bound("table_schema", "skip", equal=False)
    )
    select = (
        exp.select("table_schema", "table_name")
        .from_(_information_schema(catalog, "tables"))
        .where(where)
        .order_by("table_name")
    )
    return str(select.sql(dialect=DIALECT))


def columns_text(catalog: str) -> str:
    """The columns of the table ``:schema``.``:table`` in column order (the fallback)."""
    from sqlglot import exp

    select = (
        exp.select("column_name", "full_data_type", "is_nullable")
        .from_(_information_schema(catalog, "columns"))
        .where(exp.and_(_bound("table_schema", "schema"), _bound("table_name", "table")))
        .order_by("ordinal_position")
    )
    return str(select.sql(dialect=DIALECT))


def catalog_text(catalog: str, in_schema: bool) -> str:
    """The columns of every table of one schema (``:schema``) or of every schema but ``:skip``,
    with their comments, in schema, table and column order (the catalog export)."""
    from sqlglot import exp

    where = (
        _bound("table_schema", "schema")
        if in_schema
        else _bound("table_schema", "skip", equal=False)
    )
    select = (
        exp.select(
            "table_schema",
            "table_name",
            "column_name",
            "full_data_type",
            "is_nullable",
            "comment",
        )
        .from_(_information_schema(catalog, "columns"))
        .where(where)
        .order_by("table_schema", "table_name", "ordinal_position")
    )
    return str(select.sql(dialect=DIALECT))


def describe_text(catalog: str, ref: TableRef) -> str:
    """``DESCRIBE TABLE EXTENDED `catalog`.`schema`.`table` AS JSON``."""
    table = table_of(catalog, ref).sql(dialect=DIALECT)
    return f"DESCRIBE TABLE EXTENDED {table} AS JSON"


def sample_text(catalog: str, ref: TableRef, fields: Sequence[pa.Field], rows: int) -> str:
    """``SELECT `col`, ... FROM `catalog`.`schema`.`table` LIMIT rows``, quoted by sqlglot."""
    from sqlglot import exp

    columns = [exp.column(exp.to_identifier(field.name, quoted=True)) for field in fields]
    select = exp.select(*columns).from_(table_of(catalog, ref)).limit(rows)
    return str(select.sql(dialect=DIALECT))


def _checked_auth(spec: SourceSpec) -> str:
    auth = spec.auth or ("m2m" if spec.client_id else "pat")
    if auth == "m2m" and not spec.client_id:
        raise UsageError(
            "auth=m2m needs client_id, the application ID of the service principal",
            hint="add client_id=ID to --source or the profile",
        )
    if auth == "pat" and spec.client_id:
        raise UsageError("auth=pat takes no client_id (only auth=m2m does)")
    return auth


def _described(rows: list[tuple[Any, ...]], names: list[str]) -> list[tuple[Any, str, bool]] | None:
    """The columns of a ``DESCRIBE ... AS JSON`` answer, or None when it cannot be read.

    The answer is one row with the ``json_metadata`` text; each entry of its ``columns`` list has
    a ``name``, a ``type`` object and a ``nullable`` flag.
    """
    if len(rows) != 1 or "json_metadata" not in names:
        return None
    text = rows[0][names.index("json_metadata")]
    if not isinstance(text, str):
        return None
    try:
        document = json.loads(text, parse_constant=_no_constant)
    except (ValueError, RecursionError):
        return None
    columns = document.get("columns") if isinstance(document, dict) else None
    if not isinstance(columns, list):
        return None
    found: list[tuple[Any, str, bool]] = []
    for column in columns:
        if not isinstance(column, dict):
            return None
        name, kind, nullable = column.get("name"), column.get("type"), column.get("nullable")
        if (
            not isinstance(name, str)
            or not isinstance(kind, dict)
            or not isinstance(nullable, bool)
        ):
            return None
        found.append((name, json.dumps(kind), nullable))
    return found


def _no_constant(name: str) -> None:
    raise ValueError(f"{name} is not JSON")


def _schema(ref: TableRef, columns: list[tuple[Any, str, bool]]) -> pa.Schema:
    if not columns:
        raise SourceError(
            "read-access",
            f"the principal cannot read the columns of {ref.display}",
            hint="grant it SELECT on the table",
        )
    return pa.schema(
        [
            typemap.mapping(DIALECT, native).field(str(name), nullable, DIALECT)
            for name, native, nullable in columns
        ]
    )


def _index(names: list[str], key: str) -> int:
    from contractum.errors import DataLoadError

    try:
        return names.index(key)
    except ValueError:
        raise DataLoadError(f"the Databricks catalog answer has no {key!r} column") from None


def _databricks_sql() -> Any:
    try:
        import databricks.sql
    except ImportError:
        raise ExtraNotInstalledError("databricks", "reading a live Databricks table") from None
    return databricks.sql


def _databricks_sdk() -> Any:
    try:
        import databricks.sdk.core
    except ImportError:
        raise ExtraNotInstalledError(
            "databricks", "signing in to Databricks with a service principal"
        ) from None
    return databricks.sdk.core


def _databricks_errors() -> Any:
    from databricks.sql import exc

    return exc


__all__ = [
    "COLUMNS_FROM_INFORMATION_SCHEMA",
    "COLUMNS_FROM_JSON",
    "DEFAULT_SCHEMA",
    "TLS_DEFAULT",
    "DatabricksAdapter",
    "DatabricksSource",
    "columns_text",
    "compute_notice",
    "connect_kwargs",
    "describe_text",
    "explicit_config",
    "m2m_credentials",
    "open_databricks",
    "sample_text",
    "table_of",
    "tables_text",
]
