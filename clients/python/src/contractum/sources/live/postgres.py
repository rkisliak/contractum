"""A live PostgreSQL table (the optional ``postgres`` extra, psycopg 3).

``PostgresSource`` is a ``SqlSource`` over ``PostgresAdapter``; the shared flow (name resolution,
row, byte and time bounds, the staged probe and the error boundary) is in ``sqlbase``.

The connection gets every parameter as a keyword argument, never as a connection string: the
password comes from ``credentials.resolve_secrets`` (the environment, then the OS keyring) and is
always passed, empty when there is none, so libpq never falls back to ``PGPASSWORD``; ``passfile``
names a path that cannot exist, so no ``.pgpass`` is read; ``sslcert`` and ``sslkey`` name the same
kind of path, so libpq never sends the client certificate of ``~/.postgresql`` (or ``PGSSLCERT``);
the user name is required and always passed, so ``PGUSER`` and the operating system user never
stand in for it; the explicit ``options`` replace any ``PGOPTIONS``; and the session is read-only
(``default_transaction_read_only`` plus ``conn.read_only``) with a server-side statement timeout
as a backstop, UTC and a ``pg_catalog`` search path. A set ``PGSERVICE`` is refused, because
libpq would read settings from a service file (libpq reads no service file while no service is
named, whatever ``PGSERVICEFILE`` says).

Transport security (``tls_kwargs``): a host that is not a loopback address gets
``sslmode=verify-full`` with the system trust store unless the URL or profile says otherwise; an
``sslrootcert`` path means ``verify-full`` with that CA, ``require`` and ``verify-ca`` are used as
given, and ``disable``, ``allow`` or ``prefer`` are refused. Such a host also gets
``gssencmode=disable``: libpq would otherwise try GSSAPI encryption first whenever a Kerberos
ticket is at hand and then skip TLS, so the connection would not use the TLS mode the report
shows (GSSAPI sign-in over TLS still works). Loopback hosts keep libpq's own behaviour, so local
containers work.

A contract's table name never enters SQL text: it is looked up in ``pg_class`` as a bound
parameter, and only the names the catalog returns are quoted into the sample query with
``sql.Identifier``. Every statement goes through ``gate.execute_readonly``. The sample is read
through a named (server-side) cursor in growing batches, so a slow table still delivers its first
rows before the deadline.

Column types come from the catalog (``typemap.postgres_mapping``), never from the driver. Values
of uuid, json, jsonb, inet, money, interval, enum and unbounded ``numeric`` columns are turned into
text client-side (the sample statement has no cast); a column whose type is not comparable is
never read.
"""

from __future__ import annotations

import contextlib
import ipaddress
import itertools
import json
import os
from collections.abc import Callable, Iterator, Sequence
from typing import TYPE_CHECKING, Any, LiteralString

import pyarrow as pa

from contractum.errors import ConfigError, DataLoadError, ExtraNotInstalledError, UsageError
from contractum.sources.live import SourceDescriptor, TableRef, gate, typemap
from contractum.sources.live.catalog import CatalogColumn
from contractum.sources.live.credentials import missing_secret_hint, resolve_secrets
from contractum.sources.live.limits import CONNECT_TIMEOUT, MAX_TIMEOUT
from contractum.sources.live.redact import Redactor
from contractum.sources.live.spec import SourceSpec
from contractum.sources.live.sqlbase import (
    CatalogRow,
    ConnectFailure,
    SqlAdapter,
    SqlSource,
)

if TYPE_CHECKING:
    import psycopg

DIALECT = "postgres"
# The server stops any one statement after the largest --timeout; the client deadline of the
# read is the real bound (a streamed read is many statements).
STATEMENT_TIMEOUT = MAX_TIMEOUT
# Rows per fetch of the sample: small at first, so a slow table delivers rows early, then larger.
FIRST_BATCH = 100
FETCH_BATCH = 10_000
CANCEL_TIMEOUT = 10.0
# libpq 16 is the first to accept sslrootcert=system.
_SYSTEM_ROOTS_LIBPQ = 160_000
SYSTEM_ROOTS = "system"

# libpq reads no password file here: the path cannot exist (the null device is no directory), so
# libpq also prints no "not a plain file" warning.
NO_PASSFILE = os.path.join(os.devnull, "none")
# The same kind of path for the client certificate and its key: libpq finds no certificate there
# and sends none, whatever ~/.postgresql, PGSSLCERT or PGSSLKEY hold.
NO_CLIENT_CERT = os.path.join(os.devnull, "no-client-certificate")
_SERVICE_VARIABLE = "PGSERVICE"
# Words of a libpq message that mean the server refused the sign-in, not the connection.
_SIGN_IN_WORDS = ("password", "authentication", "fe_sendauth", 'role "', "pg_hba.conf")
_WEAK_MODES = frozenset({"disable", "allow", "prefer"})
_OPTIONS = (
    f"-c default_transaction_read_only=on -c statement_timeout={STATEMENT_TIMEOUT * 1000} "
    "-c TimeZone=UTC -c search_path=pg_catalog"
)

_RESOLVE_IN_SCHEMA: LiteralString = (
    "SELECT n.nspname, c.relname, c.oid FROM pg_catalog.pg_class AS c "
    "JOIN pg_catalog.pg_namespace AS n ON n.oid = c.relnamespace "
    "WHERE c.relname = %s AND n.nspname = %s AND c.relkind IN ('r', 'v', 'm', 'p', 'f')"
)
_RESOLVE_ANY_SCHEMA: LiteralString = (
    "SELECT n.nspname, c.relname, c.oid FROM pg_catalog.pg_class AS c "
    "JOIN pg_catalog.pg_namespace AS n ON n.oid = c.relnamespace "
    "WHERE c.relname = %s "
    "AND NOT n.nspname IN ('pg_catalog', 'information_schema', 'pg_toast') "
    "AND c.relkind IN ('r', 'v', 'm', 'p', 'f')"
)
_NAMES_IN_SCHEMA: LiteralString = (
    "SELECT n.nspname, c.relname, c.oid FROM pg_catalog.pg_class AS c "
    "JOIN pg_catalog.pg_namespace AS n ON n.oid = c.relnamespace "
    "WHERE n.nspname = %s AND c.relkind IN ('r', 'v', 'm', 'p', 'f')"
)
_NAMES_ANY_SCHEMA: LiteralString = (
    "SELECT n.nspname, c.relname, c.oid FROM pg_catalog.pg_class AS c "
    "JOIN pg_catalog.pg_namespace AS n ON n.oid = c.relnamespace "
    "WHERE NOT n.nspname IN ('pg_catalog', 'information_schema', 'pg_toast') "
    "AND c.relkind IN ('r', 'v', 'm', 'p', 'f')"
)
_TABLES: LiteralString = (
    "SELECT c.relname FROM pg_catalog.pg_class AS c "
    "JOIN pg_catalog.pg_namespace AS n ON n.oid = c.relnamespace "
    "WHERE n.nspname = %s AND c.relkind IN ('r', 'v', 'm', 'p', 'f') "
    "ORDER BY c.relname"
)
_COLUMNS: LiteralString = (
    "SELECT a.attname, t.typname, t.typcategory, t.typtype, a.atttypmod, "
    "e.typname AS element_name, t.typtypmod, a.attnotnull "
    "FROM pg_catalog.pg_attribute AS a "
    "JOIN pg_catalog.pg_type AS t ON t.oid = a.atttypid "
    "JOIN pg_catalog.pg_namespace AS tn ON tn.oid = t.typnamespace "
    "LEFT JOIN pg_catalog.pg_type AS e ON e.oid IN (t.typelem, t.typbasetype) AND e.oid <> 0 "
    "WHERE a.attrelid = %s AND a.attnum > 0 AND NOT a.attisdropped "
    "ORDER BY a.attnum"
)

# pg_description matches on objoid and objsubid only: objsubid is a column number only for
# columns of pg_class relations (0 for every other object), so attnum > 0 cannot match another
# catalog's row (no ::regclass cast is needed for classoid).
_CATALOG_SELECT: LiteralString = (
    "SELECT n.nspname, c.relname, a.attname, t.typname, t.typcategory, t.typtype, a.atttypmod, "
    "e.typname AS element_name, t.typtypmod, a.attnotnull, d.description "
    "FROM pg_catalog.pg_attribute AS a "
    "JOIN pg_catalog.pg_class AS c ON c.oid = a.attrelid "
    "JOIN pg_catalog.pg_namespace AS n ON n.oid = c.relnamespace "
    "JOIN pg_catalog.pg_type AS t ON t.oid = a.atttypid "
    "LEFT JOIN pg_catalog.pg_type AS e ON e.oid IN (t.typelem, t.typbasetype) AND e.oid <> 0 "
    "LEFT JOIN pg_catalog.pg_description AS d ON d.objoid = c.oid AND d.objsubid = a.attnum "
    "WHERE a.attnum > 0 AND NOT a.attisdropped AND c.relkind IN ('r', 'v', 'm', 'p', 'f') "
)
_CATALOG_ORDER: LiteralString = "ORDER BY n.nspname, c.relname, a.attnum"
_CATALOG_IN_SCHEMA: LiteralString = _CATALOG_SELECT + "AND n.nspname = %s " + _CATALOG_ORDER
_CATALOG_ANY_SCHEMA: LiteralString = (
    _CATALOG_SELECT
    + "AND NOT n.nspname IN ('pg_catalog', 'information_schema', 'pg_toast') "
    + _CATALOG_ORDER
)

_Row = tuple[Any, ...]


class PostgresAdapter(SqlAdapter):
    """The PostgreSQL side of a ``SqlSource``: connection, catalog statements and the sample."""

    label = "PostgreSQL"
    default_schema = "public"
    statement_timeout = STATEMENT_TIMEOUT
    missing_table_hint = "pass --table SCHEMA.TABLE"

    def __init__(self, spec: SourceSpec, *, connect: Callable[..., Any] | None = None) -> None:
        """Check ``spec`` and load its secret; the connection opens in ``connect()``.

        ``connect`` replaces ``psycopg.connect`` (tests pass a recording connection); it gets the
        same keyword arguments.
        """
        if spec.host is None or spec.database is None:
            raise UsageError("a PostgreSQL source needs a host and a database")
        if not spec.username:
            # libpq would sign in as PGUSER or the operating system user instead.
            raise UsageError(
                "a PostgreSQL source needs a user name",
                hint="put it in the URL (postgresql://USER@HOST:5432/DB) "
                "or set username in the source profile",
            )
        if os.environ.get(_SERVICE_VARIABLE):
            raise ConfigError(
                "PGSERVICE is set, and a live PostgreSQL source never reads a service file",
                hint="unset PGSERVICE for this command; --source holds every connection setting",
            )
        driver = _psycopg()
        tls, posture = _tls(spec)
        if tls.get("sslrootcert") == SYSTEM_ROOTS and driver.pq.version() < _SYSTEM_ROOTS_LIBPQ:
            raise UsageError(
                "this libpq is older than version 16 and cannot use the system certificate store",
                hint="set sslrootcert to a CA file in --source, or install psycopg[binary]",
            )
        self.redactor = Redactor()
        self._password = resolve_secrets(spec, self.redactor).password
        self.user: str | None = spec.username
        self.descriptor = SourceDescriptor(
            kind="postgres",
            host=spec.host,
            port=spec.port,
            database=spec.database,
            schema=None,
            auth="password" if self._password is not None else "none",
            tls=posture,
        )
        self._spec = spec
        self._tls = tls
        self._gss = {} if is_loopback(spec.host) else {"gssencmode": "disable"}
        self._opener = connect if connect is not None else driver.connect
        self._conn: psycopg.Connection[_Row] | None = None
        self._cursor_numbers = itertools.count(1)

    def __repr__(self) -> str:
        return f"PostgresAdapter({self.descriptor.host!r}, {self.descriptor.database!r})"

    def connect(self) -> None:
        self._conn = self._opener(**self.connect_kwargs())
        self._conn.read_only = True

    def connect_kwargs(self) -> dict[str, Any]:
        """The keyword arguments for ``psycopg.connect`` (they hold the password)."""
        return {
            "host": self._spec.host,
            "port": self._spec.port,
            "dbname": self._spec.database,
            "user": self._spec.username,
            "password": self._password or "",
            "passfile": NO_PASSFILE,
            "sslcert": NO_CLIENT_CERT,
            "sslkey": NO_CLIENT_CERT,
            "connect_timeout": CONNECT_TIMEOUT,
            "options": _OPTIONS,
            **self._tls,
            **self._gss,
        }

    def notice_before_sample(self) -> str | None:
        return None

    def limit_statements(self, seconds: int) -> None:
        """Nothing to do: ``cancel_safe`` stops any running statement, and the session's
        statement timeout is the backstop."""

    def classify_connect_error(self, exc: Exception) -> ConnectFailure:
        text = str(exc).lower()
        return "sign-in" if any(word in text for word in _SIGN_IN_WORDS) else "connect"

    def is_cancelled(self, exc: Exception) -> bool:
        return type(exc).__name__ == "QueryCanceled"

    def sign_in_hint(self) -> str:
        return f"check the user name; {missing_secret_hint(self._spec)}"

    def resolve_rows(self, schema: str | None, table: str) -> list[CatalogRow]:
        if schema is None:
            return _catalog_rows(self._query("pg.resolve", _RESOLVE_ANY_SCHEMA, (table,)))
        return _catalog_rows(self._query("pg.resolve", _RESOLVE_IN_SCHEMA, (table, schema)))

    def name_rows(self, schema: str | None) -> list[CatalogRow]:
        if schema is None:
            return _catalog_rows(self._query("pg.names", _NAMES_ANY_SCHEMA, ()))
        return _catalog_rows(self._query("pg.names", _NAMES_IN_SCHEMA, (schema,)))

    def table_rows(self, schema: str) -> list[str]:
        return [str(row[0]) for row in self._query("pg.tables", _TABLES, (schema,))]

    def columns(self, ref: TableRef, handle: object) -> pa.Schema:
        rows = self._query("pg.columns", _COLUMNS, (handle,))
        return pa.schema(
            [
                typemap.postgres_mapping(
                    str(typname),
                    str(category),
                    str(typtype),
                    int(typmod),
                    None if element is None else str(element),
                    int(domain),
                ).field(str(name), not bool(notnull), DIALECT)
                for name, typname, category, typtype, typmod, element, domain, notnull in rows
            ]
        )

    def catalog_columns(self, schema: str | None) -> list[CatalogColumn]:
        """The columns of every relation of ``schema`` (or of every user schema), no row read."""
        if schema is None:
            rows = self._query("pg.catalog", _CATALOG_ANY_SCHEMA, ())
        else:
            rows = self._query("pg.catalog", _CATALOG_IN_SCHEMA, (schema,))
        return [
            CatalogColumn(
                str(nspname),
                str(relname),
                str(name),
                typemap.postgres_type_text(
                    str(typname),
                    str(category),
                    str(typtype),
                    int(typmod),
                    None if element is None else str(element),
                    int(domain),
                ),
                not bool(notnull),
                None if comment is None else str(comment),
            )
            for (
                nspname,
                relname,
                name,
                typname,
                category,
                typtype,
                typmod,
                element,
                domain,
                notnull,
                comment,
            ) in rows
        ]

    def sample(self, ref: TableRef, fields: Sequence[pa.Field], rows: int) -> Iterator[pa.Table]:
        """The first ``rows`` rows of ``fields`` through a named cursor, in growing batches."""
        conn = self._connection()
        psql = _sql()
        query = psql.SQL("SELECT {columns} FROM {schema}.{table} LIMIT {limit}").format(
            columns=psql.SQL(", ").join(psql.Identifier(field.name) for field in fields),
            schema=psql.Identifier(ref.parts[0]),
            table=psql.Identifier(ref.parts[1]),
            limit=psql.Literal(rows),
        )
        schema = pa.schema(fields)
        statement = gate.Statement("pg.sample", DIALECT, query.as_string(conn), ())
        cursor = conn.cursor(name=f"contractum_sample_{next(self._cursor_numbers)}")
        try:
            gate.execute_readonly(cursor, statement, query)
            size = FIRST_BATCH
            while True:
                chunk = cursor.fetchmany(size)
                if not chunk:
                    break
                arrays = [
                    _column(field, [row[index] for row in chunk])
                    for index, field in enumerate(fields)
                ]
                yield pa.Table.from_arrays(arrays, schema=schema)
                size = min(size * 2, FETCH_BATCH)
        except GeneratorExit:
            self._end_sample(cursor)
            raise
        except BaseException:
            self._drop_sample(cursor)
            raise
        self._end_sample(cursor)

    def cancel(self) -> None:
        if self._conn is not None:
            self._conn.cancel_safe(timeout=CANCEL_TIMEOUT)

    def close(self) -> None:
        if self._conn is not None:
            conn, self._conn = self._conn, None
            conn.close()

    def _end_sample(self, cursor: Any) -> None:
        """Close the sample cursor and end its read-only transaction."""
        cursor.close()
        self._connection().rollback()

    def _drop_sample(self, cursor: Any) -> None:
        """Close the sample cursor after an error; a failing cleanup must not hide the error."""
        conn = self._conn
        with contextlib.suppress(Exception):
            cursor.close()
        if conn is not None:
            with contextlib.suppress(Exception):
                conn.rollback()

    def _connection(self) -> psycopg.Connection[_Row]:
        if self._conn is None:
            raise UsageError("the PostgreSQL connection is not open")
        return self._conn

    def _query(
        self, template_id: str, text: LiteralString, params: tuple[object, ...]
    ) -> list[_Row]:
        conn = self._connection()
        query = _sql().SQL(text)
        statement = gate.Statement(template_id, DIALECT, query.as_string(conn), params)
        with conn.cursor() as cursor:
            gate.execute_readonly(cursor, statement, query)
            return cursor.fetchall()


class PostgresSource(SqlSource):
    """A read-only connection to one PostgreSQL database (opened on first use)."""

    def __init__(self, spec: SourceSpec, *, connect: Callable[..., Any] | None = None) -> None:
        super().__init__(PostgresAdapter(spec, connect=connect))


def tls_kwargs(spec: SourceSpec) -> dict[str, str]:
    """The libpq TLS keywords for ``spec`` (see the module docstring for the rules)."""
    return _tls(spec)[0]


def tls_posture(spec: SourceSpec) -> str:
    """The transport security of ``spec`` in words, for the report's source block."""
    return _tls(spec)[1]


def is_loopback(host: str) -> bool:
    """``localhost`` or a loopback address (``127.0.0.0/8``, ``::1``)."""
    if host.lower() == "localhost":
        return True
    try:
        return ipaddress.ip_address(host.strip("[]")).is_loopback
    except ValueError:
        return False


def _tls(spec: SourceSpec) -> tuple[dict[str, str], str]:
    mode, root = spec.tls.sslmode, spec.tls.sslrootcert
    given = {key: value for key, value in (("sslmode", mode), ("sslrootcert", root)) if value}
    if spec.host is None or is_loopback(spec.host):
        return given, mode or "loopback default"
    if mode in _WEAK_MODES:
        raise UsageError(
            f"sslmode={mode} does not protect the connection to a remote PostgreSQL host",
            hint="leave sslmode out (verified TLS) or use verify-full, verify-ca or require",
        )
    if mode is None or mode == "verify-full":
        if root is None or root == SYSTEM_ROOTS:
            return {"sslmode": "verify-full", "sslrootcert": SYSTEM_ROOTS}, (
                "verify-full (system roots)"
            )
        return {"sslmode": "verify-full", "sslrootcert": root}, "verify-full (custom CA)"
    return given, mode


def _catalog_rows(rows: list[_Row]) -> list[CatalogRow]:
    return [(str(schema), str(name), int(oid)) for schema, name, oid in rows]


def _column(field: pa.Field, values: list[Any]) -> pa.Array:
    """The Arrow array of one column's values, as the catalog type says.

    A column whose type is not comparable gives nulls (its values are never converted); a
    column read as text (uuid, json, jsonb, inet, money, interval, enums, unbounded numeric)
    has its values turned into text here, so the statement itself stays free of casts.
    """
    if pa.types.is_null(field.type):
        return pa.nulls(len(values))
    mode = typemap.read_as_text(field)
    if mode is not None:
        values = [_text(value, field.type, as_json=mode == "json") for value in values]
    try:
        return pa.array(values, type=field.type)
    except (pa.ArrowException, TypeError, ValueError, OverflowError):
        raise DataLoadError(
            f"cannot read the values of column {field.name!r} as {field.type}"
        ) from None


def _text(value: Any, dtype: pa.DataType, *, as_json: bool) -> Any:
    """``value`` as text: sorted JSON for json and jsonb, else ``str()``; arrays item by item."""
    if value is None:
        return None
    if pa.types.is_list(dtype) and isinstance(value, list):
        return [_text(item, dtype.value_type, as_json=as_json) for item in value]
    if as_json:
        return json.dumps(value, sort_keys=True, ensure_ascii=False)
    return str(value)


def _psycopg() -> Any:
    try:
        import psycopg
    except ImportError:
        raise ExtraNotInstalledError("postgres", "reading a live PostgreSQL table") from None
    return psycopg


def _sql() -> Any:
    from psycopg import sql

    return sql


__all__ = ["PostgresAdapter", "PostgresSource", "is_loopback", "tls_kwargs", "tls_posture"]
