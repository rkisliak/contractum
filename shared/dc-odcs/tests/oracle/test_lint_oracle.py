"""Opt-in proof that contracts with bound columns pass Data Contract CLI lint (dev-only oracle).

Run it by hand: ``uv run pytest -m oracle shared/dc-odcs/tests/oracle/test_lint_oracle.py`` (needs
``uv`` and network access to PyPI). It carries only the ``oracle`` marker, so ``pytest -m unit``,
``-m integration`` and ``scripts/ci.sh`` never select it, and the default ``addopts`` deselect it.
datacontract-cli is fetched into a throwaway environment (``uv run --no-project --with``) pinned
to one version; it is never a workspace dependency and never appears in ``uv.lock`` (D-143).

The fixtures carry the columns the contract field picker writes
(``tests/golden/picker_columns.json``) at the top level, inside an object and inside array items,
for ODCS 3.1.0 and 3.2.0. Their glossary links point at ``contractum.example.invalid``, which never
resolves: if the CLI fetched a glossary link, the run would fail. Every check must pass; a failing
or warning check is fixed in the fixture or in the picker mapping, never allow-listed.
"""

from __future__ import annotations

import json
import shutil
import subprocess
from pathlib import Path
from typing import Any

import pytest

pytestmark = pytest.mark.oracle

HERE = Path(__file__).resolve().parent
FIXTURES = [
    HERE.parent / "fixtures" / "bound-v3.1.0.json",
    HERE.parent / "fixtures" / "bound-v3.2.0.yaml",
]
LINT_ORACLE_VERSION = "1.2.11"
TIMEOUT_SECONDS = 600
BAD_RESULTS = {"failed", "error", "warning"}


def run_lint_oracle() -> dict[str, Any]:
    if shutil.which("uv") is None:
        pytest.skip("uv is not on PATH")
    command = [
        "uv",
        "run",
        "--no-project",
        "--with",
        f"datacontract-cli=={LINT_ORACLE_VERSION}",
        "python",
        "-I",
        str(HERE / "run_lint_oracle.py"),
        *(str(path) for path in FIXTURES),
    ]
    done = subprocess.run(  # noqa: S603 - fixed argv, a developer-run opt-in tool
        command, capture_output=True, text=True, timeout=TIMEOUT_SECONDS, check=False
    )
    assert done.returncode == 0, done.stderr[-2000:]
    loaded = json.loads(done.stdout)
    assert isinstance(loaded, dict)
    return loaded


def test_bound_contracts_pass_datacontract_cli_lint() -> None:
    results = run_lint_oracle()
    assert set(results) == {path.name for path in FIXTURES}
    for name, result in results.items():
        assert result["result"] == "passed", (name, result)
        assert result["checks"], (name, "the CLI reported no check")
        bad = [check for check in result["checks"] if check["result"] in BAD_RESULTS]
        assert not bad, (name, bad)
