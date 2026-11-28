"""The chart renders every mail setting and keeps the mail private key in the mail pod only.

``helm template`` runs without a cluster, so ``lookup`` returns nothing and the install-time key
guard stays inert; the tests prove the render path, the isolation of the mail Secret and that the
guard and its messages are present in the template. A real ``helm upgrade`` exercises the guard.
"""

from __future__ import annotations

import json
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
MAIL_SECRET_NAME = "dc-mail"  # the default Secret name
GRAPH_BASE = "https://graph.microsoft.com/v1.0"
GRAPH_TOKEN = "https://login.microsoftonline.com/{tenant_id}/oauth2/v2.0/token"  # noqa: S105


def _render(*sets: str) -> list[dict[str, Any]]:
    args = ["helm", "template", "dc", str(CHART)]
    for value in sets:
        args += ["--set", value]
    out = subprocess.run(args, check=True, capture_output=True, text=True).stdout  # noqa: S603
    return [doc for doc in yaml.safe_load_all(out) if isinstance(doc, dict)]


def _mail_deployment(docs: list[dict[str, Any]]) -> dict[str, Any]:
    return next(
        d for d in docs if d.get("kind") == "Deployment" and d["metadata"]["name"] == "mail"
    )


def _mail_env(*sets: str) -> dict[str, str]:
    pod = _mail_deployment(_render(*sets))["spec"]["template"]["spec"]
    (container,) = pod["containers"]
    return {e["name"]: e.get("value", "") for e in container["env"]}


def test_default_render_carries_every_mail_setting() -> None:
    env = _mail_env()
    assert env["DC_MAIL_MANAGED_BY_HELM"] == "false"
    assert env["DC_MAIL_MAILPIT_EVALUATION"] == "false"
    assert json.loads(env["DC_MAIL_ALLOWED_PORTS"]) == [25, 465, 587, 2525]
    assert env["DC_MAIL_CONFIG_MAX_STALE_S"] == "900"
    assert env["DC_MAIL_GRAPH_BASE_URL"] == GRAPH_BASE
    assert env["DC_MAIL_GRAPH_TOKEN_URL_TEMPLATE"] == GRAPH_TOKEN
    assert "DC_MAIL_ALLOWED_HOSTS" not in env, "an empty list means any host: no variable"


def test_allowed_hosts_render_as_a_json_list() -> None:
    env = _mail_env("smtp.allowedHosts={relay.example.com,smtp2.example.com}")
    assert json.loads(env["DC_MAIL_ALLOWED_HOSTS"]) == ["relay.example.com", "smtp2.example.com"]


def test_allowed_ports_can_be_narrowed() -> None:
    env = _mail_env("smtp.allowedPorts={587}")
    assert json.loads(env["DC_MAIL_ALLOWED_PORTS"]) == [587]


def test_mailpit_enabled_marks_the_evaluation_and_keeps_the_catcher_settings() -> None:
    env = _mail_env("mailpit.enabled=true")
    assert env["DC_MAIL_MAILPIT_EVALUATION"] == "true"
    assert env["DC_SMTP_HOST"] == "mailpit"
    assert env["DC_SMTP_PORT"] == "1025"
    assert env["DC_SMTP_TLS"] == "none"


def test_managed_by_helm_renders_true() -> None:
    assert _mail_env("smtp.managedByHelm=true")["DC_MAIL_MANAGED_BY_HELM"] == "true"


def test_graph_urls_and_staleness_come_from_values() -> None:
    env = _mail_env(
        "mail.graph.baseUrl=https://graph.example.test/v1.0",
        "mail.graph.tokenUrlTemplate=https://login.example.test/{tenant_id}/token",
        "mail.configMaxStaleS=60",
    )
    assert env["DC_MAIL_GRAPH_BASE_URL"] == "https://graph.example.test/v1.0"
    assert env["DC_MAIL_GRAPH_TOKEN_URL_TEMPLATE"] == "https://login.example.test/{tenant_id}/token"
    assert env["DC_MAIL_CONFIG_MAX_STALE_S"] == "60"


def _secret_volumes(doc: dict[str, Any]) -> list[dict[str, Any]]:
    spec = doc.get("spec", {}).get("template", {}).get("spec", {})
    return [v for v in spec.get("volumes", []) if "secret" in v]


@pytest.mark.parametrize("mailpit", [False, True])
def test_only_the_mail_deployment_references_the_mail_secret(mailpit: bool) -> None:
    docs = _render(f"mailpit.enabled={str(mailpit).lower()}")
    holders = {
        doc["metadata"]["name"]
        for doc in docs
        if any(v["secret"]["secretName"] == MAIL_SECRET_NAME for v in _secret_volumes(doc))
    }
    assert holders == {"mail"}
    # Nothing else names the Secret either (env valueFrom, projected volumes, other kinds).
    for doc in docs:
        if doc["metadata"]["name"] == "mail" and doc["kind"] == "Deployment":
            continue
        assert MAIL_SECRET_NAME not in json.dumps(doc), doc["metadata"]["name"]


def test_the_mail_secret_is_a_directory_mount_without_subpath() -> None:
    pod = _mail_deployment(_render())["spec"]["template"]["spec"]
    (volume,) = [
        v for v in pod["volumes"] if v.get("secret", {}).get("secretName") == MAIL_SECRET_NAME
    ]
    assert volume["secret"]["optional"] is True
    (container,) = pod["containers"]
    (mount,) = [m for m in container["volumeMounts"] if m["name"] == volume["name"]]
    assert mount["mountPath"] == "/run/secrets"
    assert mount["readOnly"] is True
    assert "subPath" not in mount, "a subPath mount never receives a patched Secret"


def test_the_identity_secret_mount_has_no_subpath() -> None:
    docs = _render()
    identity = next(
        d for d in docs if d.get("kind") == "Deployment" and d["metadata"]["name"] == "identity"
    )
    (container,) = identity["spec"]["template"]["spec"]["containers"]
    mount = next(m for m in container["volumeMounts"] if m["mountPath"] == "/run/secrets")
    assert "subPath" not in mount


def _service_env(service: str, *sets: str) -> list[dict[str, str]]:
    docs = _render(*sets)
    deployment = next(
        d for d in docs if d.get("kind") == "Deployment" and d["metadata"]["name"] == service
    )
    (container,) = deployment["spec"]["template"]["spec"]["containers"]
    return [{"name": e["name"], "value": e.get("value", "")} for e in container["env"]]


def test_identity_gets_no_step_up_audience_by_default() -> None:
    names = [e["name"] for e in _service_env("identity")]
    assert "DC_MAIL_STEP_UP_AUDIENCES" not in names


def test_the_sign_in_app_client_id_becomes_identitys_step_up_audience() -> None:
    env = _service_env("identity", "ui.entra.clientId=abc-123")
    values = [e["value"] for e in env if e["name"] == "DC_MAIL_STEP_UP_AUDIENCES"]
    assert len(values) == 1
    assert json.loads(values[0]) == ["abc-123"]


def test_the_step_up_audience_is_for_identity_only() -> None:
    for service in ("contracts", "validation", "audit", "mail"):
        names = [e["name"] for e in _service_env(service, "ui.entra.clientId=abc-123")]
        assert "DC_MAIL_STEP_UP_AUDIENCES" not in names, service


def test_an_operator_extra_env_wins_without_a_duplicate_variable() -> None:
    env = _service_env(
        "identity",
        "ui.entra.clientId=abc-123",
        'identity.extraEnv.DC_MAIL_STEP_UP_AUDIENCES=["other"]',
    )
    values = [e["value"] for e in env if e["name"] == "DC_MAIL_STEP_UP_AUDIENCES"]
    assert len(values) == 1


def test_the_key_guard_is_in_the_template_and_names_the_missing_keys() -> None:
    text = (CHART / "templates" / "edge.yaml").read_text(encoding="utf-8")
    assert text.count("lookup") >= 2
    assert "secretKeys.check" in text
    assert "managedByHelm" in text
    assert "mail_secret_public_key.pem" in text
    assert "mail_secret_private_" in text
    assert "add-mail-keys.sh" in text


def test_no_key_material_is_in_values_or_the_rendered_chart() -> None:
    values = (CHART / "values.yaml").read_text(encoding="utf-8")
    assert "PRIVATE KEY" not in values
    assert "BEGIN" not in values
    rendered = subprocess.run(  # noqa: S603
        ["helm", "template", "dc", str(CHART)],  # noqa: S607
        check=True,
        capture_output=True,
        text=True,
    ).stdout
    assert "PRIVATE KEY" not in rendered


@pytest.mark.parametrize("sets", [(), ("mailpit.enabled=true",)])
def test_helm_lint_passes(sets: tuple[str, ...]) -> None:
    args = ["helm", "lint", str(CHART)]
    for value in sets:
        args += ["--set", value]
    result = subprocess.run(args, capture_output=True, text=True, check=False)  # noqa: S603
    assert result.returncode == 0, result.stdout
    assert "[ERROR]" not in result.stdout
