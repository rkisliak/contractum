"""Whole-table checks on a partial window: a proven violation fails, anything else is skipped.

A window is partial when the checks see only part of the table: a live read that hit its limit,
a local ``--limit`` that cut rows, or a random ``--sample``. Unique, the primary key,
``duplicateValues`` and ``rowCount`` say something about every row, so on such a window they are
never passed. A duplicate the window holds is a duplicate of the table, so it still fails.
"""

from __future__ import annotations

from typing import Any

import pyarrow as pa
import pytest
from support.engine import prop
from support.odcs import contract_doc

from contractum.engine.arrow_backend import ArrowBackend
from contractum.engine.backend import RunOptions
from contractum.engine.checks import RowCount
from contractum.engine.plan import PlanOptions, plan
from contractum.engine.quality import (
    UPPER_BOUND_OPERATORS,
    WHOLE_TABLE_REASON,
    evaluate_quality,
    window_verdict,
)
from contractum.odcs import find_object
from contractum.report.model import CheckResult, ContractInfo, DatasetInfo, ToolInfo, build_report

_ROWS = 10
_SAMPLE_REASON = "row count of a sample is meaningless"


def _outcomes(
    schema: dict[str, Any], table: pa.Table, *, partial: bool, sampled: bool = False
) -> dict[str, CheckResult]:
    """Report entries by check id, including the checks the plan already skipped."""
    document = contract_doc(schema=[{"name": "t", **schema}])
    the_plan = plan(find_object(document), PlanOptions(partial=partial, sampled=sampled))
    backend = ArrowBackend(table, partial=partial, sampled=sampled)
    report = build_report(
        tool=ToolInfo(version="0"),
        contract=ContractInfo(source="file"),
        dataset=DatasetInfo(kind="arrow"),
        plan=the_plan,
        outcomes=backend.evaluate(the_plan.checks, RunOptions()),
    )
    return {check.id: check for check in report.checks}


def _with_duplicates(count: int) -> pa.Table:
    """``_ROWS`` rows of ``x`` whose duplicateValues count (the surplus) is ``count``."""
    values = [0] * count + list(range(_ROWS - count))
    return pa.table({"x": pa.array(values, pa.int64())})


def _quality(rule: dict[str, Any], table: pa.Table, *, partial: bool, **kw: Any) -> CheckResult:
    schema = {"properties": [prop("x", "integer", quality=[{"type": "library", **rule}])]}
    (outcome,) = (
        o for o in _outcomes(schema, table, partial=partial, **kw).values() if o.rule == "quality"
    )
    return outcome


def _object_quality(rule: dict[str, Any], *, partial: bool, **kw: Any) -> CheckResult:
    schema = {"properties": [prop("x", "integer")], "quality": [{"type": "library", **rule}]}
    outcomes = _outcomes(schema, _with_duplicates(0), partial=partial, **kw)
    (outcome,) = (o for o in outcomes.values() if o.rule == "quality")
    return outcome


# --- unique -----------------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("values", "partial", "status"),
    [
        ([1, 2, 1, 3, 4], True, "failed"),
        ([1, 2, 3, 4, 5], True, "skipped"),
        ([1, 2, 1, 3, 4], False, "failed"),
        ([1, 2, 3, 4, 5], False, "passed"),
    ],
    ids=["partial-duplicate", "partial-clean", "full-duplicate", "full-clean"],
)
def test_unique_on_a_window(values: list[int], partial: bool, status: str) -> None:
    table = pa.table({"x": pa.array(values, pa.int64())})

    outcome = _outcomes({"properties": [prop("x", "integer", unique=True)]}, table, partial=partial)

    unique = outcome["t.x.unique"]
    assert unique.status == status
    if status == "skipped":
        assert unique.skipped_reason == WHOLE_TABLE_REASON
    if status == "failed" and partial:
        assert unique.message is not None
        assert unique.message.endswith("in the first 5 rows")
    if status == "failed" and not partial:
        assert "in the first" not in str(unique.message)


def test_unique_on_a_random_sample_names_the_sample() -> None:
    duplicate = pa.table({"x": pa.array([1, 1, 2], pa.int64())})
    clean = pa.table({"x": pa.array([1, 2, 3], pa.int64())})
    schema = {"properties": [prop("x", "integer", unique=True)]}

    failed = _outcomes(schema, duplicate, partial=False, sampled=True)["t.x.unique"]
    skipped = _outcomes(schema, clean, partial=False, sampled=True)["t.x.unique"]

    assert failed.status == "failed"
    assert str(failed.message).endswith("in the sample")
    assert (skipped.status, skipped.skipped_reason) == ("skipped", WHOLE_TABLE_REASON)


def test_a_unique_check_the_kernel_cannot_judge_keeps_its_own_reason() -> None:
    table = pa.table({"x": pa.array([[1], [2]], pa.list_(pa.int64()))})
    schema = {"properties": [prop("x", "array", unique=True)]}

    outcome = _outcomes(schema, table, partial=True)["t.x.unique"]

    assert outcome.status == "skipped"
    assert outcome.skipped_reason != WHOLE_TABLE_REASON


# --- primary key ------------------------------------------------------------------------------

_KEY = {"properties": [prop("id", "integer", primaryKey=True), prop("v", "string")]}


@pytest.mark.parametrize(
    ("ids", "partial", "status"),
    [
        ([1, None, 3], True, "failed"),
        ([1, 2, 1], True, "failed"),
        ([1, 2, 3], True, "skipped"),
        ([1, None, 3], False, "failed"),
        ([1, 2, 3], False, "passed"),
    ],
    ids=["partial-null", "partial-duplicate", "partial-clean", "full-null", "full-clean"],
)
def test_the_primary_key_on_a_window(ids: list[int | None], partial: bool, status: str) -> None:
    table = pa.table({"id": pa.array(ids, pa.int64()), "v": ["a", "b", "c"]})

    outcome = _outcomes(_KEY, table, partial=partial)["t.primary_key"]

    assert outcome.status == status
    if status == "skipped":
        assert outcome.skipped_reason == WHOLE_TABLE_REASON
    if status == "failed" and partial:
        assert str(outcome.message).endswith("in the first 3 rows")


# --- duplicateValues --------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("operator", "threshold", "count", "partial_status", "full_status"),
    [
        ("mustBe", 0, 1, "failed", "failed"),
        ("mustBe", 0, 0, "skipped", "passed"),
        ("mustBe", 2, 3, "failed", "failed"),
        ("mustBe", 2, 1, "skipped", "failed"),
        ("mustBe", 2, 2, "skipped", "passed"),
        ("mustBeLessThan", 3, 4, "failed", "failed"),
        ("mustBeLessThan", 3, 3, "failed", "failed"),
        ("mustBeLessThan", 3, 2, "skipped", "passed"),
        ("mustBeLessOrEqualTo", 1, 2, "failed", "failed"),
        ("mustBeLessOrEqualTo", 1, 1, "skipped", "passed"),
        ("mustBeGreaterThan", 0, 0, "skipped", "failed"),
        ("mustBeGreaterThan", 0, 3, "skipped", "passed"),
        ("mustBeGreaterOrEqualTo", 1, 2, "skipped", "passed"),
        ("mustBeGreaterOrEqualTo", 1, 0, "skipped", "failed"),
        ("mustBeBetween", [0, 1], 3, "skipped", "failed"),
        ("mustBeBetween", [0, 1], 1, "skipped", "passed"),
        ("mustNotBeBetween", [0, 1], 3, "skipped", "passed"),
        ("mustNotBe", 0, 2, "skipped", "passed"),
        ("mustNotBe", 0, 0, "skipped", "failed"),
    ],
)
@pytest.mark.parametrize("partial", [True, False], ids=["partial", "full"])
def test_duplicate_values_in_rows_on_a_window(
    operator: str,
    threshold: Any,
    count: int,
    partial_status: str,
    full_status: str,
    partial: bool,
) -> None:
    rule = {"metric": "duplicateValues", operator: threshold}

    outcome = _quality(rule, _with_duplicates(count), partial=partial)

    expected = partial_status if partial else full_status
    assert outcome.status == expected
    if partial and expected == "skipped":
        assert outcome.skipped_reason == WHOLE_TABLE_REASON
    if partial and expected == "failed":
        assert operator in UPPER_BOUND_OPERATORS
        assert f"in the first {_ROWS} rows" in str(outcome.message)


@pytest.mark.parametrize(
    ("operator", "threshold", "full_status"),
    [
        ("mustBeLessThan", 10, "failed"),
        ("mustBe", 0, "failed"),
        ("mustBeLessOrEqualTo", 50, "passed"),
        ("mustBeGreaterThan", 10, "passed"),
    ],
)
@pytest.mark.parametrize("partial", [True, False], ids=["partial", "full"])
def test_duplicate_values_in_percent_are_never_judged_on_a_window(
    operator: str, threshold: Any, full_status: str, partial: bool
) -> None:
    rule = {"metric": "duplicateValues", operator: threshold, "unit": "percent"}

    outcome = _quality(rule, _with_duplicates(4), partial=partial)

    if partial:
        assert (outcome.status, outcome.skipped_reason) == ("skipped", WHOLE_TABLE_REASON)
    else:
        assert outcome.status == full_status


def test_object_level_duplicate_values_follow_the_same_rule() -> None:
    rule = {"metric": "duplicateValues", "mustBe": 0, "arguments": {"properties": ["x"]}}

    partial = _object_quality(rule, partial=True)
    full = _object_quality(rule, partial=False)

    assert (partial.status, partial.skipped_reason) == ("skipped", WHOLE_TABLE_REASON)
    assert full.status == "passed"


def test_a_duplicate_found_in_a_random_sample_fails_naming_the_sample() -> None:
    rule = {"metric": "duplicateValues", "mustBe": 0}

    failed = _quality(rule, _with_duplicates(2), partial=False, sampled=True)
    skipped = _quality(rule, _with_duplicates(0), partial=False, sampled=True)

    assert failed.status == "failed"
    assert "in the sample" in str(failed.message)
    assert failed.sampled is True
    assert (skipped.status, skipped.skipped_reason) == ("skipped", WHOLE_TABLE_REASON)


# --- rowCount ---------------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("operator", "threshold"),
    [
        ("mustBe", _ROWS),
        ("mustNotBe", 0),
        ("mustBeGreaterThan", 0),
        ("mustBeGreaterOrEqualTo", 1),
        ("mustBeLessThan", 1),
        ("mustBeLessOrEqualTo", 100),
        ("mustBeBetween", [1, 100]),
        ("mustNotBeBetween", [0, 1]),
    ],
)
def test_row_count_is_always_skipped_on_a_partial_window(operator: str, threshold: Any) -> None:
    rule = {"metric": "rowCount", operator: threshold}

    partial = _object_quality(rule, partial=True)
    sampled = _object_quality(rule, partial=True, sampled=True)
    full = _object_quality(rule, partial=False)

    assert (partial.status, partial.skipped_reason) == ("skipped", WHOLE_TABLE_REASON)
    assert (sampled.status, sampled.skipped_reason) == ("skipped", _SAMPLE_REASON)
    assert full.status in {"passed", "failed"}


def test_a_hand_built_row_count_is_skipped_on_a_partial_window_too() -> None:
    spec = RowCount(
        check_id="r", category="quality", rule="quality", operator="mustBe", threshold=1
    )

    result = evaluate_quality(spec, [], rows=1, partial=True)

    assert (result.passed, result.skipped_reason) == (None, WHOLE_TABLE_REASON)


# --- value-level metrics and row checks keep evaluating --------------------------------------


def test_value_level_metrics_and_row_checks_still_pass_on_a_window() -> None:
    table = pa.table({"x": pa.array([1, 2, None, 4], pa.int64())})
    schema = {
        "properties": [
            prop(
                "x",
                "integer",
                logicalTypeOptions={"minimum": 0},
                quality=[{"type": "library", "metric": "nullValues", "mustBeLessThan": 2}],
            )
        ]
    }

    outcomes = _outcomes(schema, table, partial=True)

    by_rule = {o.rule: o.status for o in outcomes.values()}
    assert by_rule["quality"] == "passed"
    assert by_rule["range"] == "passed"
    assert by_rule["type"] == "passed"


# --- the invariant over the whole matrix ------------------------------------------------------


_WHOLE_TABLE_SCHEMA = {
    "properties": [
        prop(
            "id",
            "integer",
            primaryKey=True,
            unique=True,
            quality=[
                {"type": "library", "metric": "duplicateValues", op: threshold}
                for op, threshold in (
                    ("mustBe", 0),
                    ("mustBeLessThan", 5),
                    ("mustBeGreaterThan", 0),
                    ("mustBeBetween", [0, 5]),
                )
            ],
        )
    ],
    "quality": [{"type": "library", "metric": "rowCount", "mustBeGreaterThan": 0}],
}


@pytest.mark.parametrize("sampled", [False, True], ids=["first-n", "random"])
@pytest.mark.parametrize("ids", [[1, 2, 3, 4], [1, 1, 2, 2], [1, None, 3, 4]])
def test_no_whole_table_check_ever_passes_on_a_partial_window(
    ids: list[int | None], sampled: bool
) -> None:
    table = pa.table({"id": pa.array(ids, pa.int64())})

    outcomes = _outcomes(_WHOLE_TABLE_SCHEMA, table, partial=True, sampled=sampled)

    whole_table = [o for o in outcomes.values() if o.rule in {"unique", "primary_key", "quality"}]
    assert len(whole_table) == 7
    assert all(o.status in {"failed", "skipped"} for o in whole_table)


def test_window_verdict_fails_only_a_proven_violation() -> None:
    assert window_verdict(True, "values repeat", "in the first 3 rows") == (
        "values repeat in the first 3 rows"
    )
    assert window_verdict(True, None, "in the sample") == "violation found in the sample"
    assert window_verdict(False, "values repeat", "in the sample") is None
