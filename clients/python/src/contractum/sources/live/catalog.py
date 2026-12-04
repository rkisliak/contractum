"""The column inventory of a live source, written to a local ``contractum-catalog`` file.

``contractum catalog export`` reads, for every table of one schema (or of every user schema), the
column names, their type text, nullability and the column comment, through each adapter's fixed
``*.catalog`` template in ``gate``. No table row is read: no ``*.sample`` template runs. The file
is written locally and nothing is sent to Contractum; a steward uploads it in the UI or the API.

The file holds exactly ``format``, ``version``, ``generated_at``, ``source.adapter`` and
``tables[{schema, name, columns[{name, type, nullable, comment}]}]``. It never names the host,
the user, the database or a credential, and the model has no field for a value: a column is its
name, its type text, its nullability and its comment (cut at ``MAX_COMMENT_CHARS``).

This module imports no driver, no click and no network code.
"""

from __future__ import annotations

import json
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, Protocol, runtime_checkable

from contractum._atomic import write_atomic
from contractum.errors import UsageError
from contractum.sources.live import SourceDescriptor

CATALOG_FORMAT = "contractum-catalog"
CATALOG_VERSION = 1
MAX_COMMENT_CHARS = 1000
DEFAULT_MAX_COLUMNS = 5000


@dataclass(frozen=True)
class CatalogColumn:
    """One column as the catalog describes it: never a value."""

    schema: str
    table: str
    name: str
    type: str
    nullable: bool
    comment: str | None


@runtime_checkable
class CatalogAdapter(Protocol):
    """An adapter that can list the columns of every table of a schema from its catalog."""

    def catalog_columns(self, schema: str | None) -> list[CatalogColumn]:
        """The columns of every table of ``schema`` (of every user schema when None).

        Ordered by schema, table and column position; read with catalog statements only.
        """
        ...


@runtime_checkable
class CatalogSource(Protocol):
    """A live source that can export its column inventory (every ``SqlSource``)."""

    @property
    def descriptor(self) -> SourceDescriptor:
        """What may be said about the source; ``kind`` names the adapter in the file."""
        ...

    def catalog(
        self,
        schema: str | None,
        timeout: int | None = None,
        max_columns: int = DEFAULT_MAX_COLUMNS,
    ) -> list[CatalogColumn]:
        """The columns of every table of ``schema`` (of every user schema when None)."""
        ...


def build_catalog(
    adapter_name: str, columns: Sequence[CatalogColumn], generated_at: datetime
) -> dict[str, Any]:
    """The ``contractum-catalog`` v1 document of ``columns``, grouped by table in their order."""
    tables: dict[tuple[str, str], list[dict[str, Any]]] = {}
    for column in columns:
        tables.setdefault((column.schema, column.table), []).append(
            {
                "name": column.name,
                "type": column.type,
                "nullable": column.nullable,
                "comment": _comment(column.comment),
            }
        )
    stamp = generated_at.astimezone(UTC).replace(microsecond=0)
    return {
        "format": CATALOG_FORMAT,
        "version": CATALOG_VERSION,
        "generated_at": stamp.isoformat().replace("+00:00", "Z"),
        "source": {"adapter": adapter_name},
        "tables": [
            {"schema": schema, "name": table, "columns": rows}
            for (schema, table), rows in tables.items()
        ],
    }


def write_catalog(path: str | Path, document: dict[str, Any], *, force: bool) -> None:
    """Write ``document`` as UTF-8 JSON with sorted keys to ``path``, atomically.

    An existing file is kept unless ``force`` is given; the bytes go to a temporary file in the
    same directory that then replaces the target, so a reader never sees half a file.
    """
    target = Path(path)
    if target.is_dir():
        raise UsageError(f"{target} is a directory", hint="pass a file path to -o")
    if target.exists() and not force:
        raise UsageError(f"{target} already exists", hint="pass --force to replace it")
    text = json.dumps(document, sort_keys=True, indent=2, ensure_ascii=False) + "\n"
    write_atomic(target, text.encode("utf-8"))


def _comment(comment: str | None) -> str | None:
    if comment is None:
        return None
    return comment[:MAX_COMMENT_CHARS]


__all__ = [
    "CATALOG_FORMAT",
    "CATALOG_VERSION",
    "DEFAULT_MAX_COLUMNS",
    "MAX_COMMENT_CHARS",
    "CatalogAdapter",
    "CatalogColumn",
    "CatalogSource",
    "build_catalog",
    "write_catalog",
]
