"""A fake SQL adapter that answers a catalog export, for the catalog unit and CLI tests."""

from __future__ import annotations

from collections.abc import Sequence

from contractum.sources.live import SourceDescriptor
from contractum.sources.live.catalog import CatalogColumn
from contractum.sources.live.redact import Redactor

ORDERS = (
    CatalogColumn("sales", "orders", "id", "bigint", False, "Order key"),
    CatalogColumn("sales", "orders", "amount", "numeric(12,2)", True, None),
    CatalogColumn("sales", "customers", "email", "text", True, "Contact email"),
)


class FakeCatalogAdapter:
    """Answers ``catalog_columns`` from ``columns``, or raises ``error``; records every call."""

    label = "FakeSQL"
    user = "reader"
    default_schema = "public"
    statement_timeout = 600
    missing_table_hint = "pass --table SCHEMA.TABLE"

    def __init__(
        self,
        columns: Sequence[CatalogColumn] = ORDERS,
        *,
        error: BaseException | None = None,
        secret: str | None = None,
    ) -> None:
        self.descriptor = SourceDescriptor(
            "postgres", "db.example", 5432, "shop", None, "password", "verify-full"
        )
        self.redactor = Redactor()
        self.redactor.register(secret)
        self.columns = list(columns)
        self.error = error
        self.calls: list[str] = []

    def connect(self) -> None:
        self.calls.append("connect")

    def limit_statements(self, seconds: int) -> None:
        self.calls.append(f"limit {seconds}")

    def classify_connect_error(self, exc: Exception) -> str:
        return "connect"

    def is_cancelled(self, exc: Exception) -> bool:
        return False

    def sign_in_hint(self) -> str:
        return "set FAKE_PASSWORD"

    def catalog_columns(self, schema: str | None) -> list[CatalogColumn]:
        self.calls.append(f"catalog {schema}")
        if self.error is not None:
            raise self.error
        return [column for column in self.columns if schema in (None, column.schema)]

    def sample(self, *args: object) -> None:
        raise AssertionError("a catalog export read table rows")

    def cancel(self) -> None:
        self.calls.append("cancel")

    def close(self) -> None:
        self.calls.append("close")


__all__ = ["ORDERS", "FakeCatalogAdapter"]
