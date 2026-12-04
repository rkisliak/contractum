"""The shared text helpers of the report writers."""

from __future__ import annotations

import pytest
from support.reports import check, live_report, live_source, make_report, sample

from contractum.report.text import (
    detail_lines,
    failing_text,
    not_evaluated_text,
    plural,
    sample_lines,
    source_text,
    strip_xml_invalid,
    window_line,
    window_text,
)


def test_failing_text_covers_every_shape_of_counts() -> None:
    assert failing_text(check("a", "passed")) == "-"
    assert failing_text(check("a", "failed", failed_rows=3)) == "3"
    assert failing_text(check("a", "failed", failed_rows=1, total_rows=4)) == "1 / 4 (0 %)"
    full = check("a", "failed", failed_rows=1, total_rows=4, failed_percent=25.0)
    assert failing_text(full) == "1 / 4 (25 %)"


def test_detail_lines_hold_reason_counts_observed_threshold_and_samples() -> None:
    result = check(
        "a",
        "failed",
        message="too many nulls",
        failed_rows=2,
        total_rows=10,
        failed_percent=20.0,
        observed=0.2,
        threshold=0.1,
        samples=(sample(3, "x"), sample(4, "y")),
    )

    assert detail_lines(result) == [
        "too many nulls",
        "failing rows: 2 / 10 (20 %)",
        "observed: 0.2",
        "threshold: 0.1",
        "row 3: x",
        "row 4: y",
    ]
    assert detail_lines(result, sample_limit=1)[-1] == "row 3: x"
    assert sample_lines(result, 0) == []


def test_detail_lines_of_a_bare_check_are_empty() -> None:
    assert detail_lines(check("a", "passed")) == []
    assert detail_lines(check("a", "skipped", skipped_reason="why")) == ["why"]


def test_strip_xml_invalid_keeps_tabs_newlines_and_text() -> None:
    assert strip_xml_invalid("a\tb\nc\r\x00\x08￾\ud800d") == "a\tb\nc\rd"


def _xml_char(code: int) -> bool:
    """XML 1.0 Char production, restricted to the code points a UTF-8 str can carry."""
    return (
        code in (0x9, 0xA, 0xD)
        or 0x20 <= code <= 0xD7FF
        or 0xE000 <= code <= 0xFFFD
        or 0x10000 <= code <= 0x10FFFF
    )


def test_strip_xml_invalid_removes_exactly_the_code_points_xml_forbids() -> None:
    every = "".join(chr(code) for code in range(0x11000))
    expected = "".join(ch for ch in every if _xml_char(ord(ch)))
    assert strip_xml_invalid(every) == expected


@pytest.mark.parametrize(
    ("fields", "expected"),
    [
        ({}, "first 10000 rows (not random, not reproducible)"),
        ({"partial": False, "stop_reason": None, "rows_tested": 300}, "all 300 rows of the table"),
        (
            {"stop_reason": "bytes", "rows_tested": 274812, "requested_limit": 1000000},
            "stopped at 274812 rows: 256 MiB limit (requested 1000000)",
        ),
        (
            {"stop_reason": "timeout", "rows_tested": 7},
            "stopped at 7 rows: time limit (requested 10000)",
        ),
        (
            {"stop_reason": "cancelled", "rows_tested": 7, "requested_limit": None},
            "stopped at 7 rows: cancelled",
        ),
        ({"rows_tested": None}, "first 0 rows (not random, not reproducible)"),
    ],
    ids=["first-n", "whole-table", "byte-cap", "deadline", "unknown-reason", "no-count"],
)
def test_the_window_of_a_live_read(fields: dict[str, object], expected: str) -> None:
    assert window_text(live_report(**fields).dataset) == expected


def test_the_window_of_a_local_read() -> None:
    assert window_text(make_report().dataset) is None
    assert window_text(make_report(partial=False).dataset) is None
    assert window_text(make_report(partial=True, rows_tested=3).dataset) == "first 3 rows"
    sampled = make_report(partial=True, sampled=True, rows_tested=2).dataset
    assert window_text(sampled) == "a random sample of 2 rows"


def test_the_not_evaluated_count_is_shown_only_above_zero() -> None:
    assert not_evaluated_text(make_report().dataset) is None
    assert not_evaluated_text(make_report(whole_table_not_evaluated=0).dataset) is None
    one = make_report(whole_table_not_evaluated=1).dataset
    assert not_evaluated_text(one) == "1 whole-table check not evaluated"
    assert plural(3, "check") == "3 checks"


def test_the_window_line_joins_what_is_known() -> None:
    assert window_line(make_report().dataset) is None
    only_count = make_report(partial=False, whole_table_not_evaluated=1).dataset
    assert window_line(only_count) == "1 whole-table check not evaluated"
    assert window_line(live_report().dataset) == (
        "first 10000 rows (not random, not reproducible); 2 whole-table checks not evaluated"
    )


def test_source_text_names_only_known_fields() -> None:
    assert source_text(live_source()) == (
        "postgres: host db.example, port 5432, database shop, schema public, "
        "table public.orders, sign-in password, TLS verify-full"
    )
    bare = live_source(
        kind="databricks",
        host=None,
        port=None,
        database=None,
        schema_name=None,
        object=None,
        auth=None,
        tls=None,
    )
    assert source_text(bare) == "databricks"


def test_source_text_names_the_catalog_read_that_answered_the_columns() -> None:
    source = live_source(kind="databricks", port=None, columns_from="information_schema.columns")

    assert source_text(source).endswith(", columns from information_schema.columns")


def test_meaning_text_names_the_term_version_and_meaning() -> None:
    from support.reports import meaning

    from contractum.report.text import MEANING_NOT_AVAILABLE, meaning_lines, meaning_text

    assert meaning_text(meaning("id")) == "Customer ID v1.2: Who placed the order."
    assert meaning_text(meaning("id", version=None, meaning=None)) == "Customer ID v1"
    assert meaning_text(meaning("id", available=False)) == MEANING_NOT_AVAILABLE
    assert MEANING_NOT_AVAILABLE == "meaning not available"
    hostile = meaning("id", meaning="line\none\x1b[31m red" + "x" * 400)
    text = meaning_text(hostile)
    assert "\n" not in text
    assert "\x1b" not in text
    assert len(text) == 300
    assert text.endswith("...")
    assert meaning_lines([meaning("id"), meaning("x", column=None, available=False)]) == [
        "id: Customer ID v1.2: Who placed the order.",
        "/schema/0/properties/x: meaning not available",
    ]


def test_only_a_failed_or_errored_bound_column_says_what_it_should_mean() -> None:
    from support.reports import meaning

    from contractum.report.text import detail_lines, should_mean_line

    meanings = [meaning("id"), meaning("amount", available=False)]
    failed = check("orders.id.required", "failed", column="id", message="nulls")
    assert detail_lines(failed, meanings=meanings)[:2] == [
        "nulls",
        "should mean: Customer ID v1.2: Who placed the order.",
    ]
    errored = check("orders.amount.type", "error", column="amount", message="x")
    assert should_mean_line(errored, meanings) == "should mean: meaning not available"
    assert should_mean_line(check("a", "passed", column="id"), meanings) is None
    assert should_mean_line(check("a", "warning", column="id"), meanings) is None
    assert should_mean_line(check("a", "failed", column="other"), meanings) is None
    assert should_mean_line(check("a", "failed"), meanings) is None
    assert detail_lines(failed) == ["nulls"]
