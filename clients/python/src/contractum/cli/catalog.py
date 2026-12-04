"""The ``catalog`` command group: export a live source's column inventory to a local file.

``catalog export`` reads the column names, types, nullability and comments of every table of one
schema (or of every user schema) through the gate's fixed ``*.catalog`` templates and writes a
``contractum-catalog`` v1 JSON file. No table row is read and nothing is sent to Contractum: a
steward uploads the file in the UI or the API. Only counts and the path are printed.
"""

from __future__ import annotations

from datetime import UTC, datetime
from pathlib import Path

import click

from contractum.cli import output
from contractum.cli.context import get_options
from contractum.errors import UsageError


@click.group()
def catalog() -> None:
    """Export a live source's column inventory to a file."""


@catalog.command("export", short_help="Write the column inventory of a live source to a file.")
@click.argument("source_name", metavar="SOURCE")
@click.option(
    "--schema",
    "schema",
    metavar="NAME",
    default=None,
    help="Export the tables of this schema only (default: every user schema).",
)
@click.option(
    "-o",
    "--output",
    "output_path",
    required=True,
    type=click.Path(dir_okay=False, path_type=Path),
    metavar="PATH",
    help="The file to write (JSON).",
)
@click.option("--force", is_flag=True, default=False, help="Replace PATH when it exists.")
@click.option(
    "--timeout",
    "timeout",
    type=int,
    default=None,
    metavar="SECONDS",
    help="Stop the catalog read after SECONDS (default 60, at most 600).",
)
@click.option(
    "--max-columns",
    "max_columns",
    type=int,
    default=None,
    metavar="N",
    help="Stop when the catalog holds more than N columns (default 5000).",
)
@click.pass_context
def export(
    ctx: click.Context,
    source_name: str,
    schema: str | None,
    output_path: Path,
    force: bool,
    timeout: int | None,
    max_columns: int | None,
) -> None:
    """Write the column names, types, nullability and comments of SOURCE to PATH.

    SOURCE is a URL such as postgresql://USER@HOST:5432/DATABASE, or the name of a
    [sources.NAME] profile in the profiles file, as for `contractum source test`. No table row
    and no value is read, and nothing is sent to Contractum: upload the file in the glossary
    screen or through the API. The file never names the host, the user or the database. An
    existing PATH is kept unless --force is given. Exit 0 on success, 2 on any failure.
    """
    from contractum.sources.live import checked_limits, connect
    from contractum.sources.live.catalog import (
        DEFAULT_MAX_COLUMNS,
        CatalogSource,
        build_catalog,
        write_catalog,
    )

    # Refuse bad options and an existing file before anything is sent to the database.
    checked_limits(None, timeout)
    limit = DEFAULT_MAX_COLUMNS if max_columns is None else max_columns
    if limit < 1:
        raise UsageError("--max-columns must be at least 1")
    if output_path.exists() and not force:
        raise UsageError(f"{output_path} already exists", hint="pass --force to replace it")
    with connect(source_name) as live:
        if not isinstance(live, CatalogSource):
            raise UsageError("this source cannot export its catalog")
        columns = live.catalog(schema, timeout, limit)
        adapter = live.descriptor.kind
    document = build_catalog(adapter, columns, datetime.now(UTC))
    write_catalog(output_path, document, force=force)
    tables = len(document["tables"])
    output.info(f"exported {len(columns)} columns of {tables} tables", get_options(ctx))
    click.echo(str(output_path))
