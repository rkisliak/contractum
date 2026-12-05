"""``contractum catalog export``: the file it writes, its exit codes, and nothing leaked."""

from __future__ import annotations

import json
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest
from support.auth import Outcome, run_main
from support.live_catalog import FakeCatalogAdapter

from contractum.sources import live
from contractum.sources.live import LiveSource
from contractum.sources.live.sqlbase import SqlSource

URL = "postgresql://reader@db.example:5432/shop"


@pytest.fixture
def export(
    capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> Callable[..., tuple[Outcome, FakeCatalogAdapter]]:
    """Run ``contractum catalog export URL ...`` over ``adapter`` (a fake catalog)."""

    def run(*argv: str, adapter: FakeCatalogAdapter | None = None) -> tuple[Outcome, Any]:
        fake = adapter or FakeCatalogAdapter()

        def connect(source: str) -> LiveSource:
            return SqlSource(fake)

        monkeypatch.setattr(live, "connect", connect)
        argv_full = ["catalog", "export", URL, *argv]
        return run_main(argv_full, capsys=capsys, monkeypatch=monkeypatch), fake

    return run


def test_the_export_writes_the_catalog_and_prints_counts_and_the_path(
    export: Callable[..., tuple[Outcome, FakeCatalogAdapter]], tmp_path: Path
) -> None:
    path = tmp_path / "catalog.json"
    outcome, adapter = export("-o", str(path), "--schema", "sales", "--timeout", "30")

    assert outcome.code == 0, outcome.output
    assert outcome.stdout.strip() == str(path)
    assert "exported 3 columns of 2 tables" in outcome.stderr
    document = json.loads(path.read_text(encoding="utf-8"))
    assert document["format"] == "contractum-catalog"
    assert document["source"] == {"adapter": "postgres"}
    assert [t["name"] for t in document["tables"]] == ["orders", "customers"]
    assert adapter.calls == ["connect", "limit 30", "catalog sales", "close"]
    text = path.read_text(encoding="utf-8")
    assert "db.example" not in text
    assert "shop" not in text
    assert "reader" not in text


def test_an_existing_file_is_kept_without_force_and_nothing_is_read(
    export: Callable[..., tuple[Outcome, FakeCatalogAdapter]], tmp_path: Path
) -> None:
    path = tmp_path / "catalog.json"
    path.write_text("keep me", encoding="utf-8")
    outcome, adapter = export("-o", str(path))

    assert outcome.code == 2
    assert "already exists" in outcome.stderr
    assert "--force" in outcome.stderr
    assert path.read_text(encoding="utf-8") == "keep me"
    assert adapter.calls == []


def test_force_replaces_an_existing_file(
    export: Callable[..., tuple[Outcome, FakeCatalogAdapter]], tmp_path: Path
) -> None:
    path = tmp_path / "catalog.json"
    path.write_text("old", encoding="utf-8")
    outcome, _ = export("-o", str(path), "--force")

    assert outcome.code == 0, outcome.output
    assert json.loads(path.read_text(encoding="utf-8"))["version"] == 1


@pytest.mark.parametrize(
    "argv",
    [("--timeout", "0"), ("--timeout", "601"), ("--max-columns", "0")],
)
def test_a_bad_option_exits_2_before_connecting(
    export: Callable[..., tuple[Outcome, FakeCatalogAdapter]], tmp_path: Path, argv: tuple[str, ...]
) -> None:
    outcome, adapter = export("-o", str(tmp_path / "c.json"), *argv)
    assert outcome.code == 2
    assert adapter.calls == []
    assert not (tmp_path / "c.json").exists()


def test_the_output_option_is_required(
    export: Callable[..., tuple[Outcome, FakeCatalogAdapter]],
) -> None:
    outcome, adapter = export()
    assert outcome.code == 2
    assert adapter.calls == []


def test_too_many_columns_exit_2_and_write_no_file(
    export: Callable[..., tuple[Outcome, FakeCatalogAdapter]], tmp_path: Path
) -> None:
    path = tmp_path / "catalog.json"
    outcome, _ = export("-o", str(path), "--max-columns", "2")

    assert outcome.code == 2
    assert "more than 2 columns" in outcome.stderr
    assert not path.exists()


def test_a_failure_exits_2_with_no_secret_anywhere(
    export: Callable[..., tuple[Outcome, FakeCatalogAdapter]],
    tmp_path: Path,
    canary_token: str,
    assert_no_secret: Callable[..., None],
) -> None:
    path = tmp_path / "catalog.json"
    adapter = FakeCatalogAdapter(
        error=RuntimeError(f"permission denied, password={canary_token}"), secret=canary_token
    )
    outcome, _ = export("-o", str(path), adapter=adapter)

    assert outcome.code == 2
    assert "refused a catalog or sample read" in outcome.stderr
    assert_no_secret(outcome.output, canary_token)
    assert not path.exists()


def test_a_source_without_a_catalog_read_exits_2(
    capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    class _Plain:
        def __enter__(self) -> _Plain:
            return self

        def __exit__(self, *args: object) -> None:
            return None

    monkeypatch.setattr(live, "connect", lambda source: _Plain())
    argv = ["catalog", "export", URL, "-o", str(tmp_path / "c.json")]
    outcome = run_main(argv, capsys=capsys, monkeypatch=monkeypatch)
    assert outcome.code == 2
    assert "cannot export its catalog" in outcome.stderr
