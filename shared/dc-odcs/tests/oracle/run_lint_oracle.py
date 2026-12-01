"""Run datacontract-cli's ``lint`` over contract files and print JSON (dev-only oracle).

Standalone script. It imports ``datacontract`` (datacontract-cli), which is NOT a workspace
dependency and never enters ``uv.lock`` (D-143): it is only ever run as

    uv run --no-project --with datacontract-cli==1.2.11 python -I \
        shared/dc-odcs/tests/oracle/run_lint_oracle.py \
        shared/dc-odcs/tests/fixtures/bound-v3.1.0.json \
        shared/dc-odcs/tests/fixtures/bound-v3.2.0.yaml

Output: ``{"<file name>": {"result": ..., "checks": [{"name", "result", "reason"}]}}``. A file the
CLI cannot process is reported as ``{"result": "error", "checks": [], "error": "..."}``.
"""

from __future__ import annotations

import json
import sys
from pathlib import Path
from typing import Any

from datacontract.data_contract import DataContract


def _value(value: Any) -> Any:
    """The plain value of an enum member (``ResultEnum.passed`` -> ``"passed"``)."""
    return getattr(value, "value", value)


def lint(path: Path) -> dict[str, Any]:
    run = DataContract(data_contract_file=str(path)).lint()
    return {
        "result": _value(run.result),
        "checks": [
            {"name": check.name, "result": _value(check.result), "reason": check.reason}
            for check in run.checks
        ],
    }


def main(paths: list[Path]) -> None:
    results: dict[str, Any] = {}
    for path in paths:
        try:
            results[path.name] = lint(path)
        except Exception as error:  # noqa: BLE001 - one bad file must not hide the others
            results[path.name] = {
                "result": "error",
                "checks": [],
                "error": f"{type(error).__name__}: {error}",
            }
    json.dump(results, sys.stdout, indent=1, sort_keys=True)


if __name__ == "__main__":
    main([Path(argument) for argument in sys.argv[1:]])
