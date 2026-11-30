"""The import fence bites: a planted forbidden import fails lint-imports."""

from __future__ import annotations

import os
import subprocess
import sys
import tomllib
from pathlib import Path
from typing import Any

import pytest

PROJECT = Path(__file__).resolve().parents[2]
CONTRACT_NAME = "contractum imports no server code"


def _lint(cwd: Path, pythonpath: str) -> subprocess.CompletedProcess[str]:
    env = {**os.environ, "PYTHONPATH": pythonpath}
    return subprocess.run(
        # No config argument: lint-imports reads pyproject.toml from the working directory.
        [str(Path(sys.executable).parent / "lint-imports")],
        cwd=cwd,
        env=env,
        capture_output=True,
        text=True,
        check=False,
    )


def _synthetic_tree(root: Path, forbidden: list[str], body: str) -> Path:
    package = root / "contractum"
    package.mkdir()
    (package / "__init__.py").write_text(body)
    lines = [
        "[tool.importlinter]",
        'root_packages = ["contractum"]',
        "include_external_packages = true",
        "",
        "[[tool.importlinter.contracts]]",
        f'name = "{CONTRACT_NAME}"',
        'type = "forbidden"',
        'source_modules = ["contractum"]',
        "forbidden_modules = [" + ", ".join(f'"{m}"' for m in forbidden) + "]",
    ]
    config = root / "pyproject.toml"
    config.write_text("\n".join(lines) + "\n")
    return config


def _real_forbidden() -> list[str]:
    config = tomllib.loads((PROJECT / "pyproject.toml").read_text())
    contract = config["tool"]["importlinter"]["contracts"][0]
    assert contract["name"] == CONTRACT_NAME
    return list(contract["forbidden_modules"])


def test_the_real_tree_passes() -> None:
    done = _lint(PROJECT, str(PROJECT / "src"))
    assert done.returncode == 0, done.stdout + done.stderr
    assert CONTRACT_NAME in done.stdout


def test_a_planted_server_import_fails(tmp_path: Path) -> None:
    _synthetic_tree(tmp_path, _real_forbidden(), "import fastapi\n")
    done = _lint(tmp_path, str(tmp_path))
    assert done.returncode != 0
    assert CONTRACT_NAME in done.stdout


def test_the_planted_import_passes_when_the_forbidden_list_is_empty(tmp_path: Path) -> None:
    _synthetic_tree(tmp_path, [], "import fastapi\n")
    done = _lint(tmp_path, str(tmp_path))
    assert done.returncode == 0, done.stdout + done.stderr


ENGINE_PURE = "engine, odcs and report stay pure"
LIVE_LAYERS = "live sources stay out of the CLI and network layers"
DRIVER_FENCE = "database drivers only in their adapter"


def _real_contract(name: str) -> dict[str, Any]:
    config = tomllib.loads((PROJECT / "pyproject.toml").read_text())
    (contract,) = (c for c in config["tool"]["importlinter"]["contracts"] if c["name"] == name)
    return dict(contract)


def _toml_value(value: object) -> str:
    if isinstance(value, list):
        return "[" + ", ".join(_toml_value(item) for item in value) + "]"
    assert isinstance(value, str)
    return '"' + value + '"'


# Every adapter imports its own drivers (each ignore_imports line must match an import).
_ADAPTERS = {
    "contractum.sources.live.postgres": "import psycopg\n",
    "contractum.sources.live.sqlserver": "import mssql_python\nimport azure.identity\n",
    "contractum.sources.live.snowflake": "import snowflake.connector\n",
    "contractum.sources.live.databricks": "import databricks.sql\nimport databricks.sdk.core\n",
    "contractum.sources.live.databricks_spark": "import pyspark.sql\n",
}


def _tree_with_contract(root: Path, name: str, modules: dict[str, str]) -> None:
    """Write ``modules`` (dotted name -> source) and the real contract ``name`` under ``root``.

    Every internal module the contract names exists (lint-imports refuses a missing one), empty
    unless ``modules`` gives it a body.
    """
    contract = _real_contract(name)
    named = [*contract["source_modules"], *contract["forbidden_modules"]]
    internal = {module: "" for module in named if module.startswith("contractum")}
    for dotted, body in {**internal, **modules}.items():
        parts = dotted.split(".")
        package = root.joinpath(*parts)
        package.mkdir(parents=True, exist_ok=True)
        for depth in range(1, len(parts)):
            init = root.joinpath(*parts[:depth]) / "__init__.py"
            if not init.exists():
                init.write_text("")
        (package / "__init__.py").write_text(body)
    lines = [
        "[tool.importlinter]",
        'root_packages = ["contractum"]',
        "include_external_packages = true",
        "",
        "[[tool.importlinter.contracts]]",
    ]
    lines += [f"{key} = {_toml_value(value)}" for key, value in contract.items()]
    (root / "pyproject.toml").write_text("\n".join(lines) + "\n")


@pytest.mark.parametrize(
    ("name", "modules"),
    [
        (ENGINE_PURE, {"contractum.engine": "import contractum.sources.live\n"}),
        (ENGINE_PURE, {"contractum.report": "import psycopg\n"}),
        (LIVE_LAYERS, {"contractum.sources.live": "import click\n"}),
        (DRIVER_FENCE, {**_ADAPTERS, "contractum.cli": "import psycopg\n"}),
        (
            DRIVER_FENCE,
            {
                **_ADAPTERS,
                "contractum.sources.live.postgres": "import psycopg\nimport mssql_python\n",
            },
        ),
        (DRIVER_FENCE, {**_ADAPTERS, "contractum.sources": "import azure.identity\n"}),
        (
            DRIVER_FENCE,
            {**_ADAPTERS, "contractum.sources.live.sqlbase": "import snowflake.connector\n"},
        ),
        (
            DRIVER_FENCE,
            {
                **_ADAPTERS,
                "contractum.sources.live.databricks": "import databricks.sql\nimport pyspark\n",
            },
        ),
    ],
    ids=[
        "engine-imports-live",
        "report-imports-driver",
        "live-imports-click",
        "cli-imports-driver",
        "adapter-imports-another-driver",
        "sources-imports-azure",
        "shared-code-imports-snowflake",
        "connector-adapter-imports-pyspark",
    ],
)
def test_a_planted_live_violation_fails(tmp_path: Path, name: str, modules: dict[str, str]) -> None:
    _tree_with_contract(tmp_path, name, modules)
    done = _lint(tmp_path, str(tmp_path))
    assert done.returncode != 0, done.stdout + done.stderr
    assert f"{name} BROKEN" in done.stdout


@pytest.mark.parametrize(
    ("name", "modules"),
    [
        (ENGINE_PURE, {"contractum.engine": "import pyarrow\n"}),
        (LIVE_LAYERS, {"contractum.sources.live": "import pyarrow\n"}),
        (DRIVER_FENCE, _ADAPTERS),
    ],
    ids=["engine-pure", "live-without-cli", "driver-in-its-adapter"],
)
def test_the_same_tree_without_the_violation_passes(
    tmp_path: Path, name: str, modules: dict[str, str]
) -> None:
    _tree_with_contract(tmp_path, name, modules)
    done = _lint(tmp_path, str(tmp_path))
    assert done.returncode == 0, done.stdout + done.stderr
    assert f"{name} KEPT" in done.stdout


def test_the_real_tree_keeps_the_live_contracts() -> None:
    done = _lint(PROJECT, str(PROJECT / "src"))
    assert done.returncode == 0, done.stdout + done.stderr
    for name in (ENGINE_PURE, LIVE_LAYERS, DRIVER_FENCE):
        assert f"{name} KEPT" in done.stdout
