"""Plain text shared by the report writers: the detail lines of one check and cell clean-up.

Only text the engine already rendered (masked and bounded samples) is used here; nothing is
read from the dataset again.
"""

from __future__ import annotations

from contractum.report.model import CheckResult, DatasetInfo, SourceInfo

# XML 1.0 forbids these code points (C0 controls other than tab, newline and carriage return,
# U+FFFE and U+FFFF), and a lone surrogate cannot be encoded as UTF-8. A translate table deletes
# them in one linear pass, with no regular expression.
_XML_INVALID: dict[int, None] = dict.fromkeys(
    [
        *range(0x00, 0x09),
        0x0B,
        0x0C,
        *range(0x0E, 0x20),
        *range(0xD800, 0xE000),
        0xFFFE,
        0xFFFF,
    ]
)

STATUS_WORDS = {
    "passed": "PASS",
    "failed": "FAIL",
    "warning": "WARN",
    "skipped": "SKIP",
    "error": "ERROR",
}


# What stopped a live read before its row limit, as a reader sees it. ``rows`` (the limit itself)
# reads as "first N rows"; an unknown reason is shown as it is.
STOP_TEXT = {"bytes": "256 MiB limit", "timeout": "time limit"}


def strip_xml_invalid(text: str) -> str:
    """Remove the characters XML 1.0 cannot carry."""
    return text.translate(_XML_INVALID)


def failing_text(check: CheckResult) -> str:
    """``n / total (p %)`` for a check with row counts, ``n`` with only a count, else ``-``."""
    if check.failed_rows is None:
        return "-"
    if not check.total_rows:
        return str(check.failed_rows)
    percent = check.failed_percent if check.failed_percent is not None else 0.0
    return f"{check.failed_rows} / {check.total_rows} ({percent:g} %)"


def sample_lines(check: CheckResult, limit: int | None = None) -> list[str]:
    """One ``row N: value`` line per sample, at most ``limit`` of them."""
    shown = check.samples if limit is None else check.samples[:limit]
    return [f"row {sample.row}: {sample.value}" for sample in shown]


def detail_lines(check: CheckResult, sample_limit: int | None = None) -> list[str]:
    """What a reader needs about one check: its message or skip reason, counts and samples."""
    lines: list[str] = []
    reason = check.message or check.skipped_reason
    if reason:
        lines.append(reason)
    if check.failed_rows is not None:
        lines.append(f"failing rows: {failing_text(check)}")
    if check.observed is not None:
        lines.append(f"observed: {check.observed}")
    if check.threshold is not None:
        lines.append(f"threshold: {check.threshold}")
    lines.extend(sample_lines(check, sample_limit))
    return lines


def plural(count: int, word: str) -> str:
    """``1 check`` or ``2 checks``."""
    return f"{count} {word}" if count == 1 else f"{count} {word}s"


def window_text(dataset: DatasetInfo) -> str | None:
    """Which rows a run tested, or None when it is a local run that saw every row.

    A live read is "first N rows (not random, not reproducible)" (no ORDER BY, so two runs may
    see different rows), "all N rows of the table" when the table fit in the limit, or "stopped
    at N rows: <why> (requested M)" when a byte or time cap ended it. N is always the rows read.
    """
    rows = dataset.rows_tested if dataset.rows_tested is not None else 0
    if dataset.sampling is not None:
        reason = dataset.stop_reason
        if reason is not None and reason != "rows":
            why = STOP_TEXT.get(reason, reason)
            requested = (
                "" if dataset.requested_limit is None else f" (requested {dataset.requested_limit})"
            )
            return f"stopped at {rows} rows: {why}{requested}"
        if not dataset.partial:
            return f"all {rows} rows of the table"
        return f"first {rows} rows (not random, not reproducible)"
    if not dataset.partial:
        return None
    if dataset.sampled:
        return f"a random sample of {rows} rows"
    return f"first {rows} rows"


def not_evaluated_text(dataset: DatasetInfo) -> str | None:
    """``N whole-table checks not evaluated`` when the window left any of them unjudged."""
    count = dataset.whole_table_not_evaluated
    if not count:
        return None
    return f"{plural(count, 'whole-table check')} not evaluated"


def window_line(dataset: DatasetInfo) -> str | None:
    """The window and the not-evaluated count on one line, or None when there is neither."""
    parts = [part for part in (window_text(dataset), not_evaluated_text(dataset)) if part]
    return "; ".join(parts) or None


def source_text(source: SourceInfo) -> str:
    """The live source in words: kind, then host, port, database, schema, table, sign-in, TLS
    and, when set, the catalog read that answered the columns."""
    fields = (
        ("host", source.host),
        ("port", source.port),
        ("database", source.database),
        ("schema", source.schema_name),
        ("table", source.object),
        ("sign-in", source.auth),
        ("TLS", source.tls),
        ("columns from", source.columns_from),
    )
    named = ", ".join(f"{label} {value}" for label, value in fields if value is not None)
    return f"{source.kind}: {named}" if named else source.kind
