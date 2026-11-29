"""Live database sources: test a table where it lives, with no export step.

A ``LiveSource`` is a read-only connection to one database. ``connect(source)`` parses the
source URL or saved source profile into its parts (never forwarding the text to a driver),
picks the connector for the kind and opens it; the connector module, and with it the database
driver, is imported only then.
``load_dataset`` accepts a ``LiveSource`` like a file: it resolves the table in the catalog, reads
its schema, and in sample mode reads the first rows of the referenced columns.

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
from contractum.sources.live.spec import parse_source

# Rows a sample reads when no --limit is given.
DEFAULT_ROWS = 10_000

# Kind -> "module:attribute" of the connector class, imported only when a source of that kind is
# opened (the same lazy pattern as the CLI command registry).
CONNECTORS: dict[str, str] = {
    "postgres": "contractum.sources.live.postgres:PostgresSource",
}


@dataclass(frozen=True)
class SourceDescriptor:
    """What a report may say about a source: never a password, a token or a full URL."""

    kind: str
    host: str
    port: int | None
    database: str
    schema: str | None
    auth: str
    tls: str


@dataclass(frozen=True)
class TableRef:
    """A table as the catalog spells it: ``parts`` (schema, table) and a display name."""

    parts: tuple[str, ...]
    display: str


@dataclass(frozen=True)
class ReadResult:
    """The rows a sample read: ``partial`` when the table holds more rows than were read."""

    table: pa.Table
    rows_read: int
    partial: bool
    stop_reason: str | None


@dataclass(frozen=True)
class ProbeStage:
    """One step of a connection check: its name, whether it worked and a short detail."""

    name: str
    ok: bool
    detail: str


@dataclass(frozen=True)
class ProbeResult:
    """The steps of a connection check, in order."""

    stages: tuple[ProbeStage, ...]

    @property
    def ok(self) -> bool:
        return all(stage.ok for stage in self.stages)


@runtime_checkable
class LiveSource(Protocol):
    """A read-only connection to one database that the test engine can read a table from."""

    descriptor: SourceDescriptor

    def probe(self) -> ProbeResult:
        """Check the connection, the sign-in and that the catalog can be read; read no rows."""
        ...

    def resolve(self, candidates: Sequence[str]) -> TableRef:
        """The one table the first matching candidate name names, as the catalog spells it."""
        ...

    def schema(self, ref: TableRef) -> pa.Schema:
        """The column names, types and nullability of ``ref``, read from the catalog."""
        ...

    def read(self, ref: TableRef, columns: Sequence[str], limit: int | None) -> ReadResult:
        """The first ``limit`` rows (``DEFAULT_ROWS`` when None) of ``columns`` of ``ref``."""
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

    The password comes from the environment (``CONTRACTUM_SOURCE_PASSWORD`` for a URL,
    ``CONTRACTUM_SOURCE_<NAME>_PASSWORD`` for a profile) or the OS keyring service
    ``contractum-source``, never from the URL or the profile. Use the result as a context manager
    so the connection is closed.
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
    "DEFAULT_ROWS",
    "LiveSource",
    "ProbeResult",
    "ProbeStage",
    "ReadResult",
    "SourceDescriptor",
    "TableRef",
    "connect",
]
