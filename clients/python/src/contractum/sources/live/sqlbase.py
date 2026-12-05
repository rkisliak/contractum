"""The flow every SQL adapter shares: ``SqlSource`` over one ``SqlAdapter``.

An adapter knows one engine: how to connect, which catalog statements answer a name, how to read
the columns of a table and how to stream its first rows as Arrow batches. ``SqlSource`` does the
rest the same way for every engine: it opens the connection on first use, resolves a contract
name (exact spelling first, then one case-insensitive match), caches the schema, bounds the
sample by rows, bytes and wall-clock time (``bounded_read``), runs the staged connection check
(``probe``), and is the one error boundary around driver calls (``_guard``). Before a sample it
shows the adapter's notice, if any, through the ``notice`` callback (one line on stderr by
default): Snowflake names the warehouse the sample may start. A watchdog cancel that failed or
did not return within ``CANCEL_GRACE`` leaves the connection in an unknown state: the source then
drops it and is closed, so it is never reused.

The guard quiets the driver loggers and turns any failure that is not already a
``ContractumError`` into a ``SourceError`` whose message the adapter's ``Redactor`` has cleaned,
raised with no link to the driver exception, so no traceback can print the driver's text.
"""

from __future__ import annotations

import contextlib
import sys
import threading
from collections.abc import Callable, Iterable, Iterator, Sequence
from contextlib import contextmanager
from types import TracebackType
from typing import Any, Literal, Protocol, Self, TypeAlias

import pyarrow as pa
import pyarrow.compute as pc

from contractum.errors import ContractumError, DataLoadError, SourceError, UsageError
from contractum.sources.live import (
    ProbeResult,
    ProbeStage,
    ReadResult,
    SourceDescriptor,
    TableRef,
    typemap,
)
from contractum.sources.live.catalog import DEFAULT_MAX_COLUMNS, CatalogAdapter, CatalogColumn
from contractum.sources.live.limits import MAX_BYTES, Deadline, SampleLimits, checked_limits
from contractum.sources.live.redact import Redactor, quiet_driver_loggers
from contractum.sources.live.spec import split_name

CatalogRow: TypeAlias = tuple[str, str, object]
"""One relation the catalog returned: its schema, its name and the adapter's handle for it."""
Batch: TypeAlias = "pa.Table | pa.RecordBatch"
ConnectFailure: TypeAlias = Literal["connect", "sign-in"]


class SqlAdapter(Protocol):
    """What one SQL engine must provide; every call may raise the driver's own exceptions.

    ``label`` names the engine in messages (``PostgreSQL``), ``user`` is the sign-in name shown
    by a connection check (None for the driver's default), ``default_schema`` the schema whose
    tables a check without a table lists, ``statement_timeout`` the server-side limit in
    seconds that backs up the client deadline, and ``missing_table_hint`` the hint of a name that
    matches no table.
    """

    descriptor: SourceDescriptor
    redactor: Redactor
    label: str
    user: str | None
    default_schema: str
    statement_timeout: int
    missing_table_hint: str

    def connect(self) -> None:
        """Open the connection and sign in."""
        ...

    def notice_before_sample(self) -> str | None:
        """A line to show before a sample read starts, or None for no notice.

        Snowflake names the warehouse the sample runs on (it may start and be billed). Raises
        ``UsageError`` when this source cannot read a sample at all (Snowflake without a
        warehouse).
        """
        ...

    def limit_statements(self, seconds: int) -> None:
        """Bound each following statement to about ``seconds`` on the server.

        Called before a bounded read or structure check. An engine whose ``cancel`` stops any
        running statement may do nothing; one that cannot cancel a statement before its first
        row (SQL Server) sets a server-side timeout here.
        """
        ...

    def classify_connect_error(self, exc: Exception) -> ConnectFailure:
        """``sign-in`` when the server refused the sign-in, ``connect`` otherwise."""
        ...

    def is_cancelled(self, exc: Exception) -> bool:
        """The statement was cancelled (by the client or by the server's statement timeout)."""
        ...

    def sign_in_hint(self) -> str:
        """How to fix a refused sign-in (which variable or keyring entry holds the secret)."""
        ...

    def resolve_rows(self, schema: str | None, table: str) -> list[CatalogRow]:
        """The relations named exactly ``table`` (in ``schema``, or in any user schema)."""
        ...

    def name_rows(self, schema: str | None) -> list[CatalogRow]:
        """Every relation of ``schema`` (or of every user schema), for a case-insensitive match."""
        ...

    def table_rows(self, schema: str) -> list[str]:
        """The relation names of ``schema``, in name order."""
        ...

    def columns(self, ref: TableRef, handle: object) -> pa.Schema:
        """The catalog's columns of ``ref``: names, Arrow types and nullability, in order."""
        ...

    def sample(self, ref: TableRef, fields: Sequence[pa.Field], rows: int) -> Iterator[Batch]:
        """The first ``rows`` rows of ``fields`` of ``ref``, as Arrow batches of those fields."""
        ...

    def cancel(self) -> None:
        """Cancel the running statement; called from the watchdog thread."""
        ...

    def close(self) -> None:
        """Close the connection (nothing to do when it never opened)."""
        ...


class SqlSource:
    """A ``LiveSource`` over one SQL adapter; the connection opens on first use.

    ``notice`` shows the adapter's notice before a sample (default: one line on stderr).
    """

    def __init__(self, adapter: SqlAdapter, notice: Callable[[str], None] | None = None) -> None:
        self._adapter = adapter
        self._notice = notice if notice is not None else stderr_notice
        self._opened = False
        self._closed = False
        self._deadline: Deadline | None = None
        self._handles: dict[tuple[str, ...], object] = {}
        self._schemas: dict[tuple[str, ...], pa.Schema] = {}

    @property
    def descriptor(self) -> SourceDescriptor:
        """The adapter's descriptor; an adapter may complete it while it reads the columns."""
        return self._adapter.descriptor

    @property
    def closed(self) -> bool:
        """The source is closed: by ``close``, by Ctrl-C, or after a cancel that failed or hung."""
        return self._closed

    def __enter__(self) -> Self:
        return self

    def __exit__(
        self,
        exc_type: type[BaseException] | None,
        exc: BaseException | None,
        traceback: TracebackType | None,
    ) -> None:
        self.close()

    def open(self) -> None:
        """Connect and sign in now (every other method does it on first use)."""
        if self._closed:
            raise UsageError(f"this {self._adapter.label} source is closed")
        if self._opened:
            return
        with self._guard("connect"):
            self._adapter.connect()
        self._opened = True

    def close(self) -> None:
        """Close the connection."""
        self._closed = True
        if not self._opened:
            return
        self._opened = False
        with self._guard("close"):
            self._adapter.close()

    def probe(self, table: str | None = None, timeout: int | None = None) -> ProbeResult:
        """Check the connection, the sign-in and the structure read, as separate stages.

        With ``table`` the structure stage resolves it and reads its columns; without one it
        lists the tables of the default schema. No table row is read. A stage that did not run
        (sign-in after a failed connect, structure after a failed sign-in) is left out. The
        structure stage is bounded by ``timeout`` seconds (the default read timeout when None).
        Ctrl-C cancels the running statement, closes the connection and is raised again.
        """
        limits = checked_limits(None, timeout)
        try:
            return self._probe(table, limits.timeout)
        except KeyboardInterrupt:
            self._interrupt()
            raise

    def _probe(self, table: str | None, timeout: int) -> ProbeResult:
        adapter = self._adapter
        place = self.descriptor.host or "active session"
        if self.descriptor.port is not None:
            place = f"{place}:{self.descriptor.port}"
        stages: tuple[ProbeStage, ...]
        try:
            self.open()
        except SourceError as exc:
            if exc.code == "sign-in":
                stages = (
                    ProbeStage("connect", True, place),
                    ProbeStage("sign-in", False, str(exc), exc.hint),
                )
            else:
                stages = (ProbeStage("connect", False, str(exc), exc.hint),)
            return ProbeResult(stages)
        stages = (
            ProbeStage("connect", True, place),
            ProbeStage("sign-in", True, adapter.user or "default user"),
        )
        try:
            with self._catalog(timeout):
                detail, tables = self._structure(table)
        except (SourceError, DataLoadError) as exc:
            return ProbeResult((*stages, ProbeStage("structure", False, str(exc), exc.hint)))
        return ProbeResult((*stages, ProbeStage("structure", True, detail)), tables)

    def resolve(self, candidates: Sequence[str], timeout: int | None = None) -> TableRef:
        """The relation the first candidate that names one names; exact spelling first.

        The catalog statements are bounded by ``timeout`` seconds (the default read timeout when
        None): when the time is up the running statement is cancelled and the lookup fails.
        """
        if not candidates:
            raise UsageError(
                "no table name to look up",
                hint="pass --table NAME or set physicalName on the schema object",
            )
        seconds = checked_limits(None, timeout).timeout
        for candidate in candidates:
            schema, table = self._split(candidate)
            self.open()
            with self._catalog(seconds):
                rows = self._exact(schema, table) or self._folded(schema, table)
            if len(rows) > 1:
                found = ", ".join(sorted(f"{row[0]}.{row[1]}" for row in rows))
                raise SourceError(
                    "ambiguous-name",
                    f"the table name {candidate!r} matches several tables ({found})",
                    hint="pass --table SCHEMA.TABLE",
                )
            if rows:
                found_schema, found_table, handle = rows[0]
                parts = (str(found_schema), str(found_table))
                self._handles[parts] = handle
                return TableRef(parts, ".".join(parts))
        shown = " or ".join(repr(candidate) for candidate in candidates)
        raise SourceError(
            "not-found",
            f"no table or view named {shown} in database {self.descriptor.database!r}",
            hint=self._adapter.missing_table_hint,
        )

    def schema(self, ref: TableRef, timeout: int | None = None) -> pa.Schema:
        """The catalog's columns of ``ref``: names, types and nullability, in column order.

        The catalog statements are bounded by ``timeout`` seconds, as in ``resolve``.
        """
        cached = self._schemas.get(ref.parts)
        if cached is not None:
            return cached
        seconds = checked_limits(None, timeout).timeout
        handle = self._handle(ref)
        self.open()
        with self._catalog(seconds), self._guard("refused-statement"):
            schema = self._adapter.columns(ref, handle)
        self._schemas[ref.parts] = schema
        return schema

    def catalog(
        self,
        schema: str | None,
        timeout: int | None = None,
        max_columns: int = DEFAULT_MAX_COLUMNS,
    ) -> list[CatalogColumn]:
        """The column inventory of ``schema`` (of every user schema when None): no row is read.

        The catalog statements are bounded by ``timeout`` seconds, as in ``resolve``. More than
        ``max_columns`` columns stop the export with a ``truncated-catalog`` error. Ctrl-C
        cancels the running statement, closes the connection and is raised again.
        """
        adapter = self._adapter
        if not isinstance(adapter, CatalogAdapter):
            raise UsageError(f"a {adapter.label} source cannot export its catalog")
        if max_columns < 1:
            raise UsageError("--max-columns must be at least 1")
        seconds = checked_limits(None, timeout).timeout
        self.open()
        try:
            with self._catalog(seconds), self._guard("refused-statement"):
                columns = adapter.catalog_columns(schema)
        except KeyboardInterrupt:
            self._interrupt()
            raise
        if len(columns) > max_columns:
            raise SourceError(
                "truncated-catalog",
                f"the catalog holds more than {max_columns} columns",
                hint="export one schema at a time with --schema, or raise --max-columns",
            )
        return columns

    def read(self, ref: TableRef, columns: Sequence[str], limits: SampleLimits) -> ReadResult:
        """The first ``limits.rows`` rows of ``columns`` (catalog names) of ``ref``.

        One more row than asked is fetched, so a table no larger than the limit is read whole
        and the result says it is not partial. A column whose type is not comparable is never
        read: it comes back as an all-null column that keeps its catalog metadata. With no
        readable column asked for, the window is read through one catalog column only (the first
        readable one, never every column) and the result holds the rows but not that column.
        Unbounded decimals, read as text, are settled into exact decimals. Ctrl-C cancels the
        statement, closes the connection and is raised again. The adapter's notice, if any, is
        shown once before the sample statement.
        """
        schema = self.schema(ref)
        fields = [schema.field(name) for name in columns]
        selected = [field for field in fields if typemap.readable(field)] or _counter(schema)
        if not selected:
            # A table with no column at all: no statement can count its rows, so the read is
            # partial (its size is unknown) and no whole-table check can pass.
            return ReadResult(pa.table({}), 0, True, None)
        adapter = self._adapter
        notice = adapter.notice_before_sample()
        self.open()
        adapter.limit_statements(limits.timeout)
        if notice is not None:
            self._notice(notice)
        deadline = Deadline(limits.timeout)
        try:
            with self._guard("refused-statement"):
                result = bounded_read(
                    lambda: adapter.sample(ref, selected, limits.rows + 1),
                    pa.schema(selected),
                    limits,
                    self._cancel,
                    label=adapter.label,
                    deadline=deadline,
                )
        except KeyboardInterrupt:
            self._interrupt()
            raise
        finally:
            self._drop_if_unsafe(deadline)
        table = _wanted(typemap.settle_decimals(result.table), fields)
        return ReadResult(table, result.rows_read, result.partial, result.stop_reason)

    def _structure(self, table: str | None) -> tuple[str, tuple[str, ...]]:
        if table is not None:
            ref = self.resolve([table])
            count = len(self.schema(ref))
            return f"table {ref.display}, {count} columns", ()
        schema = self._adapter.default_schema
        with self._guard("refused-statement"):
            names = tuple(self._adapter.table_rows(schema))
        return f"{len(names)} tables or views in schema {schema}", names

    def _interrupt(self) -> None:
        """Stop the running statement and drop the connection after Ctrl-C.

        Errors here are not raised: the interrupt is what the caller must see.
        """
        self._closed = True
        self._opened = False
        with quiet_driver_loggers(self._adapter.redactor):
            with contextlib.suppress(Exception):
                self._adapter.cancel()
            with contextlib.suppress(Exception):
                self._adapter.close()

    def _cancel(self) -> None:
        """The adapter's cancel, with the driver loggers quiet (it may outlive the read)."""
        with quiet_driver_loggers(self._adapter.redactor):
            self._adapter.cancel()

    def _drop_if_unsafe(self, deadline: Deadline) -> None:
        """Drop the connection after a watchdog cancel that failed or did not return.

        The driver's state is then unknown, so the source is closed and never reused. A failed
        cancel is closed now; a hung one is closed by a background thread once the cancel
        returns, so the reader never waits for it. Close errors are not raised: the timeout is
        what the caller must see.
        """
        if not (deadline.cancel_failed or deadline.cancel_stalled) or not self._opened:
            return
        self._closed = True
        self._opened = False
        if deadline.cancel_stalled:
            threading.Thread(
                target=_close_after_cancel,
                args=(self._adapter, deadline),
                name="contractum-close-after-cancel",
                daemon=True,
            ).start()
        else:
            _close_quietly(self._adapter)

    def _split(self, candidate: str) -> tuple[str | None, str]:
        parts = split_name(candidate)
        if len(parts) == 3:
            if parts[0] != self.descriptor.database:
                raise UsageError(
                    f"the table name {candidate!r} names another database than --source"
                )
            parts = parts[1:]
        return (parts[0], parts[1]) if len(parts) == 2 else (None, parts[0])

    @contextmanager
    def _catalog(self, seconds: int) -> Iterator[None]:
        """Bound the catalog statements of the block by a client deadline of ``seconds``.

        The watchdog cancels the running statement when the time is up, and the block fails with
        a timeout, whether the statement then raised or still returned its answer. Inside the
        probe's structure stage, whose own deadline already runs, nothing more is started.
        """
        if self._deadline is not None:
            yield
            return
        adapter = self._adapter
        adapter.limit_statements(seconds)
        deadline = Deadline(seconds)
        self._deadline = deadline
        try:
            with deadline.watchdog(self._cancel):
                yield
        finally:
            self._deadline = None
            self._drop_if_unsafe(deadline)
        if deadline.fired:
            # The statement ended normally after the cancel (a Spark catalog call cannot be
            # interrupted, or the answer raced the cancel): the lookup still took too long.
            raise self._timeout(deadline)

    def _exact(self, schema: str | None, table: str) -> list[CatalogRow]:
        with self._guard("refused-statement"):
            return self._adapter.resolve_rows(schema, table)

    def _folded(self, schema: str | None, table: str) -> list[CatalogRow]:
        with self._guard("refused-statement"):
            rows = self._adapter.name_rows(schema)
        wanted = table.casefold()
        return [row for row in rows if str(row[1]).casefold() == wanted]

    def _handle(self, ref: TableRef) -> object:
        if ref.parts not in self._handles:
            raise UsageError(f"the table {ref.display} was not resolved by this source")
        return self._handles[ref.parts]

    @contextmanager
    def _guard(self, stage: str) -> Iterator[None]:
        """The one error boundary around driver calls: quiet driver loggers, and any failure
        that is not already a ``ContractumError`` becomes a redacted ``SourceError``.

        The ``SourceError`` keeps no link to the driver exception (no cause, no context), so no
        traceback can print the driver's text.
        """
        try:
            with quiet_driver_loggers(self._adapter.redactor):
                yield
        except ContractumError:
            raise
        except Exception as exc:
            failure = self._failure(stage, exc)
            try:
                raise failure from None
            finally:
                failure.__context__ = None

    def _failure(self, stage: str, exc: Exception) -> SourceError:
        adapter = self._adapter
        label = adapter.label
        reason = adapter.redactor.clean_exception(exc)
        if stage == "close":
            return SourceError("connect", f"cannot close the {label} connection: {reason}")
        if stage == "connect":
            if adapter.classify_connect_error(exc) == "sign-in":
                return SourceError(
                    "sign-in", f"cannot sign in to {label}: {reason}", hint=adapter.sign_in_hint()
                )
            return SourceError(
                "connect",
                f"cannot connect to {label}: {reason}",
                hint="check the host, port, database and TLS settings of --source",
            )
        if adapter.is_cancelled(exc):
            deadline = self._deadline
            if deadline is not None and deadline.fired:
                return self._timeout(deadline)
            return SourceError(
                "timeout",
                f"{label} stopped a statement after {adapter.statement_timeout} seconds: {reason}",
            )
        return SourceError(stage, f"{label} refused a catalog or sample read: {reason}")

    def _timeout(self, deadline: Deadline) -> SourceError:
        return SourceError(
            "timeout",
            f"{self._adapter.label} did not answer within {deadline.seconds:g} seconds",
            hint="raise --timeout",
        )


def _close_quietly(adapter: SqlAdapter) -> None:
    with quiet_driver_loggers(adapter.redactor), contextlib.suppress(Exception):
        adapter.close()


def _close_after_cancel(adapter: SqlAdapter, deadline: Deadline) -> None:
    """Close the connection of a hung cancel once that cancel returns (a background thread)."""
    deadline.wait_for_cancel()
    _close_quietly(adapter)


def stderr_notice(text: str) -> None:
    """Write ``text`` as one line to stderr (the default notice of a ``SqlSource``)."""
    print(" ".join(text.split()), file=sys.stderr, flush=True)


def cast_to_schema(batch: pa.RecordBatch | pa.Table, schema: pa.Schema) -> pa.Table:
    """``batch`` as exactly ``schema``: each column cast to its catalog type.

    A driver's own Arrow types differ in detail (``large_string``, nanosecond times, a ``+00:00``
    time zone, ``decimal128(p, 0)`` for an integer); casting here makes a sample and a
    schema-only run judge the same types. Sub-microsecond digits are dropped, not refused. A
    column whose type is not comparable (read only to count the rows) gives nulls. A value that
    does not fit its catalog type is a ``DataLoadError`` naming the column.
    """
    if batch.num_columns != len(schema):
        raise DataLoadError("the source sent rows that do not match the catalog columns")
    arrays = [_cast(batch.column(index), field) for index, field in enumerate(schema)]
    return pa.Table.from_arrays(arrays, schema=schema)


def _cast(array: Any, field: pa.Field) -> Any:
    target = field.type
    if pa.types.is_null(target):
        return pa.nulls(len(array))
    if array.type == target:
        return array
    try:
        if pa.types.is_timestamp(target) or pa.types.is_time(target):
            options = pc.CastOptions(target_type=target, allow_time_truncate=True)
            return pc.cast(array, options=options)
        return pc.cast(array, target)
    except (pa.ArrowException, TypeError, ValueError, OverflowError):
        raise DataLoadError(
            f"cannot read the values of column {field.name!r} as {target}"
        ) from None


def _counter(schema: pa.Schema) -> list[pa.Field]:
    """The one column that counts the rows when no readable column is asked for."""
    readable = [field for field in schema if typemap.readable(field)]
    return (readable or list(schema))[:1]


def _wanted(table: pa.Table, fields: Sequence[pa.Field]) -> pa.Table:
    """``table`` as exactly ``fields``, in order: an unread field is an all-null column.

    A column that was read only to count the rows is dropped (the row count stays).
    """
    for field in fields:
        if field.name not in table.column_names:
            table = table.append_column(field, pa.nulls(table.num_rows))
    wanted = {field.name for field in fields}
    table = table.drop_columns([name for name in table.column_names if name not in wanted])
    return table.select([field.name for field in fields]) if fields else table


def _collect(
    batches: Iterator[Batch],
    chunks: list[pa.Table],
    max_rows: int,
    max_bytes: int,
    deadline: Deadline,
) -> str | None:
    """Append batches to ``chunks`` up to a limit and return why the read stopped, None at the
    end. ``chunks`` keeps what was read when a batch raises."""
    rows = 0
    size = 0
    for batch in batches:
        piece, stop = _fit(_as_table(batch), max_rows - rows, max_bytes - size, rows)
        if piece.num_rows:
            chunks.append(piece)
            rows += piece.num_rows
            size += piece.nbytes
        if stop is None and deadline.expired:
            stop = "timeout"
        if stop is not None:
            return stop
    return None


def bounded_read(
    batches: Callable[[], Iterable[Batch]],
    schema: pa.Schema,
    limits: SampleLimits,
    cancel: Callable[[], None],
    *,
    max_bytes: int = MAX_BYTES,
    label: str = "the source",
    deadline: Deadline | None = None,
) -> ReadResult:
    """Read batches until ``limits.rows`` rows, ``max_bytes`` of Arrow data or the deadline.

    ``batches`` starts the statement (inside the watchdog, so a slow start is bounded too) and
    should yield at most one row more than ``limits.rows``: a read that gets that extra row is
    partial with stop reason ``rows``. A batch that crosses the byte cap is cut to the rows that
    fit (at least one row, so a first batch larger than the cap still gives a window) and the
    read stops with ``bytes``. When the deadline passes, the watchdog calls ``cancel``; the rows
    read so far are the result with stop reason ``timeout``, and a deadline before the first row
    is a ``SourceError`` with code ``timeout``. A read that ends before any limit is complete.
    ``deadline`` is the read's deadline (a new one of ``limits.timeout`` when None); the caller
    passes its own to see afterwards whether the cancel failed or hung.
    """
    if deadline is None:
        deadline = Deadline(limits.timeout)
    chunks: list[pa.Table] = []
    stop: str | None = None
    iterator: Iterator[Batch] | None = None
    with deadline.watchdog(cancel):
        try:
            iterator = iter(batches())
            stop = _collect(iterator, chunks, limits.rows, max_bytes, deadline)
        except Exception:
            if not deadline.fired:
                _discard(iterator)
                raise
            stop = "timeout"
        except BaseException:
            _discard(iterator)
            raise
    if stop == "timeout" or deadline.fired:
        _discard(iterator)
    else:
        _finish(iterator)
    rows = sum(piece.num_rows for piece in chunks)
    if stop == "timeout" and rows == 0:
        raise SourceError(
            "timeout",
            f"{label} sent no row within {limits.timeout} seconds",
            hint="raise --timeout",
        )
    table = pa.Table.from_batches([], schema=schema) if not chunks else _concat(chunks, schema)
    return ReadResult(table, rows, stop is not None, stop)


def _as_table(batch: Batch) -> pa.Table:
    return pa.Table.from_batches([batch]) if isinstance(batch, pa.RecordBatch) else batch


def _fit(
    batch: pa.Table, rows_left: int, bytes_left: int, rows_so_far: int
) -> tuple[pa.Table, str | None]:
    """The part of ``batch`` that fits the row and byte budgets, and the stop reason if any."""
    stop: str | None = None
    take = batch.num_rows
    if take > rows_left:
        take, stop = rows_left, "rows"
    piece = batch.slice(0, take)
    if take and piece.nbytes > bytes_left:
        # bytes_left is never negative, so per_row is above zero here.
        per_row = piece.nbytes / take
        take = max(min(int(bytes_left // per_row), take), 1 if rows_so_far == 0 else 0)
        piece, stop = batch.slice(0, take), "bytes"
    return piece, stop


def _concat(chunks: list[pa.Table], schema: pa.Schema) -> pa.Table:
    """The chunks as one table; an adapter yields batches of exactly ``schema``."""
    if any(chunk.schema != schema for chunk in chunks):
        raise DataLoadError("the source sent rows that do not match the catalog columns")
    return pa.concat_tables(chunks)


def _finish(iterator: Iterator[Batch] | None) -> None:
    """Close a batch generator that ended normally; its own errors are raised."""
    close = getattr(iterator, "close", None)
    if close is not None:
        close()


def _discard(iterator: Iterator[Batch] | None) -> None:
    """Close a batch generator after an error or a cancel; the first problem is what counts."""
    with contextlib.suppress(Exception):
        _finish(iterator)


__all__ = [
    "Batch",
    "CatalogRow",
    "SqlAdapter",
    "SqlSource",
    "bounded_read",
    "cast_to_schema",
    "stderr_notice",
]
