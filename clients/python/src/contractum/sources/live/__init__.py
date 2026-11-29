"""Live database sources: test a table where it lives, with no export step.

A ``LiveSource`` is a read-only connection to one database. ``connect(source)`` parses the
source URL or saved source profile into its parts (never forwarding the text to a driver),
picks the connector for the kind and opens it; the connector module, and with it the database
driver, is imported only then.
``load_dataset`` accepts a ``LiveSource`` like a file: it resolves the table in the catalog, reads
its schema, and in sample mode reads the first rows of the referenced columns, bounded by rows,
bytes and wall-clock time (``limits``).

This module imports no driver and no sqlglot, so ``import contractum`` stays light.
"""

from __future__ import annotations

import importlib
from collections.abc import Sequence
from dataclasses import dataclass
from types import TracebackType
from typing import Protocol, Self, runtime_checkable

import pyarrow as pa

from contractum.errors import UsageError
from contractum.sources.live.limits import (
    CONNECT_TIMEOUT,
    DEFAULT_ROWS,
    DEFAULT_TIMEOUT,
    MAX_BYTES,
    MAX_ROWS,
    MAX_TIMEOUT,
    SampleLimits,
    checked_limits,
)
from contractum.sources.live.spec import parse_source

# Kind -> "module:attribute" of the connector (a class or a function that takes the spec), imported
# only when a source of that kind is opened (the same lazy pattern as the CLI command registry).
CONNECTORS: dict[str, str] = {
    "postgres": "contractum.sources.live.postgres:PostgresSource",
    "sqlserver": "contractum.sources.live.sqlserver:SqlServerSource",
    "snowflake": "contractum.sources.live.snowflake:SnowflakeSource",
    "databricks": "contractum.sources.live.databricks:open_databricks",
}


@dataclass(frozen=True)
class SourceDescriptor:
    """What a report may say about a source: never a password, a token or a full URL.

    ``host`` is empty for the Spark session of the Databricks runtime the code runs in.
    ``columns_from`` names the catalog read that answered the columns when an engine has more
    than one (Databricks: ``DESCRIBE TABLE EXTENDED AS JSON`` or ``information_schema.columns``).
    """

    kind: str
    host: str
    port: int | None
    database: str
    schema: str | None
    auth: str
    tls: str
    columns_from: str | None = None


@dataclass(frozen=True)
class TableRef:
    """A table as the catalog spells it: ``parts`` (schema, table) and a display name."""

    parts: tuple[str, ...]
    display: str


@dataclass(frozen=True)
class ReadResult:
    """The rows a sample read: ``partial`` when the table may hold more rows than were read.

    ``stop_reason`` says why the read stopped early: ``rows`` (the limit), ``bytes`` (the
    256 MiB cap) or ``timeout`` (the deadline); None for a read that got every row.
    """

    table: pa.Table
    rows_read: int
    partial: bool
    stop_reason: str | None


@dataclass(frozen=True)
class ProbeStage:
    """One step of a connection check: its name, whether it worked and a short detail.

    ``hint`` says how to fix a failed step, when there is a known fix.
    """

    name: str
    ok: bool
    detail: str
    hint: str | None = None


@dataclass(frozen=True)
class ProbeResult:
    """The steps of a connection check, in order; a step that did not run is left out.

    ``tables`` lists the tables a check without a table found in the default schema.
    """

    stages: tuple[ProbeStage, ...]
    tables: tuple[str, ...] = ()

    @property
    def ok(self) -> bool:
        return all(stage.ok for stage in self.stages)


@runtime_checkable
class LiveSource(Protocol):
    """A read-only connection to one database that the test engine can read a table from."""

    @property
    def descriptor(self) -> SourceDescriptor:
        """What a report may say about the source (read after ``schema`` for the final one)."""
        ...

    def probe(self, table: str | None = None, timeout: int | None = None) -> ProbeResult:
        """Check the connection, the sign-in and that the catalog can be read; read no rows."""
        ...

    def resolve(self, candidates: Sequence[str], timeout: int | None = None) -> TableRef:
        """The one table the first matching candidate name names, as the catalog spells it,
        within ``timeout`` seconds (the default read timeout when None)."""
        ...

    def schema(self, ref: TableRef, timeout: int | None = None) -> pa.Schema:
        """The column names, types and nullability of ``ref``, read from the catalog within
        ``timeout`` seconds (the default read timeout when None)."""
        ...

    def read(self, ref: TableRef, columns: Sequence[str], limits: SampleLimits) -> ReadResult:
        """The first ``limits.rows`` rows of ``columns`` of ``ref``, within ``limits.timeout``
        seconds and at most ``MAX_BYTES`` of data."""
        ...

    def close(self) -> None:
        """Close the connection."""
        ...

    def __enter__(self) -> Self: ...

    def __exit__(
        self,
        exc_type: type[BaseException] | None,
        exc: BaseException | None,
        traceback: TracebackType | None,
    ) -> None: ...


def connect(source: str) -> LiveSource:
    """Open the live source ``source``: a URL such as ``postgresql://USER@HOST:5432/DB``, or the
    name of a saved ``[sources.NAME]`` profile in the profiles file.

    The secret (a password, key passphrase, token or client secret, as the sign-in needs) comes
    from the environment (``CONTRACTUM_SOURCE_PASSWORD``, ``_TOKEN`` and so on for a URL,
    ``CONTRACTUM_SOURCE_<NAME>_PASSWORD`` and so on for a profile) or the OS keyring service
    ``contractum-source``, never from the URL or the profile. ``databricks:///CATALOG/SCHEMA``
    needs none: it reads through the Spark session of the Databricks runtime the code runs in.
    The connection opens on first use (``probe`` reports each step of opening it). Use the result
    as a context manager so the connection is closed.
    """
    spec = parse_source(source)
    target = CONNECTORS.get(spec.kind)
    if target is None:
        raise UsageError(f"reading a live {spec.kind} table is not supported by this version")
    module_name, _, attribute = target.partition(":")
    connector = getattr(importlib.import_module(module_name), attribute)
    opened: LiveSource = connector(spec)
    return opened


__all__ = [
    "CONNECTORS",
    "CONNECT_TIMEOUT",
    "DEFAULT_ROWS",
    "DEFAULT_TIMEOUT",
    "MAX_BYTES",
    "MAX_ROWS",
    "MAX_TIMEOUT",
    "LiveSource",
    "ProbeResult",
    "ProbeStage",
    "ReadResult",
    "SampleLimits",
    "SourceDescriptor",
    "TableRef",
    "checked_limits",
    "connect",
]
