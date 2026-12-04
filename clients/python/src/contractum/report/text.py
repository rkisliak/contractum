"""Plain text shared by the report writers: the detail lines of one check and cell clean-up.

Only text the engine already rendered (masked and bounded samples) is used here; nothing is
read from the dataset again.
"""

from __future__ import annotations

from collections.abc import Sequence

from contractum.models import ColumnMeaning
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


MEANING_NOT_AVAILABLE = "meaning not available"
MAX_MEANING_CHARS = 300
# The statuses whose column gets a "should mean" line: the check found or hit a problem.
_SHOULD_MEAN = frozenset({"failed", "error"})


def _one_line(text: str, limit: int) -> str:
    """Printable characters only (no terminal control sequence), one line, at most ``limit``."""
    flat = " ".join("".join(ch if ch.isprintable() else " " for ch in text).split())
    return flat if len(flat) <= limit else flat[: limit - 3] + "..."


def meaning_text(meaning: ColumnMeaning) -> str:
    """``<name> v<version>: <meaning>`` on one bounded line, or ``meaning not available``."""
    if not meaning.available or not meaning.name:
        return MEANING_NOT_AVAILABLE
    version = meaning.version or str(meaning.major)
    body = f": {meaning.meaning}" if meaning.meaning else ""
    return _one_line(f"{meaning.name} v{version}{body}", MAX_MEANING_CHARS)


def meaning_lines(meanings: Sequence[ColumnMeaning]) -> list[str]:
    """One ``<column>: <meaning text>`` line per bound column, in document order."""
    return [f"{m.column or m.pointer}: {meaning_text(m)}" for m in meanings]


def meaning_for(check: CheckResult, meanings: Sequence[ColumnMeaning]) -> ColumnMeaning | None:
    """The meaning bound to the check's column (the first binding of that name), or None."""
    if check.column is None:
        return None
    return next((m for m in meanings if m.column == check.column), None)


def should_mean_line(check: CheckResult, meanings: Sequence[ColumnMeaning]) -> str | None:
    """``should mean: ...`` for a failed or errored check on a bound column, else None."""
    if check.status not in _SHOULD_MEAN:
        return None
    meaning = meaning_for(check, meanings)
    return None if meaning is None else f"should mean: {meaning_text(meaning)}"


def detail_lines(
    check: CheckResult,
    sample_limit: int | None = None,
    meanings: Sequence[ColumnMeaning] = (),
) -> list[str]:
    """What a reader needs about one check: its message or skip reason, what a failing bound
    column should mean, counts and samples."""
    lines: list[str] = []
    reason = check.message or check.skipped_reason
    if reason:
        lines.append(reason)
    should = should_mean_line(check, meanings)
    if should is not None:
        lines.append(should)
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
