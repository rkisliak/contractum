"""The ``source`` command group: check a live database source without reading its data.

``source test`` opens the source, signs in and reads the catalog, and prints one line per step.
It never prints the source as given (a URL may hold more than the report needs), only what the
source descriptor says about it, and every detail passes the redactor of the live sources and is
escaped, because it can carry driver text and names from the database catalog.
"""

from __future__ import annotations

import click

from contractum.cli import output
from contractum.cli.context import get_options
from contractum.errors import SourceError

STAGES = ("connect", "sign-in", "structure")
"""The steps of a connection check, in the order they run."""

# The SourceError code a failed step is reported with.
_FAILURE_CODES = {"connect": "connect", "sign-in": "sign-in", "structure": "refused-statement"}


@click.group()
def source() -> None:
    """Check live database sources: connection, sign-in and access to the table structure."""


@source.command("test", short_help="Check the connection, the sign-in and the structure read.")
@click.argument("source_name", metavar="SOURCE")
@click.option(
    "--table",
    "table",
    metavar="NAME",
    default=None,
    help=(
        "Read the columns of this table or view, as TABLE or SCHEMA.TABLE (default: list the "
        "tables of the source's schema)."
    ),
)
@click.option(
    "--timeout",
    "timeout",
    type=int,
    default=None,
    metavar="SECONDS",
    help="Stop the structure read after SECONDS (default 60, at most 600).",
)
@click.pass_context
def source_test(
    ctx: click.Context, source_name: str, table: str | None, timeout: int | None
) -> None:
    """Check that SOURCE accepts a connection and a sign-in and that its structure can be read.

    SOURCE is a URL such as postgresql://USER@HOST:5432/DATABASE, or the name of a
    [sources.NAME] profile in the profiles file; the password comes from the environment or the
    OS keyring, as for `contractum test --source`. No table row is read. Exit 0 when every step
    passed, 2 when one failed.
    """
    from contractum.engine.masking import escape_text
    from contractum.report.model import SourceInfo
    from contractum.report.text import source_text
    from contractum.sources.live import checked_limits, connect
    from contractum.sources.live.redact import clean_all
    from contractum.sources.live.spec import split_name

    def shown(text: str) -> str:
        return escape_text(clean_all(text))

    # Refuse a bad --timeout or --table before anything is sent to the database.
    checked_limits(None, timeout)
    if table is not None:
        split_name(table)
    with connect(source_name) as live:
        descriptor = live.descriptor
        info = SourceInfo(
            kind=descriptor.kind,
            host=descriptor.host,
            port=descriptor.port,
            database=descriptor.database,
            schema_name=descriptor.schema,
            auth=descriptor.auth,
            tls=descriptor.tls,
        )
        output.info(f"checking {shown(source_text(info))}", get_options(ctx))
        result = live.probe(table, timeout)
        stages = {stage.name: stage for stage in result.stages}
        for name in STAGES:
            stage = stages.get(name)
            if stage is None:
                click.echo(f"{name}: not run")
                continue
            word = "ok" if stage.ok else "failed"
            detail = f" ({shown(stage.detail)})" if stage.detail else ""
            click.echo(f"{name}: {word}{detail}")
        for found in result.tables:
            click.echo(f"  {shown(found)}")
        failed = next((stage for stage in result.stages if not stage.ok), None)
        if failed is not None:
            raise SourceError(
                _FAILURE_CODES.get(failed.name, "connect"),
                f"the {failed.name} step of the connection check failed",
                hint=None if failed.hint is None else clean_all(failed.hint),
            )
