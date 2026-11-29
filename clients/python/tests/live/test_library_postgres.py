"""The library and the pytest plugin on a real PostgreSQL 18 table run the checks the CLI runs.

``contractum.connect`` plus ``run_test`` (or ``ContractVersion.test``) must give the report that
``contractum test --source ... --json -`` prints, apart from the start time and the duration; the
``contractum_source`` fixture and ``assert_conforms`` must pass the conforming table and fail the
one with a planted violation. The ``postgres`` container fixture is in ``tests/live/conftest.py``.
"""

from __future__ import annotations

import hashlib
import json
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest
import yaml
from support.auth import run_main
from support.drivers import require_driver

import contractum
from contractum import TestOptions, run_test
from contractum.contracts import ContractVersion
from contractum.report.json_out import report_to_json

require_driver("psycopg")

_VOLATILE = ("started_at", "duration_ms")
_WRONG_PASSWORD = "CANARY-wrong-password-41c9"


def _document() -> dict[str, Any]:
    return {
        "apiVersion": "v3.2.0",
        "kind": "DataContract",
        "id": "payments.orders",
        "name": "Orders",
        "version": "1.0.0",
        "status": "active",
        "schema": [
            {
                "name": "orders",
                "physicalName": "orders",
                "logicalType": "object",
                "properties": [
                    {"name": "id", "logicalType": "integer", "required": True, "unique": True},
                    {
                        "name": "amount",
                        "logicalType": "number",
                        "required": True,
                        "logicalTypeOptions": {"minimum": 0},
                    },
                    {
                        "name": "status",
                        "logicalType": "string",
                        "required": True,
                        "enum": [{"value": "new"}, {"value": "paid"}],
                    },
                    {"name": "created_at", "logicalType": "timestamp"},
                ],
            }
        ],
    }


@pytest.fixture
def contract(tmp_path: Path) -> Path:
    path = tmp_path / "orders.yaml"
    path.write_text(yaml.safe_dump(_document()), encoding="utf-8")
    return path


@pytest.fixture
def url(postgres: dict[str, Any], monkeypatch: pytest.MonkeyPatch) -> str:
    """The container as a source URL; the password is in the environment, never in the URL."""
    monkeypatch.setenv("CONTRACTUM_SOURCE_PASSWORD", postgres["password"])
    return f"postgresql://postgres@{postgres['host']}:{postgres['port']}/postgres"


def _stable(report_json: str) -> dict[str, Any]:
    report: dict[str, Any] = json.loads(report_json)
    for key in _VOLATILE:
        report.pop(key, None)
    return report


def _cli_report(
    url: str,
    table: str,
    contract: Path,
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
) -> tuple[int, dict[str, Any]]:
    outcome = run_main(
        [
            "test",
            "--source",
            url,
            "--table",
            table,
            "--contract-file",
            str(contract),
            "--json",
            "-",
        ],
        capsys=capsys,
        monkeypatch=monkeypatch,
    )
    return outcome.code, _stable(outcome.stdout)


@pytest.mark.parametrize(("table", "code"), [("public.orders", 0), ("public.orders_bad", 1)])
def test_run_test_on_a_connected_source_equals_the_cli_json_report(
    url: str,
    contract: Path,
    table: str,
    code: int,
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    cli_code, cli = _cli_report(url, table, contract, capsys, monkeypatch)

    with contractum.connect(url) as live:
        report = run_test(contract, live, options=TestOptions(table=table))

    assert cli_code == code
    assert report.exit_code() == code
    assert _stable(report_to_json(report)) == cli
    assert cli["dataset"]["source"]["object"] == table
    assert cli["dataset"]["rows_tested"] == (3 if code == 0 else 4)


def test_contract_version_test_runs_the_same_checks_on_a_live_source(
    url: str, contract: Path
) -> None:
    content = contract.read_bytes()
    version = ContractVersion(
        contract_id=None,
        odcs_id="payments.orders",
        name="Orders",
        semver="1.0.0",
        status="latest",
        media_type="application/yaml",
        content=content,
        content_sha256=hashlib.sha256(content).hexdigest(),
        etag=None,
    )

    with contractum.connect(url) as live:
        from_version = version.test(live, table="public.orders_bad", limit=100)
        from_file = run_test(
            contract, live, options=TestOptions(table="public.orders_bad", limit=100)
        )

    assert from_version.exit_code() == 1
    assert from_version.checks == from_file.checks
    assert from_version.dataset == from_file.dataset
    assert from_version.contract.source == "server"


def test_the_pytest_plugin_tests_live_tables_through_one_connection(
    url: str, contract: Path, pytester: pytest.Pytester
) -> None:
    pytester.makepyfile(
        f"""
        import pytest
        from contractum import assert_conforms

        URL = {url!r}
        CONTRACT = {str(contract)!r}

        def test_conforming(contractum_source):
            report = assert_conforms(contractum_source(URL), CONTRACT, table="public.orders")
            assert report.dataset.rows_tested == 3

        def test_violation(contractum_source):
            assert_conforms(contractum_source(URL), CONTRACT, table="public.orders_bad")

        def test_same_connection(contractum_source):
            assert contractum_source(URL) is contractum_source(URL)
        """
    )

    result = pytester.runpytest()

    result.assert_outcomes(passed=2, failed=1)
    result.stdout.fnmatch_lines(
        [
            "*AssertionError: contract payments.orders@1.0.0 object orders*",
            "*all 4 rows of the table*",
            "*failed orders.amount.*",
        ]
    )


def test_a_wrong_password_fails_the_fixture_with_the_hint_and_no_secret(
    url: str,
    pytester: pytest.Pytester,
    monkeypatch: pytest.MonkeyPatch,
    assert_no_secret: Callable[..., None],
) -> None:
    monkeypatch.setenv("CONTRACTUM_SOURCE_PASSWORD", _WRONG_PASSWORD)
    pytester.makepyfile(
        f"""
        def test_first(contractum_source):
            contractum_source({url!r})

        def test_second(contractum_source):
            contractum_source({url!r})
        """
    )

    result = pytester.runpytest()

    result.assert_outcomes(failed=2)
    result.stdout.fnmatch_lines(
        ["*contractum: cannot connect to source: cannot sign in to PostgreSQL*CONTRACTUM_SOURCE*"]
    )
    output = result.stdout.str() + result.stderr.str()
    assert "Traceback" not in output
    assert_no_secret(output, _WRONG_PASSWORD)
