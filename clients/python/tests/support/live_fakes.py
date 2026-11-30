"""An in-memory live source over the fixture ``orders`` rows (tests only).

``FakeLiveSource`` implements the ``LiveSource`` protocol without a database. Registered as the
connector of a kind (``monkeypatch.setitem(CONNECTORS, "postgres", CONNECTOR)``), ``connect``
returns one for a URL of that kind: the database ``bad`` serves the rows that break the contract,
any other database the conforming rows, and ``refused`` fails to sign in with a message that
holds the password of ``CONTRACTUM_SOURCE_PASSWORD`` unredacted (like a driver that echoes it), so
tests can prove the caller removes it, and ``stuck`` fails to close. ``FakeLiveSource.log``
records each open and close.
"""

from __future__ import annotations

import os
from collections.abc import Sequence
from types import TracebackType
from typing import Any, ClassVar, Self

import pyarrow as pa
from support.datasets import arrow_table, orders_rows

from contractum.errors import SourceError, UsageError
from contractum.sources.live import (
    ProbeResult,
    ReadResult,
    SampleLimits,
    SourceDescriptor,
    TableRef,
)
from contractum.sources.live.redact import Redactor

CONNECTOR = "support.live_fakes:FakeLiveSource"
CANARY_PASSWORD = "CANARY-source-password-7f3a"


class FakeLiveSource:
    """A live source whose one table, ``public.orders``, holds the fixture rows."""

    log: ClassVar[list[str]] = []

    def __init__(self, spec: Any = None, *, good: bool = True) -> None:
        database = getattr(spec, "database", None) or "shop"
        self.database = database
        self.table = arrow_table(orders_rows(good=good and database != "bad"))
        self.descriptor = SourceDescriptor(
            "postgres", "db.example", 5432, database, "public", "password", "verify-full"
        )
        self.opened = False
        self.closed = False
        self.resolved: list[tuple[str, ...]] = []
        self.redactor = Redactor()
        self.password = os.environ.get("CONTRACTUM_SOURCE_PASSWORD")
        self.redactor.register(self.password)

    def open(self) -> None:
        if self.database == "refused":
            raise SourceError(
                "sign-in",
                f"cannot sign in to PostgreSQL: the server rejected {self.password}",
                hint="set CONTRACTUM_SOURCE_PASSWORD",
            )
        self.opened = True
        self.log.append(f"open {self.database}")

    def probe(self, table: str | None = None, timeout: int | None = None) -> ProbeResult:
        return ProbeResult(())

    def resolve(self, candidates: Sequence[str], timeout: int | None = None) -> TableRef:
        if self.closed:
            raise UsageError("this fake source is closed")
        self.resolved.append(tuple(candidates))
        return TableRef(("public", "orders"), "public.orders")

    def schema(self, ref: TableRef, timeout: int | None = None) -> pa.Schema:
        return self.table.schema

    def read(self, ref: TableRef, columns: Sequence[str], limits: SampleLimits) -> ReadResult:
        table = self.table.select(list(columns))
        partial = table.num_rows > limits.rows
        kept = table.slice(0, limits.rows)
        return ReadResult(kept, kept.num_rows, partial, "rows" if partial else None)

    def close(self) -> None:
        if self.opened and not self.closed:
            self.log.append(f"close {self.database}")
        self.closed = True
        if self.database == "stuck":
            raise SourceError("connect", "cannot close the PostgreSQL connection: gone")

    def __enter__(self) -> Self:
        return self

    def __exit__(
        self,
        exc_type: type[BaseException] | None,
        exc: BaseException | None,
        traceback: TracebackType | None,
    ) -> None:
        self.close()


class NoOpenSource(FakeLiveSource):
    """A live source with only the protocol methods: it connects on first use."""

    open = None


class RefusedAndStuckSource(FakeLiveSource):
    """Fails to sign in, and then fails to close too."""

    def open(self) -> None:
        raise SourceError("sign-in", "cannot sign in to PostgreSQL")

    def close(self) -> None:
        raise SourceError("connect", "cannot close the PostgreSQL connection")
