"""Live-source extras: no driver in the base import, a hint without one, and the extras table.

A plain install imports no database driver and not sqlglot; a missing driver is a usage error that
names the extra to install; and ``live`` is exactly the four database extras, which all use the
same sqlglot range as ``sql`` while ``all`` stays without any driver.
"""

from __future__ import annotations

import importlib
import importlib.abc
import importlib.machinery
import re
import subprocess
import sys
import tomllib
from collections.abc import Sequence
from pathlib import Path
from types import ModuleType

import pytest
import yaml
from support.auth import run_main
from support.odcs import contract_doc

PROJECT = Path(__file__).resolve().parents[2]
LIVE_EXTRAS = ("postgres", "databricks", "snowflake", "sqlserver")
DRIVERS = ("psycopg", "mssql_python", "snowflake", "databricks", "pyspark", "azure", "sqlglot")
LIGHT_MODULES = (
    "contractum",
    "contractum.cli",
    "contractum.sources",
    "contractum.sources.live",
    "contractum.sources.live.spec",
    "contractum.sources.live.gate",
    "contractum.sources.live.typemap",
)


def _optional_dependencies() -> dict[str, list[str]]:
    project = tomllib.loads((PROJECT / "pyproject.toml").read_text(encoding="utf-8"))["project"]
    extras: dict[str, list[str]] = project["optional-dependencies"]
    return extras


def _locked_extras() -> dict[str, set[str]]:
    lock = tomllib.loads((PROJECT / "uv.lock").read_text(encoding="utf-8"))
    (package,) = (entry for entry in lock["package"] if entry["name"] == "contractum")
    return {
        extra: {entry["name"] for entry in entries}
        for extra, entries in package["optional-dependencies"].items()
    }


def _name(requirement: str) -> str:
    match = re.match(r"[A-Za-z0-9._-]+", requirement)
    assert match is not None, requirement
    return match.group(0).lower()


def _specifier(requirements: Sequence[str], name: str) -> str:
    (found,) = (item for item in requirements if _name(item) == name)
    return found[len(name) :]


def _self_extras(requirements: Sequence[str]) -> set[str]:
    (only,) = requirements
    match = re.fullmatch(r"contractum\[([a-z,]+)\]", only)
    assert match is not None, only
    return set(match.group(1).split(","))


def test_the_base_import_loads_no_driver_and_not_sqlglot() -> None:
    code = (
        "import importlib, sys\n"
        f"for name in {LIGHT_MODULES!r}:\n"
        "    importlib.import_module(name)\n"
        f"print(sorted(m for m in {DRIVERS!r} if m in sys.modules))\n"
    )
    out = subprocess.run(
        [sys.executable, "-c", code], capture_output=True, text=True, check=True
    ).stdout.strip()
    assert out == "[]"


class _Blocker(importlib.abc.MetaPathFinder):
    """A finder that makes one package (and its submodules) unimportable, like a missing extra."""

    def __init__(self, package: str) -> None:
        self.package = package

    def find_spec(
        self,
        fullname: str,
        path: Sequence[str] | None,
        target: ModuleType | None = None,
    ) -> importlib.machinery.ModuleSpec | None:
        if fullname == self.package or fullname.startswith(self.package + "."):
            raise ModuleNotFoundError(f"No module named {fullname!r}", name=fullname)
        return None


def _block(package: str, monkeypatch: pytest.MonkeyPatch) -> None:
    for name in [m for m in sys.modules if m == package or m.startswith(package + ".")]:
        monkeypatch.delitem(sys.modules, name)
    monkeypatch.setattr(sys, "meta_path", [_Blocker(package), *sys.meta_path])


def test_the_blocker_makes_the_package_unimportable(monkeypatch: pytest.MonkeyPatch) -> None:
    _block("psycopg", monkeypatch)

    for name in ("psycopg", "psycopg.sql"):
        with pytest.raises(ModuleNotFoundError):
            importlib.import_module(name)
    assert _Blocker("psycopg").find_spec("psycopg_pool", None) is None


def test_a_missing_postgres_driver_names_the_extra(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    contract = tmp_path / "orders.yaml"
    contract.write_text(yaml.safe_dump(contract_doc()), encoding="utf-8")
    _block("psycopg", monkeypatch)

    outcome = run_main(
        ["test", "--source", "postgresql://u@h/db", "--contract-file", str(contract)],
        capsys=capsys,
        monkeypatch=monkeypatch,
    )

    assert outcome.code == 2
    assert "needs the optional extra contractum[postgres]" in outcome.stderr
    assert 'uv tool install "contractum[postgres] @ $WHEEL"' in outcome.stderr
    assert "pip install 'contractum" not in outcome.stderr


def test_live_is_exactly_the_four_database_extras() -> None:
    extras = _optional_dependencies()

    assert _self_extras(extras["live"]) == set(LIVE_EXTRAS)


def test_all_is_unchanged_and_carries_no_driver() -> None:
    extras = _optional_dependencies()

    assert _self_extras(extras["all"]) == {"pandas", "polars", "delta", "sql"}


def test_every_live_extra_uses_the_sql_extra_sqlglot_range() -> None:
    extras = _optional_dependencies()
    expected = _specifier(extras["sql"], "sqlglot")

    for extra in LIVE_EXTRAS:
        assert _specifier(extras[extra], "sqlglot") == expected, extra


def test_the_lock_resolves_each_extra_and_live_as_their_union() -> None:
    locked = _locked_extras()

    union: set[str] = set()
    for extra in LIVE_EXTRAS:
        assert "sqlglot" in locked[extra], extra
        assert len(locked[extra]) > 1, extra
        union |= locked[extra]
    assert locked["live"] == union
    assert not locked["all"] & (union - {"sqlglot"})
