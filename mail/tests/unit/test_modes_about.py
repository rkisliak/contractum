"""The Phase 17 mail settings, the modes they give and mail's per-request About."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import httpx
import pytest
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import rsa
from dc_auth.authorizer import Decision, FolderScope, Outcome
from dc_auth.issuers import AuthSettings
from dc_auth.principal import Principal
from dc_auth.testing import FakeIssuer
from dc_core.secret_box import kid_of
from dc_mail.main import create_mail_app
from dc_mail.settings import MailSettings
from pydantic import ValidationError

pytestmark = pytest.mark.unit

ABOUT = "/internal/v1/about"
PASSWORD = "about-pw-7c1"  # noqa: S105


def _settings(**overrides: Any) -> MailSettings:
    return MailSettings(smtp_host="mailpit", smtp_tls="none", **overrides)


def _pem(key: rsa.RSAPrivateKey) -> bytes:
    return key.private_bytes(
        serialization.Encoding.PEM,
        serialization.PrivateFormat.PKCS8,
        serialization.NoEncryption(),
    )


# --- environment parsing and startup validation -------------------------------------------------


def test_the_defaults_are_open_with_the_standard_ports_and_the_ceiling_stale_bound() -> None:
    settings = _settings()
    assert settings.mail_mode == "open"
    assert settings.mail_allowed_hosts is None
    assert settings.mail_allowed_ports == [25, 465, 587, 2525]
    assert settings.mail_config_max_stale_s == 900.0
    assert settings.mail_graph_base_url == "https://graph.microsoft.com/v1.0"
    assert "{tenant_id}" in settings.mail_graph_token_url_template
    assert settings.mail_graph_timeout_s == 10.0


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        ('["Relay.Example.com", "*.corp.example"]', ["*.corp.example", "relay.example.com"]),
        ('["b.example.com", "a.example.com", "B.example.com"]', ["a.example.com", "b.example.com"]),
        ("", None),
        ("   ", None),
        ("[]", None),
    ],
    ids=["mixed-case-sorted", "dedup-sorted", "empty", "blank", "empty-array"],
)
def test_the_host_allow_list_is_sorted_lowercase_and_empty_means_any_host(
    monkeypatch: pytest.MonkeyPatch, raw: str, expected: list[str] | None
) -> None:
    monkeypatch.setenv("DC_MAIL_ALLOWED_HOSTS", raw)
    assert _settings().mail_allowed_hosts == expected


def test_an_unset_host_allow_list_is_any_host(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("DC_MAIL_ALLOWED_HOSTS", raising=False)
    assert _settings().mail_allowed_hosts is None


@pytest.mark.parametrize(
    "raw",
    [
        '["10.0.0.5"]',
        '["https://relay.example.com"]',
        '["relay.example.com:587"]',
        "not json",
        "[1]",
    ],
    ids=["ip-literal", "scheme", "port", "not-json", "not-a-string"],
)
def test_a_bad_host_entry_stops_startup_and_names_the_setting(
    monkeypatch: pytest.MonkeyPatch, raw: str
) -> None:
    monkeypatch.setenv("DC_MAIL_ALLOWED_HOSTS", raw)
    with pytest.raises(ValidationError, match="DC_MAIL_ALLOWED_HOSTS"):
        _settings()


def test_the_port_allow_list_is_sorted_and_deduplicated(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("DC_MAIL_ALLOWED_PORTS", "[587, 25, 587]")
    assert _settings().mail_allowed_ports == [25, 587]


@pytest.mark.parametrize("raw", ["[]", "", "[0]", "[70000]", '["25"]', "[true]", "nope"])
def test_a_bad_port_list_stops_startup_and_names_the_setting(
    monkeypatch: pytest.MonkeyPatch, raw: str
) -> None:
    monkeypatch.setenv("DC_MAIL_ALLOWED_PORTS", raw)
    with pytest.raises(ValidationError, match="DC_MAIL_ALLOWED_PORTS"):
        _settings()


@pytest.mark.parametrize(
    ("value", "ok"), [("900", True), ("60", True), ("901", False), ("0", False)]
)
def test_the_stale_bound_is_capped_at_900_seconds(
    monkeypatch: pytest.MonkeyPatch, value: str, ok: bool
) -> None:
    monkeypatch.setenv("DC_MAIL_CONFIG_MAX_STALE_S", value)
    if ok:
        assert _settings().mail_config_max_stale_s == float(value)
    else:
        with pytest.raises(ValidationError, match="mail_config_max_stale_s"):
            _settings()


@pytest.mark.parametrize(
    "template",
    [
        "https://login.example.test/oauth2/v2.0/token",
        "https://login.example.test/{tenant_id}/{tenant_id}/token",
        "https://login.example.test/{tenant}/token",
        "http://login.example.test/{tenant_id}/token",
        "https://user:pw@login.example.test/{tenant_id}/token",
    ],
    ids=["no-placeholder", "twice", "other-name", "http-public", "userinfo"],
)
def test_a_bad_token_url_template_stops_startup(
    monkeypatch: pytest.MonkeyPatch, template: str
) -> None:
    monkeypatch.setenv("DC_MAIL_GRAPH_TOKEN_URL_TEMPLATE", template)
    with pytest.raises(ValidationError, match="DC_MAIL_GRAPH_TOKEN_URL_TEMPLATE"):
        _settings()


@pytest.mark.parametrize(
    "url",
    [
        "http://graph-fake:8080/v1.0",
        "http://graph-fake.mail.svc/v1.0",
        "http://graph-fake.mail.svc.cluster.local/v1.0",
        "https://graph.example.test/v1.0",
    ],
)
def test_an_internal_fake_may_use_plain_http_for_graph(
    monkeypatch: pytest.MonkeyPatch, url: str
) -> None:
    monkeypatch.setenv("DC_MAIL_GRAPH_BASE_URL", url)
    monkeypatch.setenv(
        "DC_MAIL_GRAPH_TOKEN_URL_TEMPLATE", url.rsplit("/", 1)[0] + "/{tenant_id}/token"
    )
    assert _settings().mail_graph_base_url == url


@pytest.mark.parametrize(
    "url",
    [
        "http://graph.example.test/v1.0",
        "ftp://graph/v1.0",
        "https:///v1.0",
        "https://user:pw@graph.example.test/v1.0",
        "https://graph.example.test/v1.0?x=1",
        "https://[::1/v1.0",
    ],
    ids=["http-public", "other-scheme", "no-host", "userinfo", "query", "unparsable"],
)
def test_a_graph_base_url_that_is_not_https_for_a_public_host_stops_startup(
    monkeypatch: pytest.MonkeyPatch, url: str
) -> None:
    monkeypatch.setenv("DC_MAIL_GRAPH_BASE_URL", url)
    with pytest.raises(ValidationError, match="DC_MAIL_GRAPH_BASE_URL"):
        _settings()


@pytest.mark.parametrize(
    ("flags", "mode"),
    [
        ({}, "open"),
        ({"mail_managed_by_helm": True}, "helm"),
        ({"mail_mailpit_evaluation": True}, "mailpit"),
        ({"mail_managed_by_helm": True, "mail_mailpit_evaluation": True}, "mailpit"),
    ],
    ids=["neither", "helm", "mailpit", "both-is-mailpit"],
)
def test_the_mode_follows_the_flags(flags: dict[str, bool], mode: str) -> None:
    assert _settings(**flags).mail_mode == mode


def test_the_flags_come_from_the_environment(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("DC_MAIL_MANAGED_BY_HELM", "true")
    assert _settings().mail_mode == "helm"


# --- the About ---------------------------------------------------------------------------------


class _Allow:
    async def check(
        self, principal: Principal, permission: str, folder_id: Any = None, *, fresh: bool = False
    ) -> Decision:
        allowed = permission == "settings:read"
        return Decision(outcome=Outcome.ALLOW if allowed else Outcome.FORBIDDEN)

    async def accessible_folders(self, principal: Principal, permission: str) -> FolderScope:
        return FolderScope(all=False)


def _app(fake_issuer: FakeIssuer, settings: MailSettings) -> Any:
    def _identity(request: httpx.Request) -> httpx.Response:
        return httpx.Response(404)

    return create_mail_app(
        settings,
        AuthSettings(issuers=[fake_issuer.issuer_config()]),
        http_client=httpx.AsyncClient(transport=httpx.MockTransport(_identity)),
        authorizer_factory=lambda request: _Allow(),
    )


def _headers(fake_issuer: FakeIssuer) -> dict[str, str]:
    return {"Authorization": f"Bearer {fake_issuer.mint('admin')}"}


async def test_the_about_reports_mode_lists_keys_and_the_smtp_view(
    fake_issuer: FakeIssuer, asgi_client: Any, tmp_path: Path
) -> None:
    key = rsa.generate_private_key(public_exponent=65537, key_size=3072)
    (tmp_path / "mail_secret_private.pem").write_bytes(_pem(key))
    settings = _settings(
        mail_secret_key_dir=tmp_path,
        mail_managed_by_helm=True,
        mail_allowed_hosts=["*.corp.example", "relay.example.com"],
        mail_allowed_ports=[587, 25],
        smtp_port=2525,
    )
    async with asgi_client(_app(fake_issuer, settings)) as client:
        response = await client.get(ABOUT, headers=_headers(fake_issuer))
    assert response.status_code == 200
    defaults = response.json()["setting_defaults"]
    assert defaults["mail"] == {
        "mode": "helm",
        "allowed_hosts": ["*.corp.example", "relay.example.com"],
        "allowed_ports": [25, 587],
        "key_ids": [kid_of(key.public_key())],
        "smtp": {
            "host": "mailpit",
            "port": 2525,
            "tls": "none",
            "username": None,
            "password_set": False,
        },
    }
    assert defaults["notifications"] == {
        "sender": {"name": None, "address": "contractum@localhost"}
    }


async def test_a_key_added_after_start_shows_up_in_the_next_about(
    fake_issuer: FakeIssuer, asgi_client: Any, tmp_path: Path
) -> None:
    async with asgi_client(_app(fake_issuer, _settings(mail_secret_key_dir=tmp_path))) as client:
        before = await client.get(ABOUT, headers=_headers(fake_issuer))
        key = rsa.generate_private_key(public_exponent=65537, key_size=3072)
        (tmp_path / "mail_secret_private.pem").write_bytes(_pem(key))
        after = await client.get(ABOUT, headers=_headers(fake_issuer))
    assert before.json()["setting_defaults"]["mail"]["key_ids"] == []
    assert after.json()["setting_defaults"]["mail"]["key_ids"] == [kid_of(key.public_key())]


async def test_the_about_flags_the_password_and_leaks_nothing_secret(
    fake_issuer: FakeIssuer, asgi_client: Any, tmp_path: Path
) -> None:
    key = rsa.generate_private_key(public_exponent=65537, key_size=3072)
    (tmp_path / "mail_secret_private.pem").write_bytes(_pem(key))
    settings = MailSettings(
        smtp_host="relay.corp.example",
        smtp_tls="starttls",
        smtp_username="mailer",
        smtp_password=PASSWORD,
        mail_secret_key_dir=tmp_path,
    )
    async with asgi_client(_app(fake_issuer, settings)) as client:
        response = await client.get(ABOUT, headers=_headers(fake_issuer))
    smtp = response.json()["setting_defaults"]["mail"]["smtp"]
    assert smtp["password_set"] is True
    assert smtp["username"] == "mailer"
    for needle in (PASSWORD, "PRIVATE KEY", "BEGIN", "ciphertext"):
        assert needle not in response.text


async def test_the_about_mode_is_mailpit_even_with_the_helm_flag(
    fake_issuer: FakeIssuer, asgi_client: Any, tmp_path: Path
) -> None:
    settings = _settings(
        mail_secret_key_dir=tmp_path, mail_managed_by_helm=True, mail_mailpit_evaluation=True
    )
    async with asgi_client(_app(fake_issuer, settings)) as client:
        response = await client.get(ABOUT, headers=_headers(fake_issuer))
    assert response.json()["setting_defaults"]["mail"]["mode"] == "mailpit"


def test_the_allow_list_order_never_changes_the_about_facts() -> None:
    first = _settings(
        mail_allowed_hosts=["b.example.com", "a.example.com"], mail_allowed_ports=[587, 25]
    )
    second = _settings(
        mail_allowed_hosts=["a.example.com", "b.example.com"], mail_allowed_ports=[25, 587]
    )
    assert first.mail_allowed_hosts == second.mail_allowed_hosts
    assert first.mail_allowed_ports == second.mail_allowed_ports
