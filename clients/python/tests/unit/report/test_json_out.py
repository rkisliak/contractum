"""The JSON report and the committed schema that pins it."""

from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path

import pyarrow.parquet as pq
import pytest
from support.datasets import arrow_table, orders_rows
from support.odcs import contract_doc
from support.reports import all_statuses, check, live_report, make_report, schema_errors

from contractum.report import json_out
from contractum.report.model import Report
from contractum.testing import run_test


def _committed() -> dict[str, object]:
    loaded: dict[str, object] = json.loads(json_out.SCHEMA_PATH.read_text(encoding="utf-8"))
    return loaded


def test_report_json_round_trips_through_the_model() -> None:
    report = all_statuses()

    parsed = Report.model_validate_json(json_out.report_to_json(report))

    assert parsed == report
    assert json_out.report_to_json(report).endswith("}\n")


def test_json_of_a_real_run_validates_against_the_committed_schema(tmp_path: Path) -> None:
    path = tmp_path / "bad.parquet"
    pq.write_table(arrow_table(orders_rows(good=False)), path)
    report = run_test(contract_doc(), path)

    document = json.loads(json_out.report_to_json(report))

    assert report.summary.failed > 0
    assert schema_errors(document, _committed()) == []  # type: ignore[arg-type]
    assert document["schema_version"] == "2"


def test_the_schema_checker_rejects_a_document_that_breaks_the_schema() -> None:
    document = json.loads(json_out.report_to_json(all_statuses()))
    document["checks"][0]["status"] = "great"
    document["surprise"] = 1

    problems = schema_errors(document, _committed())  # type: ignore[arg-type]

    assert any("great" in problem for problem in problems)
    assert "unexpected surprise" in problems


def test_the_committed_schema_matches_the_model() -> None:
    assert json_out.SCHEMA_PATH.read_text(encoding="utf-8") == json_out.schema_text()
    assert json_out.schema_text().endswith("}\n")
    assert json_out.report_json_schema()["title"] == "Report"


def test_check_schema_passes_for_the_committed_file() -> None:
    assert json_out.main(["--check-schema"]) == 0


def test_check_schema_fails_and_names_the_fix_when_a_property_is_removed(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    schema = _committed()
    del schema["properties"]["duration_ms"]  # type: ignore[attr-defined]
    stale = tmp_path / "report.schema.json"
    stale.write_text(json_out.schema_text(schema), encoding="utf-8")  # type: ignore[arg-type]
    monkeypatch.setattr(json_out, "SCHEMA_PATH", stale)

    assert json_out.main(["--check-schema"]) == 1
    assert json_out.REGENERATE in capsys.readouterr().err

    assert json_out.main(["--write-schema"]) == 0
    assert json_out.main(["--check-schema"]) == 0
    assert stale.read_text(encoding="utf-8") == json_out.schema_text()


def test_check_schema_fails_when_the_file_is_missing(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(json_out, "SCHEMA_PATH", tmp_path / "absent.json")

    assert json_out.main(["--check-schema"]) == 1


def test_json_to_stdout_prints_only_the_json(capsys: pytest.CaptureFixture[str]) -> None:
    report = all_statuses()

    json_out.write_json(report, "-")

    assert capsys.readouterr().out == json_out.report_to_json(report)


def test_json_to_a_path_writes_the_file(tmp_path: Path) -> None:
    target = tmp_path / "report.json"

    json_out.write_json(all_statuses(), target)

    assert Report.model_validate_json(target.read_text(encoding="utf-8")) == all_statuses()


def test_the_module_runs_as_a_script() -> None:
    done = subprocess.run(  # noqa: S603
        [sys.executable, "-m", "contractum.report.json_out", "--check-schema"],
        capture_output=True,
        text=True,
        check=False,
    )

    assert done.returncode == 0, done.stderr


_LOCAL_DATASET = {
    "kind": "parquet",
    "location": "orders.parquet",
    "rows_total": 4,
    "rows_tested": 4,
    "sampled": False,
    "limit": None,
    "schema_only": False,
}


def test_a_local_report_json_has_no_window_keys() -> None:
    body = json.loads(json_out.report_to_json(make_report(check("a", "passed"))))

    assert body["dataset"] == _LOCAL_DATASET
    assert list(body["dataset"]) == list(_LOCAL_DATASET)


def test_a_live_sample_report_carries_its_window_and_validates() -> None:
    report = live_report(check("a", "skipped", skipped_reason="whole-table"))

    body = json.loads(json_out.report_to_json(report))

    dataset = body["dataset"]
    assert body["schema_version"] == "2"
    assert dataset["sampling"] == "first-N (not random)"
    assert dataset["requested_limit"] == 10000
    assert dataset["stop_reason"] == "rows"
    assert dataset["partial"] is True
    assert dataset["whole_table_not_evaluated"] == 2
    assert dataset["source"] == {
        "kind": "postgres",
        "host": "db.example",
        "port": 5432,
        "database": "shop",
        "schema": "public",
        "object": "public.orders",
        "auth": "password",
        "tls": "verify-full",
    }
    assert schema_errors(body, _committed()) == []
    assert Report.model_validate(body) == report


def test_only_the_window_fields_that_are_set_appear() -> None:
    report = make_report(check("a", "passed"), partial=True, whole_table_not_evaluated=0)

    dataset = json.loads(json_out.report_to_json(report))["dataset"]

    assert dataset == {**_LOCAL_DATASET, "partial": True, "whole_table_not_evaluated": 0}


def test_the_schema_names_every_window_field_as_optional() -> None:
    defs = _committed()["$defs"]
    assert isinstance(defs, dict)
    dataset = defs["DatasetInfo"]
    window = {
        "sampling",
        "requested_limit",
        "stop_reason",
        "partial",
        "whole_table_not_evaluated",
        "source",
    }

    assert window <= set(dataset["properties"])
    assert window.isdisjoint(dataset.get("required", []))
    assert "schema" in defs["SourceInfo"]["properties"]


def test_columns_from_is_dumped_only_when_set() -> None:
    from support.reports import live_source

    assert "columns_from" not in live_source().model_dump(mode="json")
    named = live_source(columns_from="DESCRIBE TABLE EXTENDED AS JSON").model_dump(mode="json")
    assert named["columns_from"] == "DESCRIBE TABLE EXTENDED AS JSON"
    assert "columns_from" not in json_out.report_json_schema()["$defs"]["SourceInfo"].get(
        "required", []
    )


def test_a_report_with_meanings_validates_and_unknown_keys_are_rejected() -> None:
    from support.reports import bound_report, meaning

    report = bound_report(meaning("id"), meaning("amount", available=False))
    document = json.loads(json_out.report_to_json(report))
    assert document["meanings"][0] == {
        "pointer": "/schema/0/properties/id",
        "column": "id",
        "term_id": "0198aaaa-bbbb-7ccc-8ddd-eeeeeeeeeeee",
        "major": 1,
        "version": "1.2",
        "state": "approved",
        "available": True,
        "name": "Customer ID",
        "meaning": "Who placed the order.",
        "classification": "internal",
    }
    assert schema_errors(document, _committed()) == []  # type: ignore[arg-type]
    document["meanings"][0]["surprise"] = 1
    problems = schema_errors(document, _committed())  # type: ignore[arg-type]
    assert any("unexpected surprise" in problem for problem in problems)
    assert Report.model_validate_json(json_out.report_to_json(report)) == report


def test_meanings_never_change_the_verdict_or_the_exit_code() -> None:
    from support.reports import bound_report, meaning

    plain = all_statuses()
    for meanings in ((meaning("id"),), (meaning("id", available=False),), ()):
        report = bound_report(*meanings)
        assert report.summary == plain.summary
        assert report.exit_code() == plain.exit_code()
        assert report.exit_code(strict=True) == plain.exit_code(strict=True)
