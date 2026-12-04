"""The Helm values ``contracts.glossaryDetect.*`` reach the contracts pod, and only it.

``enabled`` becomes ``DC_GLOSSARY_DETECT_ENABLED`` and ``intervalSeconds`` becomes
``DC_GLOSSARY_DETECT_INTERVAL_S`` (quoted strings, as every env value of the chart).
"""

from __future__ import annotations

import shutil
import subprocess
from pathlib import Path
from typing import Any

import pytest
import yaml

pytestmark = [
    pytest.mark.unit,
    pytest.mark.skipif(shutil.which("helm") is None, reason="helm is not installed"),
]

CHART = Path(__file__).resolve().parents[2] / "deploy" / "helm" / "contractum"
NAMES = ("DC_GLOSSARY_DETECT_ENABLED", "DC_GLOSSARY_DETECT_INTERVAL_S")


def _render(*sets: str) -> list[dict[str, Any]]:
    args = ["helm", "template", "dc", str(CHART)]
    for value in sets:
        args += ["--set", value]
    out = subprocess.run(args, check=True, capture_output=True, text=True).stdout  # noqa: S603
    return [doc for doc in yaml.safe_load_all(out) if isinstance(doc, dict)]


def _envs(*sets: str) -> dict[str, dict[str, str]]:
    """Deployment name to the env of its containers."""
    envs: dict[str, dict[str, str]] = {}
    for doc in _render(*sets):
        if doc.get("kind") != "Deployment":
            continue
        env: dict[str, str] = {}
        for container in doc["spec"]["template"]["spec"]["containers"]:
            env.update({e["name"]: e.get("value", "") for e in container.get("env", [])})
        envs[doc["metadata"]["name"]] = env
    return envs


def test_the_defaults_reach_the_contracts_container_only() -> None:
    envs = _envs()
    assert envs["contracts"]["DC_GLOSSARY_DETECT_ENABLED"] == "true"
    assert envs["contracts"]["DC_GLOSSARY_DETECT_INTERVAL_S"] == "900"
    for name, env in envs.items():
        if name != "contracts":
            assert not set(NAMES) & set(env), name


def test_an_override_reaches_the_contracts_container() -> None:
    env = _envs(
        "contracts.glossaryDetect.enabled=false", "contracts.glossaryDetect.intervalSeconds=60"
    )["contracts"]
    assert env["DC_GLOSSARY_DETECT_ENABLED"] == "false"
    assert env["DC_GLOSSARY_DETECT_INTERVAL_S"] == "60"
