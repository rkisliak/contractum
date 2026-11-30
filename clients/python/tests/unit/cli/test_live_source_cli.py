"""``contractum test`` with ``--source``: DATA or --source, never both, and no secret in the URL."""

from __future__ import annotations

from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest
import yaml
from support.auth import Outcome, run_main
from support.odcs import contract_doc


def _run(
    argv: list[str], capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> Outcome:
    return run_main(["test", *argv], capsys=capsys, monkeypatch=monkeypatch)


@pytest.fixture
def contract_file(tmp_path: Path) -> Path:
    path = tmp_path / "orders.yaml"
    path.write_text(yaml.safe_dump(contract_doc()), encoding="utf-8")
    return path


@pytest.fixture
def no_connect(monkeypatch: pytest.MonkeyPatch) -> None:
    """Fail the test if any live connector is opened."""
    from contractum.sources.live import postgres

    def refuse(*args: Any, **kwargs: Any) -> None:
        raise AssertionError("a connection was opened")

    monkeypatch.setattr(postgres.PostgresSource, "__init__", refuse)


@pytest.mark.parametrize(
    "argv",
    [
        ["data.parquet", "--source", "postgresql://u@db.example:5432/shop"],
        [],
    ],
    ids=["both", "neither"],
)
@pytest.mark.usefixtures("no_connect")
def test_data_and_source_are_mutually_exclusive_and_one_is_required(
    argv: list[str],
    contract_file: Path,
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    outcome = _run([*argv, "--contract-file", str(contract_file)], capsys, monkeypatch)

    assert outcome.code == 2
    assert "give either DATA or --source, not both" in outcome.output


def test_table_without_source_is_a_usage_error(
    contract_file: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    outcome = _run(
        ["data.parquet", "--table", "orders", "--contract-file", str(contract_file)],
        capsys,
        monkeypatch,
    )

    assert outcome.code == 2
    assert "--table needs --source" in outcome.output


@pytest.mark.parametrize(
    "url",
    [
        "postgresql://u:{secret}@db.example:5432/shop",
        "postgresql://u@db.example:5432/shop?password={secret}",
    ],
    ids=["userinfo", "query"],
)
@pytest.mark.usefixtures("no_connect")
def test_a_password_in_the_url_is_refused_before_any_connection(
    url: str,
    contract_file: Path,
    canary_token: str,
    assert_no_secret: Callable[..., None],
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    outcome = _run(
        ["--source", url.format(secret=canary_token), "--contract-file", str(contract_file)],
        capsys,
        monkeypatch,
    )

    assert outcome.code == 2
    assert "CONTRACTUM_SOURCE_PASSWORD" in outcome.output
    assert_no_secret(outcome.output, canary_token)


def test_help_lists_the_live_options(
    capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    outcome = run_main(["test", "--help"], capsys=capsys, monkeypatch=monkeypatch)

    assert outcome.code == 0
    assert "--source URL|PROFILE" in outcome.stdout
    assert "--table NAME" in outcome.stdout


def test_compare_has_no_source_option(
    capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    outcome = run_main(["compare", "--help"], capsys=capsys, monkeypatch=monkeypatch)

    assert outcome.code == 0
    assert "--source" not in outcome.stdout


@pytest.mark.usefixtures("no_connect")
def test_sample_with_a_live_source_is_a_usage_error_before_any_connection(
    contract_file: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    outcome = _run(
        [
            "--source",
            "postgresql://u@db.example:5432/shop",
            "--sample",
            "0.5",
            "--contract-file",
            str(contract_file),
        ],
        capsys,
        monkeypatch,
    )

    assert outcome.code == 2
    assert "random sampling (--sample) is not available for live sources" in outcome.output


@pytest.mark.parametrize(
    ("argv", "message"),
    [
        (["--source", "  "], "--source is empty"),
        (["--source", "not a profile"], "a database URL or a saved source profile name"),
        (["--source", "prod-pg"], "no saved source profile named 'prod-pg'"),
    ],
)
@pytest.mark.usefixtures("no_connect")
def test_a_bad_source_names_the_option_before_any_connection(
    argv: list[str],
    message: str,
    contract_file: Path,
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    outcome = _run([*argv, "--contract-file", str(contract_file)], capsys, monkeypatch)

    assert outcome.code == 2
    assert message in outcome.output


@pytest.mark.usefixtures("no_connect")
def test_a_secret_in_a_saved_profile_is_refused_before_any_connection(
    contract_file: Path,
    tmp_path: Path,
    canary_token: str,
    assert_no_secret: Callable[..., None],
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    (tmp_path / "config").write_text(
        f'[sources.prod-pg]\nkind = "postgres"\npassword = "{canary_token}"\n',
        encoding="utf-8",
    )
    outcome = _run(
        ["--source", "prod-pg", "--contract-file", str(contract_file)], capsys, monkeypatch
    )

    assert outcome.code == 2
    assert "CONTRACTUM_SOURCE_PROD_PG_PASSWORD" in outcome.output
    assert_no_secret(outcome.output, canary_token)


def test_a_saved_profile_name_opens_its_source(
    contract_file: Path,
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from contractum.errors import UsageError
    from contractum.sources.live import postgres

    seen: list[Any] = []

    def record(self: Any, spec: Any) -> None:
        seen.append(spec)
        raise UsageError("stopped after parsing")

    monkeypatch.setattr(postgres.PostgresSource, "__init__", record)
    (tmp_path / "config").write_text(
        '[sources.prod-pg]\nkind = "postgres"\nhost = "db.example"\ndatabase = "shop"\n',
        encoding="utf-8",
    )
    outcome = _run(
        ["--source", "prod-pg", "--contract-file", str(contract_file)], capsys, monkeypatch
    )

    assert outcome.code == 2
    assert "stopped after parsing" in outcome.output
    assert [(spec.host, spec.database, spec.profile) for spec in seen] == [
        ("db.example", "shop", "prod-pg")
    ]


def test_timeout_without_source_is_a_usage_error(
    contract_file: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    outcome = _run(
        ["data.parquet", "--timeout", "5", "--contract-file", str(contract_file)],
        capsys,
        monkeypatch,
    )

    assert outcome.code == 2
    assert "--timeout needs --source" in outcome.output


@pytest.mark.parametrize(
    ("argv", "option"),
    [
        (["--limit", "1000001"], "--limit"),
        (["--timeout", "0"], "--timeout"),
        (["--timeout", "601"], "--timeout"),
    ],
)
@pytest.mark.usefixtures("no_connect")
def test_a_live_bound_out_of_range_exits_2_before_any_connection(
    argv: list[str],
    option: str,
    contract_file: Path,
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    source = ["--source", "postgresql://u@db.example:5432/shop"]

    outcome = _run([*source, *argv, "--contract-file", str(contract_file)], capsys, monkeypatch)

    assert outcome.code == 2
    assert f"{option} for a live source must be a whole number from 1 to" in outcome.output


def test_help_names_the_live_defaults_and_ceilings(
    capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    outcome = run_main(["test", "--help"], capsys=capsys, monkeypatch=monkeypatch)
    text = " ".join(outcome.stdout.split())

    assert "--timeout SECONDS" in text
    assert "(default 60, at most 600; --source only)" in text
    assert "10,000 rows by default, at most 1,000,000" in text


@pytest.mark.parametrize(
    ("reason", "words"),
    [("bytes", "256 MiB limit"), ("timeout", "time limit")],
)
def test_a_read_cut_by_the_byte_cap_or_the_deadline_prints_one_warning(
    reason: str, words: str, capsys: pytest.CaptureFixture[str]
) -> None:
    from support.reports import live_report

    from contractum.cli.run import _warn_if_cut_short

    _warn_if_cut_short(live_report(stop_reason=reason, rows_tested=1234))

    err = capsys.readouterr().err
    assert err == (
        f"warning: the read stopped at the {words} after 1234 rows; "
        "the report covers only those rows\n"
    )


@pytest.mark.parametrize("reason", ["rows", None])
def test_a_read_cut_by_the_row_limit_or_complete_prints_no_warning(
    reason: str | None, capsys: pytest.CaptureFixture[str]
) -> None:
    from support.reports import live_report

    from contractum.cli.run import _warn_if_cut_short

    _warn_if_cut_short(live_report(stop_reason=reason))

    assert capsys.readouterr().err == ""
