"""A live PostgreSQL table (the optional ``postgres`` extra, psycopg 3).

The connection gets every parameter as a keyword argument, never as a connection string: the
password comes from ``credentials.resolve_secrets`` (the environment, then the OS keyring) and is
always passed, empty when there is none, so libpq never falls back to ``PGPASSWORD``;
``sslmode`` and ``sslrootcert`` come from the URL or profile when given; ``passfile`` names a
path that cannot exist, so no ``.pgpass`` is read; and the session is read-only
(``default_transaction_read_only`` plus ``conn.read_only``) with a statement timeout, UTC and a
``pg_catalog`` search path. A set ``PGSERVICE`` is refused, because libpq would read settings
from a service file (libpq reads no service file while no service is named, whatever
``PGSERVICEFILE`` says).

A contract's table name never enters SQL text: it is looked up in ``pg_class`` as a bound
parameter (exact name first, then one case-insensitive match made here), and only the names the
catalog returns are quoted into the sample query with ``sql.Identifier``. Every statement goes
through ``gate.execute_readonly``.

Every driver call runs inside ``_guard``: the driver loggers are quiet, and any failure becomes a
``SourceError`` whose message the connection's ``Redactor`` has cleaned, raised with no link to
the driver exception.
"""

from __future__ import annotations

import os
from collections.abc import Callable, Iterator, Sequence
from contextlib import contextmanager
from types import TracebackType
from typing import TYPE_CHECKING, Any, LiteralString, Self

import pyarrow as pa

from contractum.errors import (
    ConfigError,
    ContractumError,
    DataLoadError,
    ExtraNotInstalledError,
    SourceError,
    UsageError,
)
from contractum.sources.live import (
    DEFAULT_ROWS,
    ProbeResult,
    ProbeStage,
    ReadResult,
    SourceDescriptor,
    TableRef,
    gate,
    typemap,
)
from contractum.sources.live.credentials import missing_secret_hint, resolve_secrets
from contractum.sources.live.redact import Redactor, quiet_driver_loggers
from contractum.sources.live.spec import SourceSpec, split_name

if TYPE_CHECKING:
    import psycopg
    from psycopg import sql

DIALECT = "postgres"
CONNECT_TIMEOUT = 30
STATEMENT_TIMEOUT_MS = 60_000
FETCH_BATCH = 10_000

# libpq reads no password file here: the path cannot exist (the null device is no directory), so
# libpq also prints no "not a plain file" warning.
NO_PASSFILE = os.path.join(os.devnull, "none")
_SERVICE_VARIABLE = "PGSERVICE"
# Words of a libpq message that mean the server refused the sign-in, not the connection.
_SIGN_IN_WORDS = ("password", "authentication", "fe_sendauth", 'role "')
_OPTIONS = (
    f"-c default_transaction_read_only=on -c statement_timeout={STATEMENT_TIMEOUT_MS} "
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

_Row = tuple[Any, ...]


class PostgresSource:
    """A read-only connection to one PostgreSQL database."""

    def __init__(self, spec: SourceSpec, *, connect: Callable[..., Any] | None = None) -> None:
        """Open the connection ``spec`` describes.

        ``connect`` replaces ``psycopg.connect`` (tests pass a recording connection); it gets the
        same keyword arguments.
        """
        if spec.host is None or spec.database is None:
            raise UsageError("a PostgreSQL source needs a host and a database")
        if os.environ.get(_SERVICE_VARIABLE):
            raise ConfigError(
                "PGSERVICE is set, and a live PostgreSQL source never reads a service file",
                hint="unset PGSERVICE for this command; --source holds every connection setting",
            )
        driver = _psycopg()
        self._redactor = Redactor()
        password = resolve_secrets(spec, self._redactor).password
        self._database = spec.database
        self.descriptor = SourceDescriptor(
            kind="postgres",
            host=spec.host,
            port=spec.port,
            database=spec.database,
            schema=None,
            auth="password" if password is not None else "none",
            tls=spec.tls.sslmode or "libpq default",
        )
        self._spec = spec
        self._oids: dict[tuple[str, ...], int] = {}
        self._schemas: dict[tuple[str, ...], pa.Schema] = {}
        with self._guard("connect"):
            opener = connect if connect is not None else driver.connect
            self._conn: psycopg.Connection[_Row] = opener(
                host=spec.host,
                port=spec.port,
                dbname=spec.database,
                user=spec.username,
                password=password or "",
                passfile=NO_PASSFILE,
                connect_timeout=CONNECT_TIMEOUT,
                options=_OPTIONS,
                **_tls_kwargs(spec),
            )
            self._conn.read_only = True

    def __enter__(self) -> Self:
        return self

    def __exit__(
        self,
        exc_type: type[BaseException] | None,
        exc: BaseException | None,
        traceback: TracebackType | None,
    ) -> None:
        self.close()

    def close(self) -> None:
        with self._guard("connect"):
            self._conn.close()

    def probe(self) -> ProbeResult:
        """Connected and signed in (the connection is open); then read the relation list."""
        connected = f"{self._spec.host}:{self._spec.port}"
        stages = [
            ProbeStage("connect", True, connected),
            ProbeStage("sign-in", True, self._spec.username or "default user"),
        ]
        try:
            self._query("pg.names", _NAMES_ANY_SCHEMA, ())
        except SourceError as exc:
            stages.append(ProbeStage("structure", False, str(exc)))
        else:
            stages.append(ProbeStage("structure", True, self._database))
        return ProbeResult(tuple(stages))

    def resolve(self, candidates: Sequence[str]) -> TableRef:
        """The relation the first candidate that names one names; exact spelling first."""
        if not candidates:
            raise UsageError(
                "no table name to look up",
                hint="pass --table NAME or set physicalName on the schema object",
            )
        for candidate in candidates:
            schema, table = self._split(candidate)
            rows = self._exact(schema, table) or self._folded(schema, table)
            if len(rows) > 1:
                found = ", ".join(sorted(f"{row[0]}.{row[1]}" for row in rows))
                raise SourceError(
                    "ambiguous-name",
                    f"the table name {candidate!r} matches several tables ({found})",
                    hint="pass --table SCHEMA.TABLE",
                )
            if rows:
                nspname, relname, oid = rows[0]
                parts = (str(nspname), str(relname))
                self._oids[parts] = int(oid)
                return TableRef(parts, ".".join(parts))
        shown = " or ".join(repr(candidate) for candidate in candidates)
        raise SourceError(
            "not-found",
            f"no table or view named {shown} in database {self._database!r}",
            hint="pass --table SCHEMA.TABLE",
        )

    def schema(self, ref: TableRef) -> pa.Schema:
        """The catalog's columns of ``ref``: names, types and nullability, in column order."""
        cached = self._schemas.get(ref.parts)
        if cached is not None:
            return cached
        rows = self._query("pg.columns", _COLUMNS, (self._oid(ref),))
        fields = [
            typemap.map_type(
                DIALECT,
                typemap.postgres_type_text(
                    str(typname), str(category), str(typtype), int(typmod), element, int(domain)
                ),
                not bool(notnull),
                name=str(name),
            )
            for name, typname, category, typtype, typmod, element, domain, notnull in rows
        ]
        schema = pa.schema(fields)
        self._schemas[ref.parts] = schema
        return schema

    def read(self, ref: TableRef, columns: Sequence[str], limit: int | None) -> ReadResult:
        """The first ``limit`` rows of ``columns`` (catalog names) of ``ref``.

        One more row than asked is fetched, so a table no larger than the limit is read whole
        and the result says it is not partial. With no column asked for, the window is read
        through the first catalog column only (never every column) and the result holds the rows
        but no column.
        """
        wanted = limit if limit is not None else DEFAULT_ROWS
        schema = self.schema(ref)
        fields = [schema.field(name) for name in columns]
        selected = fields or list(schema)[:1]
        if not selected:
            # A table with no column at all: no statement can count its rows, so the read is
            # partial (its size is unknown) and no whole-table check can pass.
            return ReadResult(pa.table({}), 0, True, None)
        psql = _sql()
        query = psql.SQL("SELECT {columns} FROM {schema}.{table} LIMIT {limit}").format(
            columns=psql.SQL(", ").join(psql.Identifier(field.name) for field in selected),
            schema=psql.Identifier(ref.parts[0]),
            table=psql.Identifier(ref.parts[1]),
            limit=psql.Literal(wanted + 1),
        )
        rows = self._fetch("pg.sample", query, (), wanted + 1)
        partial = len(rows) > wanted
        rows = rows[:wanted]
        arrays = [
            _column(field, [row[index] for row in rows]) for index, field in enumerate(selected)
        ]
        table = pa.Table.from_arrays(arrays, schema=pa.schema(selected))
        if not fields:
            table = table.drop_columns(table.column_names)
        return ReadResult(table, table.num_rows, partial, "rows" if partial else None)

    def _split(self, candidate: str) -> tuple[str | None, str]:
        parts = split_name(candidate)
        if len(parts) == 3:
            if parts[0] != self._database:
                raise UsageError(
                    f"the table name {candidate!r} names another database than --source"
                )
            parts = parts[1:]
        return (parts[0], parts[1]) if len(parts) == 2 else (None, parts[0])

    def _exact(self, schema: str | None, table: str) -> list[_Row]:
        if schema is None:
            return self._query("pg.resolve", _RESOLVE_ANY_SCHEMA, (table,))
        return self._query("pg.resolve", _RESOLVE_IN_SCHEMA, (table, schema))

    def _folded(self, schema: str | None, table: str) -> list[_Row]:
        rows = (
            self._query("pg.names", _NAMES_ANY_SCHEMA, ())
            if schema is None
            else self._query("pg.names", _NAMES_IN_SCHEMA, (schema,))
        )
        wanted = table.casefold()
        return [row for row in rows if str(row[1]).casefold() == wanted]

    def _oid(self, ref: TableRef) -> int:
        oid = self._oids.get(ref.parts)
        if oid is None:
            raise UsageError(f"the table {ref.display} was not resolved by this source")
        return oid

    def _query(
        self, template_id: str, text: LiteralString, params: tuple[object, ...]
    ) -> list[_Row]:
        return self._fetch(template_id, _sql().SQL(text), params, None)

    def _fetch(
        self,
        template_id: str,
        query: sql.Composable,
        params: tuple[object, ...],
        most: int | None,
    ) -> list[_Row]:
        rows: list[_Row] = []
        with self._guard("refused-statement"):
            statement = gate.Statement(template_id, DIALECT, query.as_string(self._conn), params)
            with self._conn.cursor() as cursor:
                gate.execute_readonly(cursor, statement, query)
                if most is None:
                    return cursor.fetchall()
                while len(rows) < most:
                    batch = cursor.fetchmany(min(FETCH_BATCH, most - len(rows)))
                    if not batch:
                        break
                    rows.extend(batch)
        return rows

    @contextmanager
    def _guard(self, stage: str) -> Iterator[None]:
        """The one error boundary around driver calls: quiet driver loggers, and any failure
        that is not already a ``ContractumError`` becomes a redacted ``SourceError``.

        The ``SourceError`` keeps no link to the driver exception (no cause, no context), so no
        traceback can print the driver's text.
        """
        failure: SourceError | None = None
        try:
            with quiet_driver_loggers(self._redactor):
                yield
        except ContractumError:
            raise
        except Exception as exc:
            failure = self._failure(stage, exc)
        if failure is not None:
            try:
                raise failure from None
            finally:
                failure.__context__ = None

    def _failure(self, stage: str, exc: Exception) -> SourceError:
        reason = self._redactor.clean_exception(exc)
        if type(exc).__name__ == "QueryCanceled":
            seconds = STATEMENT_TIMEOUT_MS // 1000
            return SourceError(
                "timeout", f"PostgreSQL stopped a statement after {seconds} seconds: {reason}"
            )
        if stage != "connect":
            return SourceError(stage, f"PostgreSQL refused a catalog or sample read: {reason}")
        if any(word in str(exc).lower() for word in _SIGN_IN_WORDS):
            return SourceError(
                "sign-in",
                f"cannot sign in to PostgreSQL: {reason}",
                hint=f"check the user name; {missing_secret_hint(self._spec)}",
            )
        return SourceError(
            "connect",
            f"cannot connect to PostgreSQL: {reason}",
            hint="check the host, port, database and TLS settings of --source",
        )


def _column(field: pa.Field, values: list[Any]) -> pa.Array:
    try:
        return pa.array(values, type=field.type)
    except (pa.ArrowException, TypeError, ValueError, OverflowError):
        raise DataLoadError(
            f"cannot read the values of column {field.name!r} as {field.type}"
        ) from None


def _tls_kwargs(spec: SourceSpec) -> dict[str, str]:
    """The TLS settings given in the URL or profile, as libpq keywords; none means libpq's own."""
    given = {"sslmode": spec.tls.sslmode, "sslrootcert": spec.tls.sslrootcert}
    return {key: value for key, value in given.items() if value is not None}


def _psycopg() -> Any:
    try:
        import psycopg
    except ImportError:
        raise ExtraNotInstalledError("postgres", "reading a live PostgreSQL table") from None
    return psycopg


def _sql() -> Any:
    from psycopg import sql

    return sql


__all__ = ["PostgresSource"]
