"""A live SQL Server, Azure SQL or Fabric table (the optional ``sqlserver`` extra, mssql-python).

``SqlServerSource`` is a ``SqlSource`` over ``SqlServerAdapter``; the shared flow (name
resolution, row, byte and time bounds, the staged probe and the error boundary) is in ``sqlbase``.
mssql-python bundles the Microsoft ODBC driver, so no system ODBC setup is needed; on Linux the
driver still needs a few system libraries, and a connect that fails because they are missing
stops with ``PREFLIGHT_HINT``.

Sign-in (``auth`` in the URL or profile):

- ``sql`` (the default): a SQL login. The user name comes from the URL or profile, the password
  from ``credentials.resolve_secrets``; both go into the ODBC connection string only as braced
  values (``odbc_escape``), so a password holding ``;``, ``{``, ``}``, ``=`` or spaces stays one
  value and can never add or change a connection keyword.
- ``entra-sp``: a Microsoft Entra service principal. An ``azure.identity.ClientSecretCredential``
  built from ``tenant_id``, ``client_id`` and the client secret is the driver's
  ``token_provider``; the secret never enters the connection string.
- ``entra-default``: ``azure.identity.DefaultAzureCredential`` as the ``token_provider`` (Azure
  CLI sign-in, managed identity or the ``AZURE_*`` variables).

Transport security: ``Encrypt=yes`` and ``TrustServerCertificate=no`` always, so the server
certificate is verified; ``trust_server_certificate=true`` turns the verification off as an
explicit opt-in that the report's source block shows. ``ApplicationIntent=ReadOnly`` routes to a
readable secondary where there is one; it does not make the session read-only (SQL Server has no
read-only session), so a read-only login is the real control. The client never commits: each
statement runs in a transaction that is rolled back.

A contract's table name never enters SQL text: it is looked up in ``sys.objects`` as a bound
parameter, and only the names the catalog returns are quoted (with sqlglot, as T-SQL bracket
identifiers) into ``SELECT TOP (n) ...``. Every statement goes through ``gate.execute_readonly``.
Column types come from ``INFORMATION_SCHEMA.COLUMNS`` (``typemap.mapping("tsql", ...)``); the
driver's Arrow batches are cast to those types before they are handed on.

Time bounds: connecting is bounded by the login timeout. mssql-python has no way to cancel a
statement that has not sent a row yet, and closing the connection from another thread waits for
the statement, so each statement also gets a server-side query timeout (``Connection.timeout``,
taken by every cursor opened after it is set): the ``--timeout`` of the read or catalog lookup
plus a short grace, and the largest ``--timeout`` until the first of them sets it. The client
deadline cancels a read that is fetching rows by closing its Arrow reader (an ODBC ``SQLCancel``).
"""

from __future__ import annotations

import contextlib
import threading
from collections.abc import Callable, Iterator, Sequence
from typing import Any

import pyarrow as pa

from contractum.errors import ExtraNotInstalledError, SourceError, UsageError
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

DIALECT = "tsql"
# The query timeout of a new connection, until a read or catalog lookup sets its own.
STATEMENT_TIMEOUT = MAX_TIMEOUT
# A bounded statement's server-side timeout runs this many seconds past the client deadline, so
# the deadline (which keeps the rows read so far) normally ends a read first.
TIMEOUT_GRACE = 2
# Rows per Arrow batch: small, so a slow table delivers rows before the deadline (1,000,000 rows
# read as fast in batches of 1,024 as of 8,192).
FETCH_BATCH = 1024

PREFLIGHT_HINT = (
    "install the system libraries the SQL Server driver needs: "
    "apt-get install libltdl7 libkrb5-3 libgssapi-krb5-2 (Debian, Ubuntu), "
    "dnf install libtool-ltdl krb5-libs (Fedora, RHEL), "
    "apk add libtool krb5-libs (Alpine). "
    "The driver needs macOS 15 or newer and OpenSSL 3: brew install openssl@3, and if it still "
    'cannot load OpenSSL, set DYLD_LIBRARY_PATH="$(brew --prefix openssl@3)/lib"'
)
"""How to install what mssql-python needs from the system (the docs repeat these commands)."""

TLS_VERIFIED = "encrypted, server certificate verified"
TLS_NOT_VERIFIED = "encrypted, server certificate not verified (opt-in)"

# Words of a driver message that mean the driver could not load its own libraries.
_LIBRARY_WORDS = ("failed to load the driver", "openssl library could not be loaded")
# Words of a driver or azure-identity message that mean the sign-in was refused.
_SIGN_IN_WORDS = ("login failed", "authentication failed", "aadsts", "token")
_SIGN_IN_TYPES = ("ClientAuthenticationError", "CredentialUnavailableError")
_CANCEL_WORDS = ("timeout expired", "operation canceled")

_RESOLVE_IN_SCHEMA = (
    "SELECT s.name, o.name, o.object_id FROM sys.objects AS o "
    "JOIN sys.schemas AS s ON s.schema_id = o.schema_id "
    "WHERE o.name = ? AND s.name = ? AND o.type IN ('U', 'V')"
)
_RESOLVE_ANY_SCHEMA = (
    "SELECT s.name, o.name, o.object_id FROM sys.objects AS o "
    "JOIN sys.schemas AS s ON s.schema_id = o.schema_id "
    "WHERE o.name = ? AND o.type IN ('U', 'V')"
)
_NAMES_IN_SCHEMA = (
    "SELECT s.name, o.name, o.object_id FROM sys.objects AS o "
    "JOIN sys.schemas AS s ON s.schema_id = o.schema_id "
    "WHERE s.name = ? AND o.type IN ('U', 'V')"
)
_NAMES_ANY_SCHEMA = (
    "SELECT s.name, o.name, o.object_id FROM sys.objects AS o "
    "JOIN sys.schemas AS s ON s.schema_id = o.schema_id "
    "WHERE o.type IN ('U', 'V')"
)
_TABLES = (
    "SELECT o.name FROM sys.objects AS o "
    "JOIN sys.schemas AS s ON s.schema_id = o.schema_id "
    "WHERE s.name = ? AND o.type IN ('U', 'V') "
    "ORDER BY o.name"
)
_COLUMNS = (
    "SELECT COLUMN_NAME, DATA_TYPE, CHARACTER_MAXIMUM_LENGTH, NUMERIC_PRECISION, NUMERIC_SCALE, "
    "DATETIME_PRECISION, IS_NULLABLE FROM INFORMATION_SCHEMA.COLUMNS "
    "WHERE TABLE_SCHEMA = ? AND TABLE_NAME = ? "
    "ORDER BY ORDINAL_POSITION"
)

# The columns of every table and view for a catalog export. sys.columns gives the length in
# bytes (halved for nchar and nvarchar by the client); the MS_Description extended property is a
# sql_variant, cast to text because the driver cannot read that type.
_CATALOG_SELECT = (
    "SELECT s.name, o.name, c.name, t.name, c.max_length, c.precision, c.scale, c.is_nullable, "
    "CAST(ep.value AS NVARCHAR(4000)) "
    "FROM sys.columns AS c "
    "JOIN sys.objects AS o ON o.object_id = c.object_id "
    "JOIN sys.schemas AS s ON s.schema_id = o.schema_id "
    "JOIN sys.types AS t ON t.user_type_id = c.user_type_id "
    "LEFT JOIN sys.extended_properties AS ep ON ep.major_id = c.object_id "
    "AND ep.minor_id = c.column_id AND ep.class = 1 AND ep.name = 'MS_Description' "
    "WHERE o.type IN ('U', 'V') AND o.is_ms_shipped = 0 "
)
_CATALOG_ORDER = "ORDER BY s.name, o.name, c.column_id"
_CATALOG_IN_SCHEMA = _CATALOG_SELECT + "AND s.name = ? " + _CATALOG_ORDER
_CATALOG_ANY_SCHEMA = _CATALOG_SELECT + _CATALOG_ORDER
_WIDE_TYPES = frozenset({"nchar", "nvarchar"})

# Catalog DATA_TYPE words whose type text carries a length, a precision and scale, or a
# fractional-seconds precision. Every other word is used as it is (int, money, xml, ...).
_LENGTH_TYPES = frozenset({"char", "varchar", "nchar", "nvarchar", "binary", "varbinary"})
_DECIMAL_TYPES = frozenset({"decimal", "numeric"})
_FRACTION_TYPES = frozenset({"datetime2", "datetimeoffset", "time"})

_Row = tuple[Any, ...]


class _Cancelled(Exception):
    """The client deadline closed the running read."""


class SqlServerAdapter(SqlAdapter):
    """The SQL Server side of a ``SqlSource``: connection, catalog statements and the sample."""

    label = "SQL Server"
    default_schema = "dbo"
    missing_table_hint = (
        "pass --table SCHEMA.TABLE; SQL Server lists only the tables this login may read, so "
        "grant it SELECT on the table (for example through db_datareader)"
    )

    def __init__(self, spec: SourceSpec, *, connect: Callable[..., Any] | None = None) -> None:
        """Check ``spec`` and load its secrets; the connection opens in ``connect()``.

        ``connect`` replaces ``mssql_python.connect`` (tests pass a recording connection); it
        gets the connection string and the same keyword arguments.
        """
        if spec.host is None or spec.database is None:
            raise UsageError("a SQL Server source needs a host and a database")
        auth = spec.auth or "sql"
        _check_auth(spec, auth)
        driver = _mssql()
        self.redactor = Redactor()
        self._secrets = resolve_secrets(spec, self.redactor)
        if self._secrets.password is not None:
            # The connection string holds the password with each } doubled (odbc_escape), so a
            # driver message that repeats it is masked in that form too.
            self.redactor.register(odbc_escape(self._secrets.password)[1:-1])
        if auth == "entra-sp" and self._secrets.client_secret is None:
            raise UsageError(
                "auth=entra-sp needs the client secret of the service principal",
                hint=missing_secret_hint(spec),
            )
        self._spec = spec
        self._auth = auth
        self.user = {"sql": spec.username, "entra-sp": spec.client_id}.get(auth)
        self.statement_timeout = STATEMENT_TIMEOUT
        self.descriptor = SourceDescriptor(
            kind="sqlserver",
            host=spec.host,
            port=spec.port,
            database=spec.database,
            schema=None,
            auth="password" if auth == "sql" else auth,
            tls=tls_posture(spec),
        )
        self._opener = connect if connect is not None else driver.connect
        self._conn: Any = None
        self._credential: Any = None
        self._lock = threading.Lock()
        self._reader: Any = None
        self._cancelled = False

    def __repr__(self) -> str:
        return f"SqlServerAdapter({self.descriptor.host!r}, {self.descriptor.database!r})"

    def connect(self) -> None:
        self._credential = token_provider(self._spec, self._secrets)
        kwargs: dict[str, Any] = {"timeout": CONNECT_TIMEOUT}
        if self._credential is not None:
            kwargs["token_provider"] = self._credential
        failure: SourceError | None = None
        try:
            conn = self._opener(connection_string(self._spec, self._secrets), **kwargs)
        except Exception as exc:
            if not _libraries_missing(exc):
                raise
            failure = SourceError(
                "driver-libraries",
                "the SQL Server driver cannot load its system libraries",
                hint=PREFLIGHT_HINT,
            )
        if failure is not None:
            try:
                raise failure from None
            finally:
                failure.__context__ = None
        conn.timeout = self.statement_timeout
        self._conn = conn

    def notice_before_sample(self) -> str | None:
        return None

    def limit_statements(self, seconds: int) -> None:
        self.statement_timeout = seconds + TIMEOUT_GRACE
        if self._conn is not None:
            self._conn.timeout = self.statement_timeout

    def classify_connect_error(self, exc: Exception) -> ConnectFailure:
        text = str(exc).lower()
        if type(exc).__name__ in _SIGN_IN_TYPES or any(word in text for word in _SIGN_IN_WORDS):
            return "sign-in"
        return "connect"

    def is_cancelled(self, exc: Exception) -> bool:
        if isinstance(exc, _Cancelled):
            return True
        text = str(exc).lower()
        return any(word in text for word in _CANCEL_WORDS)

    def sign_in_hint(self) -> str:
        if self._auth == "entra-default":
            return (
                "sign in with the Azure CLI (az login), or set the variables of the default "
                "Azure credential, such as AZURE_TENANT_ID, AZURE_CLIENT_ID and "
                "AZURE_CLIENT_SECRET"
            )
        if self._auth == "entra-sp":
            return f"check tenant_id and client_id; {missing_secret_hint(self._spec)}"
        return f"check the user name; {missing_secret_hint(self._spec)}"

    def resolve_rows(self, schema: str | None, table: str) -> list[CatalogRow]:
        if schema is None:
            return _catalog_rows(self._query("mssql.resolve", _RESOLVE_ANY_SCHEMA, (table,)))
        return _catalog_rows(self._query("mssql.resolve", _RESOLVE_IN_SCHEMA, (table, schema)))

    def name_rows(self, schema: str | None) -> list[CatalogRow]:
        if schema is None:
            return _catalog_rows(self._query("mssql.names", _NAMES_ANY_SCHEMA, ()))
        return _catalog_rows(self._query("mssql.names", _NAMES_IN_SCHEMA, (schema,)))

    def table_rows(self, schema: str) -> list[str]:
        return [str(row[0]) for row in self._query("mssql.tables", _TABLES, (schema,))]

    def columns(self, ref: TableRef, handle: object) -> pa.Schema:
        rows = self._query("mssql.columns", _COLUMNS, ref.parts)
        if not rows:
            raise SourceError(
                "read-access",
                f"the login cannot read the columns of {ref.display}",
                hint="grant the login SELECT on the table (for example through db_datareader)",
            )
        return pa.schema(
            [
                typemap.mapping(
                    DIALECT, type_text(data_type, length, precision, scale, fraction)
                ).field(str(name), str(nullable).upper() == "YES", DIALECT)
                for name, data_type, length, precision, scale, fraction, nullable in rows
            ]
        )

    def catalog_columns(self, schema: str | None) -> list[CatalogColumn]:
        """The columns of every table and view of ``schema`` (or of every schema), no row read."""
        if schema is None:
            rows = self._query("mssql.catalog", _CATALOG_ANY_SCHEMA, ())
        else:
            rows = self._query("mssql.catalog", _CATALOG_IN_SCHEMA, (schema,))
        return [
            CatalogColumn(
                str(schema_name),
                str(table),
                str(name),
                type_text(data_type, _chars(data_type, length), precision, scale, scale),
                bool(nullable),
                None if comment is None else str(comment),
            )
            for (
                schema_name,
                table,
                name,
                data_type,
                length,
                precision,
                scale,
                nullable,
                comment,
            ) in rows
        ]

    def sample(self, ref: TableRef, fields: Sequence[pa.Field], rows: int) -> Iterator[pa.Table]:
        """The first ``rows`` rows of ``fields``, as Arrow batches cast to the catalog types."""
        conn = self._connection()
        statement = gate.Statement("mssql.sample", DIALECT, sample_text(ref, fields, rows), ())
        schema = pa.schema(fields)
        with self._lock:
            self._cancelled = False
        cursor = conn.cursor()
        try:
            gate.execute_readonly(cursor, statement)
            reader = cursor.arrow_reader(batch_size=FETCH_BATCH)
            self._track(reader)
            for batch in reader:
                yield cast_to_schema(batch, schema)
            if self._cancelled:
                # Closing the reader ends the batches as if the result were complete.
                raise _Cancelled("the read was cancelled")
        except GeneratorExit:
            self._end_sample(cursor)
            raise
        except BaseException:
            self._drop_sample(cursor)
            raise
        self._end_sample(cursor)

    def cancel(self) -> None:
        """Stop a read that is fetching rows; called from the watchdog thread.

        A statement that has not sent a row yet cannot be cancelled: its query timeout ends it.
        """
        with self._lock:
            self._cancelled = True
            reader = self._reader
        if reader is not None:
            reader.close()

    def close(self) -> None:
        conn, self._conn = self._conn, None
        credential, self._credential = self._credential, None
        try:
            if conn is not None:
                conn.close()
        finally:
            close = getattr(credential, "close", None)
            if close is not None:
                close()

    def _track(self, reader: Any) -> None:
        with self._lock:
            self._reader = reader
            cancelled = self._cancelled
        if cancelled:
            raise _Cancelled("the read was cancelled before its first row")

    def _untrack(self) -> Any:
        with self._lock:
            reader, self._reader = self._reader, None
        return reader

    def _end_sample(self, cursor: Any) -> None:
        """Close the reader and cursor of the sample and roll its transaction back."""
        reader = self._untrack()
        if reader is not None:
            reader.close()
        cursor.close()
        self._connection().rollback()

    def _drop_sample(self, cursor: Any) -> None:
        """Clean up after an error; a failing cleanup must not hide the error."""
        reader = self._untrack()
        conn = self._conn
        for step in (getattr(reader, "close", None), cursor.close, getattr(conn, "rollback", None)):
            if step is not None:
                with contextlib.suppress(Exception):
                    step()

    def _connection(self) -> Any:
        if self._conn is None:
            raise UsageError("the SQL Server connection is not open")
        return self._conn

    def _query(self, template_id: str, text: str, params: tuple[object, ...]) -> list[_Row]:
        # A fresh cursor per statement: it takes the connection's current query timeout.
        conn = self._connection()
        cursor = conn.cursor()
        try:
            gate.execute_readonly(cursor, gate.Statement(template_id, DIALECT, text, params))
            rows = [tuple(row) for row in cursor.fetchall()]
        finally:
            cursor.close()
        conn.rollback()
        return rows


class SqlServerSource(SqlSource):
    """A read-only connection to one SQL Server, Azure SQL or Fabric database."""

    def __init__(self, spec: SourceSpec, *, connect: Callable[..., Any] | None = None) -> None:
        super().__init__(SqlServerAdapter(spec, connect=connect))


def odbc_escape(value: str) -> str:
    """``value`` as one braced ODBC connection-string value: ``{...}`` with each ``}`` doubled.

    Inside braces ``;``, ``=``, ``{`` and spaces are plain characters, so the value cannot end
    early or add a keyword. A NUL character is refused (the driver would cut the string there).
    """
    if "\x00" in value:
        raise UsageError("a SQL Server connection value contains a NUL character")
    return "{" + value.replace("}", "}}") + "}"


def connection_string(spec: SourceSpec, secrets: SecretValues) -> str:
    """The ODBC connection string of ``spec``; for a SQL login it holds the password.

    Every value from the URL, profile or environment is braced with ``odbc_escape``. An Entra
    sign-in puts no user name, password or ``Authentication`` keyword in it.
    """
    host = f"[{spec.host}]" if spec.host is not None and ":" in spec.host else spec.host
    trust = "yes" if spec.tls.trust_server_certificate else "no"
    parts = [
        f"Server={odbc_escape(f'tcp:{host},{spec.port}')}",
        f"Database={odbc_escape(spec.database or '')}",
        "Encrypt=yes",
        f"TrustServerCertificate={trust}",
        "ApplicationIntent=ReadOnly",
    ]
    if (spec.auth or "sql") == "sql":
        parts.append(f"UID={odbc_escape(spec.username or '')}")
        parts.append(f"PWD={odbc_escape(secrets.password or '')}")
    return ";".join(parts)


def token_provider(spec: SourceSpec, secrets: SecretValues) -> Any:
    """The azure-identity credential of an Entra sign-in, or None for a SQL login.

    The driver calls its ``get_token`` for the Azure SQL scope; the client secret stays in the
    credential object and never enters the connection string.
    """
    auth = spec.auth or "sql"
    if auth == "sql":
        return None
    identity = _azure_identity()
    if auth == "entra-sp":
        return identity.ClientSecretCredential(
            spec.tenant_id, spec.client_id, secrets.client_secret
        )
    return identity.DefaultAzureCredential()


def tls_posture(spec: SourceSpec) -> str:
    """The transport security of ``spec`` in words, for the report's source block."""
    return TLS_NOT_VERIFIED if spec.tls.trust_server_certificate else TLS_VERIFIED


def type_text(
    data_type: object, length: object, precision: object, scale: object, fraction: object
) -> str:
    """The type text the T-SQL type map reads, from one ``INFORMATION_SCHEMA.COLUMNS`` row.

    ``nvarchar`` with length -1 is ``nvarchar(max)``, ``decimal`` gets its precision and scale,
    ``float`` its bits, ``datetime2``, ``datetimeoffset`` and ``time`` their fractional digits.
    """
    word = str(data_type).strip().lower()
    if word in _LENGTH_TYPES and isinstance(length, int):
        return f"{word}({'max' if length == -1 else length})"
    if word in _DECIMAL_TYPES and isinstance(precision, int) and isinstance(scale, int):
        return f"{word}({precision},{scale})"
    if word == "float" and isinstance(precision, int):
        return f"float({precision})"
    if word in _FRACTION_TYPES and isinstance(fraction, int):
        return f"{word}({fraction})"
    return word


def _chars(data_type: object, length: object) -> object:
    """The character length of a ``sys.columns`` byte length (-1 for ``max`` stays -1)."""
    if isinstance(length, int) and length > 0 and str(data_type).strip().lower() in _WIDE_TYPES:
        return length // 2
    return length


def sample_text(ref: TableRef, fields: Sequence[pa.Field], rows: int) -> str:
    """``SELECT TOP (rows) [col], ... FROM [schema].[table]``, quoted by sqlglot for T-SQL."""
    from sqlglot import exp

    columns = [exp.column(exp.to_identifier(field.name, quoted=True)) for field in fields]
    table = exp.Table(
        this=exp.to_identifier(ref.parts[1], quoted=True),
        db=exp.to_identifier(ref.parts[0], quoted=True),
    )
    return str(exp.select(*columns).from_(table).limit(rows).sql(dialect=DIALECT))


def _check_auth(spec: SourceSpec, auth: str) -> None:
    if auth == "sql" and not spec.username:
        raise UsageError(
            "a SQL Server source with a SQL login needs a user name",
            hint="add USER@ to --source or username to the profile, or set auth=entra-sp or "
            "auth=entra-default",
        )
    if auth == "entra-sp" and not (spec.tenant_id and spec.client_id):
        raise UsageError(
            "auth=entra-sp needs tenant_id and client_id",
            hint="add them as query keys of --source or as keys of the profile",
        )
    if auth != "entra-sp" and (spec.tenant_id or spec.client_id):
        raise UsageError(f"auth={auth} takes no tenant_id or client_id (only auth=entra-sp does)")
    if auth != "sql" and spec.username:
        raise UsageError(
            f"auth={auth} takes no user name", hint="remove USER@ from --source or the profile"
        )


def _libraries_missing(exc: Exception) -> bool:
    text = str(exc).lower()
    return any(word in text for word in _LIBRARY_WORDS)


def _catalog_rows(rows: list[_Row]) -> list[CatalogRow]:
    return [(str(schema), str(name), int(object_id)) for schema, name, object_id in rows]


def _mssql() -> Any:
    try:
        import mssql_python
    except ImportError:
        raise ExtraNotInstalledError("sqlserver", "reading a live SQL Server table") from None
    return mssql_python


def _azure_identity() -> Any:
    try:
        from azure import identity
    except ImportError:
        raise ExtraNotInstalledError("sqlserver", "signing in to Azure SQL with Entra") from None
    return identity


__all__ = [
    "PREFLIGHT_HINT",
    "TLS_NOT_VERIFIED",
    "TLS_VERIFIED",
    "SqlServerAdapter",
    "SqlServerSource",
    "connection_string",
    "odbc_escape",
    "sample_text",
    "tls_posture",
    "token_provider",
    "type_text",
]
