"""Load a dataset (an in-memory object, a file or a live table) as an Arrow table for the engine.

``load_dataset`` is the one entry point: it reads a live source (``contractum.sources.live``)
through its catalog, recognises a path (by ``format`` or by suffix, or a directory with a Delta
log) and reads it, otherwise it converts the object. Nothing leaves the caller's process (D-20);
only the columns the checks need are read from Parquet, Delta and live tables.
"""

from __future__ import annotations

import dataclasses
import os
from collections.abc import Iterable, Sequence
from dataclasses import dataclass

import pyarrow as pa

from contractum.engine.backend import ENGINE_METADATA_KEYS
from contractum.errors import UsageError
from contractum.sources.ddl import ddl_to_schema
from contractum.sources.delta import read_delta
from contractum.sources.files import (
    FileRead,
    PathLike,
    read_csv,
    read_json_array,
    read_ndjson,
    read_parquet,
)
from contractum.sources.formats import FILE_FORMATS, format_of
from contractum.sources.frames import frame_kind, frame_to_arrow, type_name
from contractum.sources.live import LiveSource, SourceDescriptor, TableRef, checked_limits
from contractum.sources.schema_only import schema_of

__all__ = ["FILE_FORMATS", "LoadedDataset", "ddl_to_schema", "load_dataset", "schema_of"]


@dataclass(frozen=True)
class LoadedDataset:
    """A dataset ready for the engine.

    ``schema`` is the full source schema (also the columns that were not read), ``kind`` the
    format or object type, ``location`` the path as given or the object's type name,
    ``rows_total`` the source size when known, and ``text_columns`` the columns that hold text
    to be coerced to the contract's types. ``schema_only`` marks a dataset that is only a
    schema: ``table`` is then empty and no data was read.

    A live read also fills ``partial`` (the table may hold more rows than were read),
    ``stop_reason`` (why the read stopped early: ``rows``, ``bytes`` or ``timeout``),
    ``requested_limit`` (the row limit the read used), ``source`` (what a report may say about
    the database) and ``source_object`` (the table the catalog resolved, as the catalog spells it).
    """

    table: pa.Table
    schema: pa.Schema
    kind: str
    location: str | None
    rows_total: int | None
    text_columns: frozenset[str] = frozenset()
    schema_only: bool = False
    partial: bool = False
    stop_reason: str | None = None
    requested_limit: int | None = None
    source: SourceDescriptor | None = None
    source_object: str | None = None


def load_dataset(
    data: object,
    *,
    format: str | None = None,
    columns: Iterable[str] | None = None,
    limit: int | None = None,
    ignore_case: bool = False,
    schema_only: bool = False,
    dialect: str | None = None,
    object_name: str | Sequence[str] | None = None,
    table: str | None = None,
    timeout: int | None = None,
) -> LoadedDataset:
    """Load ``data``: a live source, a path (file or Delta directory) or a pandas, polars or
    Arrow object.

    ``columns`` names the columns to read (Parquet, Delta and live tables read only those);
    ``limit`` stops Parquet, CSV, NDJSON, Delta and live reads after that many rows (a live read
    takes 10,000 rows when None, at most 1,000,000, and stops at 256 MiB of data or after
    ``timeout`` seconds, 60 when None, at most 600; ``timeout`` applies to live sources only and
    bounds each catalog lookup too). With
    ``schema_only`` (always for a SQL DDL file) no row is read: the result carries the schema and
    an empty table. ``dialect`` and ``object_name`` select how a DDL file is parsed and which of
    its tables is taken. For a live source ``table`` names the table; without it the names in
    ``object_name`` are tried in order.
    """
    if isinstance(data, LiveSource):
        if format is not None:
            raise UsageError("--format applies to files, not to a live source")
        if table is not None and not table.strip():
            raise UsageError("--table is empty", hint="pass --table NAME or leave it out")
        candidates = (table,) if table is not None else _names(object_name)
        return _live_dataset(data, candidates, columns, limit, timeout, ignore_case, schema_only)
    if table is not None:
        raise UsageError("--table applies to a live source (--source) only")
    if timeout is not None:
        raise UsageError("--timeout applies to a live source (--source) only")
    return _without_engine_metadata(
        _local_dataset(data, format, columns, limit, ignore_case, schema_only, dialect, object_name)
    )


def _local_dataset(
    data: object,
    format: str | None,
    columns: Iterable[str] | None,
    limit: int | None,
    ignore_case: bool,
    schema_only: bool,
    dialect: str | None,
    object_name: str | Sequence[str] | None,
) -> LoadedDataset:
    """A file or an in-memory object as a dataset (see ``load_dataset``)."""
    if isinstance(data, (str, os.PathLike)):
        kind = format_of(data, format)
        if schema_only or kind == "ddl":
            return _schema_dataset(data, kind, dialect, object_name)
        return _load_path(data, kind, columns, limit, ignore_case)
    if format is not None:
        raise UsageError("--format applies to files, not to an in-memory dataset")
    if schema_only:
        schema = schema_of(data)
        return LoadedDataset(
            schema.empty_table(), schema, frame_kind(data), type_name(data), None, schema_only=True
        )
    arrow, text = frame_to_arrow(data)
    return LoadedDataset(
        arrow, arrow.schema, frame_kind(data), type_name(data), arrow.num_rows, text
    )


def _without_engine_metadata(loaded: LoadedDataset) -> LoadedDataset:
    """``loaded`` without the field metadata only a live source may set.

    The engine reads ``contractum.*`` field metadata to skip a column whose type is not
    comparable or to accept a scale-0 decimal as an integer; a file or a data frame could carry
    the same keys, so they are removed from every dataset that is not a live table.
    """
    table = _strip_schema(loaded.table.schema)
    schema = _strip_schema(loaded.schema)
    if table is None and schema is None:
        return loaded
    return dataclasses.replace(
        loaded,
        table=loaded.table
        if table is None
        else pa.Table.from_arrays(loaded.table.columns, schema=table),
        schema=loaded.schema if schema is None else schema,
    )


def _strip_schema(schema: pa.Schema) -> pa.Schema | None:
    """``schema`` without the engine's metadata keys, or None when it carries none of them."""
    fields = list(schema)
    if not any(set(field.metadata or {}) & ENGINE_METADATA_KEYS for field in fields):
        return None
    return pa.schema(
        [
            pa.field(field.name, field.type, field.nullable, metadata=_kept(field.metadata))
            for field in fields
        ],
        metadata=schema.metadata,
    )


def _kept(metadata: dict[bytes, bytes] | None) -> dict[bytes, bytes] | None:
    kept = {
        key: value for key, value in (metadata or {}).items() if key not in ENGINE_METADATA_KEYS
    }
    return kept or None


def _names(object_name: str | Sequence[str] | None) -> tuple[str, ...]:
    if object_name is None:
        return ()
    names = (object_name,) if isinstance(object_name, str) else tuple(object_name)
    return tuple(name for name in names if name)


def _live_dataset(
    source: LiveSource,
    candidates: Sequence[str],
    columns: Iterable[str] | None,
    limit: int | None,
    timeout: int | None,
    ignore_case: bool,
    schema_only: bool,
) -> LoadedDataset:
    """Resolve the table in the catalog, read its schema, and unless schema-only its first rows.

    The schema is the catalog's (every column); the table holds the referenced columns only.
    A read that got every row of the table records the row count; a partial one does not.
    """
    limits = checked_limits(limit, timeout)
    ref = source.resolve(candidates, timeout=limits.timeout)
    schema = source.schema(ref, timeout=limits.timeout)
    descriptor = source.descriptor
    location = _live_location(descriptor, ref)
    if schema_only:
        return LoadedDataset(
            schema.empty_table(),
            schema,
            descriptor.kind,
            location,
            None,
            schema_only=True,
            source=descriptor,
            source_object=ref.display,
        )
    wanted = _catalog_columns(schema, columns, ignore_case)
    read = source.read(ref, wanted, limits)
    return LoadedDataset(
        read.table,
        schema,
        descriptor.kind,
        location,
        None if read.partial else read.rows_read,
        partial=read.partial,
        stop_reason=read.stop_reason,
        requested_limit=limits.rows,
        source=descriptor,
        source_object=ref.display,
    )


def _catalog_columns(
    schema: pa.Schema, columns: Iterable[str] | None, ignore_case: bool
) -> list[str]:
    """The catalog spelling of each wanted column that exists, in order, without repeats."""
    if columns is None:
        return list(schema.names)
    folded: dict[str, list[str]] = {}
    for name in schema.names:
        folded.setdefault(name.casefold(), []).append(name)
    found: list[str] = []
    for wanted in columns:
        if wanted in schema.names:
            match: str | None = wanted
        else:
            spellings = folded.get(wanted.casefold(), []) if ignore_case else []
            match = spellings[0] if len(spellings) == 1 else None
        if match is not None and match not in found:
            found.append(match)
    return found


def _live_location(descriptor: SourceDescriptor, ref: TableRef) -> str:
    """A locator for the report: kind, host, port, database and table, never a credential."""
    host = f"[{descriptor.host}]" if ":" in descriptor.host else descriptor.host
    port = f":{descriptor.port}" if descriptor.port is not None else ""
    return f"{descriptor.kind}://{host}{port}/{descriptor.database}/{ref.display}"


def _schema_dataset(
    data: PathLike, kind: str, dialect: str | None, object_name: str | Sequence[str] | None
) -> LoadedDataset:
    schema = schema_of(data, format=kind, dialect=dialect, object_name=object_name)
    return LoadedDataset(
        schema.empty_table(), schema, kind, os.fspath(data), None, schema_only=True
    )


def _load_path(
    data: PathLike,
    kind: str,
    columns: Iterable[str] | None,
    limit: int | None,
    ignore_case: bool,
) -> LoadedDataset:
    wanted = None if columns is None else list(columns)
    read = _read(kind, data, wanted, limit, ignore_case)
    return LoadedDataset(
        read.table, read.schema, kind, os.fspath(data), read.rows_total, read.text_columns
    )


def _read(
    kind: str,
    path: PathLike,
    columns: list[str] | None,
    limit: int | None,
    ignore_case: bool,
) -> FileRead:
    if kind == "parquet":
        return read_parquet(path, columns=columns, limit=limit, ignore_case=ignore_case)
    if kind == "delta":
        return read_delta(path, columns=columns, limit=limit, ignore_case=ignore_case)
    if kind in ("csv", "tsv"):
        return read_csv(path, delimiter="\t" if kind == "tsv" else ",", limit=limit)
    if kind == "ndjson":
        return read_ndjson(path, limit=limit)
    return read_json_array(path)
