"""Which setup one send uses: the precedence matrix, the refusals and the rotation retry."""

from __future__ import annotations

from collections.abc import Callable
from contextlib import AbstractAsyncContextManager
from pathlib import Path
from typing import Any

import httpx
import pytest
from cryptography.hazmat.primitives.asymmetric import rsa
from dc_auth.testing import FakeIssuer
from dc_core.mail import MailTransportConfigOut
from dc_mail.effective import EffectiveConfigError, resolve_effective
from dc_mail.keyring import PrivateKeyRing
from dc_mail.settings import MailSettings
from route_helpers import (
    BODY,
    SEND,
    STORED_SMTP,
    FakeIdentity,
    FakeSmtp,
    auth,
    install_fake_smtp,
    make_app,
    pem,
    stored_graph,
    stored_smtp,
)

pytestmark = pytest.mark.unit

type Client = Callable[..., AbstractAsyncContextManager[httpx.AsyncClient]]

OLD, NEW = "old-pw-4a1", "new-pw-8c2"  # noqa: S105 - test values
HELM_PASSWORD = "helm-pw-2d9"  # noqa: S105 - a test value
NOTHING = {"revision": 0, "provider": None}


@pytest.fixture(scope="module")
def mail_key() -> rsa.RSAPrivateKey:
    return rsa.generate_private_key(public_exponent=65537, key_size=3072)


@pytest.fixture
def key_dir(tmp_path: Path, mail_key: rsa.RSAPrivateKey) -> Path:
    directory = tmp_path / "keys"
    directory.mkdir()
    (directory / "mail_secret_private.pem").write_bytes(pem(mail_key))
    return directory


@pytest.fixture
def smtp_calls(monkeypatch: pytest.MonkeyPatch) -> list[tuple[str, ...]]:
    return install_fake_smtp(monkeypatch)


def _fetched(config: dict[str, Any]) -> MailTransportConfigOut:
    return MailTransportConfigOut.model_validate(config)


def _settings(**overrides: Any) -> MailSettings:
    overrides.setdefault("smtp_host", "mailpit")
    overrides.setdefault("smtp_tls", "none")
    return MailSettings(smtp_from="dc@example.test", **overrides)


def _helm_settings(**overrides: Any) -> MailSettings:
    return MailSettings(
        smtp_host="relay.helm.example.test",
        smtp_port=587,
        smtp_tls="starttls",
        smtp_username="helm-user",
        smtp_password=HELM_PASSWORD,
        smtp_from="dc@example.test",
        **overrides,
    )


# --- the matrix: resolve_effective -------------------------------------------------------------


def test_mailpit_evaluation_beats_a_stored_graph_setup_and_uses_the_env_server(
    key_dir: Path, mail_key: rsa.RSAPrivateKey
) -> None:
    effective = resolve_effective(
        _settings(mail_mailpit_evaluation=True),
        _fetched(stored_graph(mail_key, "graph-secret")),
        PrivateKeyRing(key_dir),
    )
    assert effective.source == "mailpit"
    assert effective.provider == "smtp"
    assert effective.connection is not None
    assert effective.connection.host == "mailpit"
    assert effective.graph_target is None
    assert effective.secret is None


def test_helm_management_beats_a_stored_smtp_setup_and_keeps_host_and_password_together(
    key_dir: Path, mail_key: rsa.RSAPrivateKey
) -> None:
    effective = resolve_effective(
        _helm_settings(mail_managed_by_helm=True),
        _fetched(stored_smtp(mail_key, OLD)),
        PrivateKeyRing(key_dir),
    )
    connection = effective.connection
    assert effective.source == "helm"
    assert connection is not None
    assert (connection.host, connection.username, connection.password) == (
        "relay.helm.example.test",
        "helm-user",
        HELM_PASSWORD,
    )
    assert STORED_SMTP["host"] not in repr(effective)


def test_both_flags_give_mailpit_without_asking_identity_for_anything(key_dir: Path) -> None:
    effective = resolve_effective(
        _settings(mail_mailpit_evaluation=True, mail_managed_by_helm=True),
        None,
        PrivateKeyRing(key_dir),
    )
    assert effective.source == "mailpit"
    assert effective.etag is None


def test_open_with_nothing_stored_is_the_default_and_carries_the_etag(key_dir: Path) -> None:
    effective = resolve_effective(
        _settings(), _fetched(NOTHING), PrivateKeyRing(key_dir), etag='"r9"'
    )
    assert effective.source == "default"
    assert effective.etag == '"r9"'
    assert effective.connection is not None
    assert effective.connection.host == "mailpit"


def test_open_with_a_stored_smtp_setup_is_admin_with_the_opened_password(
    key_dir: Path, mail_key: rsa.RSAPrivateKey
) -> None:
    effective = resolve_effective(
        _settings(),
        _fetched(stored_smtp(mail_key, OLD)),
        PrivateKeyRing(key_dir),
        etag='"r1"',
    )
    connection = effective.connection
    assert effective.source == "admin"
    assert connection is not None
    assert (connection.host, connection.password) == (STORED_SMTP["host"], OLD)
    assert effective.etag == '"r1"'
    assert OLD not in repr(effective)


def test_open_with_a_stored_graph_setup_is_admin_graph_with_the_opened_secret(
    key_dir: Path, mail_key: rsa.RSAPrivateKey
) -> None:
    effective = resolve_effective(
        _settings(), _fetched(stored_graph(mail_key, "graph-secret")), PrivateKeyRing(key_dir)
    )
    assert effective.source == "admin"
    assert effective.provider == "graph"
    assert effective.secret == "graph-secret"  # noqa: S105 - a test value
    assert effective.connection is None
    assert "graph-secret" not in repr(effective)


def test_open_with_a_stored_provider_and_no_envelope_is_incomplete(
    key_dir: Path, mail_key: rsa.RSAPrivateKey
) -> None:
    config = {**stored_smtp(mail_key, OLD), "secret": None}
    settings = _settings()
    fetched = _fetched(config)
    ring = PrivateKeyRing(key_dir)
    with pytest.raises(EffectiveConfigError) as caught:
        resolve_effective(settings, fetched, ring)
    assert caught.value.code == "incomplete"


def test_open_with_an_envelope_for_a_key_the_service_lacks_is_secret_unreadable(
    key_dir: Path,
) -> None:
    other = rsa.generate_private_key(public_exponent=65537, key_size=3072)
    settings = _settings()
    fetched = _fetched(stored_smtp(other, OLD))
    ring = PrivateKeyRing(key_dir)
    with pytest.raises(EffectiveConfigError) as caught:
        resolve_effective(settings, fetched, ring)
    assert caught.value.code == "secret-unreadable"


def test_open_without_an_answer_from_identity_is_config_unavailable(key_dir: Path) -> None:
    settings = _settings()
    ring = PrivateKeyRing(key_dir)
    with pytest.raises(EffectiveConfigError) as caught:
        resolve_effective(settings, None, ring)
    assert caught.value.code == "config-unavailable"


def test_an_envelope_naming_an_unknown_key_makes_the_ring_look_again_at_once(
    tmp_path: Path, mail_key: rsa.RSAPrivateKey
) -> None:
    now = [0.0]
    ring = PrivateKeyRing(tmp_path, clock=lambda: now[0], recheck_s=30)
    assert ring.keys() == {}  # looked at t=0: no key yet
    (tmp_path / "mail_secret_private.pem").write_bytes(pem(mail_key))
    now[0] = 1.0  # well inside the 30 s recheck window
    effective = resolve_effective(_settings(), _fetched(stored_smtp(mail_key, OLD)), ring)
    assert effective.connection is not None
    assert effective.connection.password == OLD


# --- the matrix through the route --------------------------------------------------------------


async def test_mailpit_evaluation_never_asks_identity_even_with_a_stored_graph_setup(
    fake_issuer: FakeIssuer,
    asgi_client: Client,
    key_dir: Path,
    mail_key: rsa.RSAPrivateKey,
    smtp_calls: list[tuple[str, ...]],
) -> None:
    identity = FakeIdentity(stored_graph(mail_key, "graph-secret"))
    app = make_app(
        fake_issuer,
        identity.client(),
        key_dir,
        smtp_host="mailpit",
        smtp_tls="none",
        mail_mailpit_evaluation=True,
    )
    async with asgi_client(app) as client:
        response = await client.post(SEND, json=BODY, headers=auth(fake_issuer))
    assert response.status_code == 200
    assert identity.config_requests == []
    assert smtp_calls[0] == ("SMTP", "mailpit", "25")


async def test_helm_management_never_asks_identity_and_sends_with_the_helm_password(
    fake_issuer: FakeIssuer,
    asgi_client: Client,
    key_dir: Path,
    mail_key: rsa.RSAPrivateKey,
    smtp_calls: list[tuple[str, ...]],
) -> None:
    identity = FakeIdentity(stored_smtp(mail_key, OLD))
    app = make_app(
        fake_issuer,
        identity.client(),
        key_dir,
        smtp_host="relay.helm.example.test",
        smtp_tls="starttls",
        smtp_username="helm-user",
        smtp_password=HELM_PASSWORD,
        mail_managed_by_helm=True,
    )
    async with asgi_client(app) as client:
        response = await client.post(SEND, json=BODY, headers=auth(fake_issuer))
    assert response.status_code == 200
    assert identity.config_requests == []
    assert ("SMTP", "relay.helm.example.test", "25") in smtp_calls
    assert ("login", "helm-user", HELM_PASSWORD) in smtp_calls
    assert STORED_SMTP["host"] not in repr(smtp_calls)


async def test_an_unusable_stored_setup_is_a_refusal_never_a_fall_back_to_the_env_server(
    fake_issuer: FakeIssuer,
    asgi_client: Client,
    tmp_path: Path,
    mail_key: rsa.RSAPrivateKey,
    smtp_calls: list[tuple[str, ...]],
) -> None:
    empty = tmp_path / "empty"
    empty.mkdir()
    identity = FakeIdentity(stored_smtp(mail_key, OLD))
    async with asgi_client(make_app(fake_issuer, identity.client(), empty)) as client:
        response = await client.post(SEND, json=BODY, headers=auth(fake_issuer))
    assert response.status_code == 503
    assert response.json()["code"] == "secret-unreadable"
    assert smtp_calls == []


@pytest.mark.parametrize("status", [401, 403, 409])
async def test_a_refusal_from_identity_is_503_config_unavailable_and_sends_nothing(
    fake_issuer: FakeIssuer,
    asgi_client: Client,
    key_dir: Path,
    mail_key: rsa.RSAPrivateKey,
    smtp_calls: list[tuple[str, ...]],
    status: int,
) -> None:
    identity = FakeIdentity(stored_smtp(mail_key, OLD))
    async with asgi_client(make_app(fake_issuer, identity.client(), key_dir)) as client:
        first = await client.post(SEND, json=BODY, headers=auth(fake_issuer))
        identity.config_status = status
        second = await client.post(SEND, json=BODY, headers=auth(fake_issuer))
    assert first.status_code == 200
    assert second.status_code == 503
    assert second.json()["type"] == "urn:dc:problem:mail-config-unavailable"
    assert len([c for c in smtp_calls if c[0] == "send_message"]) == 1


async def test_a_save_is_effective_for_the_very_next_send(
    fake_issuer: FakeIssuer,
    asgi_client: Client,
    key_dir: Path,
    mail_key: rsa.RSAPrivateKey,
    smtp_calls: list[tuple[str, ...]],
) -> None:
    identity = FakeIdentity(NOTHING)
    async with asgi_client(make_app(fake_issuer, identity.client(), key_dir)) as client:
        first = await client.post(SEND, json=BODY, headers=auth(fake_issuer))
        identity.config, identity.etag = stored_smtp(mail_key, OLD), '"r2"'
        second = await client.post(SEND, json=BODY, headers=auth(fake_issuer))
        third = await client.post(SEND, json=BODY, headers=auth(fake_issuer))
    assert [r.status_code for r in (first, second, third)] == [200, 200, 200]
    assert [c[1] for c in smtp_calls if c[0] == "SMTP"] == [
        "env-relay.example.test",
        STORED_SMTP["host"],
        STORED_SMTP["host"],
    ]
    # The unchanged third answer is a 304: identity is still asked, with the last ETag.
    assert identity.config_requests[2]["if-none-match"] == '"r2"'


# --- the rotation retry ------------------------------------------------------------------------


def _rotate_on_old_password(
    monkeypatch: pytest.MonkeyPatch,
    identity: FakeIdentity,
    key: rsa.RSAPrivateKey,
    calls: list[tuple[str, ...]],
) -> None:
    """The old password is rejected; at that moment an admin has just saved the new one."""
    monkeypatch.setattr(FakeSmtp, "refuse_passwords", frozenset({OLD}))

    def rotate(user: str, password: str) -> None:
        if password == OLD:
            identity.config, identity.etag = stored_smtp(key, NEW), '"r2"'

    monkeypatch.setattr(FakeSmtp, "login_hooks", [rotate])


async def test_a_rejected_password_after_a_rotation_is_retried_once_with_the_new_setup(
    fake_issuer: FakeIssuer,
    asgi_client: Client,
    key_dir: Path,
    mail_key: rsa.RSAPrivateKey,
    smtp_calls: list[tuple[str, ...]],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    identity = FakeIdentity(stored_smtp(mail_key, OLD))
    _rotate_on_old_password(monkeypatch, identity, mail_key, smtp_calls)
    async with asgi_client(make_app(fake_issuer, identity.client(), key_dir)) as client:
        response = await client.post(SEND, json=BODY, headers=auth(fake_issuer))
    assert response.status_code == 200
    assert [c[2] for c in smtp_calls if c[0] == "login"] == [OLD, NEW]
    assert len(identity.config_requests) == 2
    assert "if-none-match" not in identity.config_requests[1]  # the refetch is unconditional


async def test_a_rejected_password_with_an_unchanged_setup_is_not_retried(
    fake_issuer: FakeIssuer,
    asgi_client: Client,
    key_dir: Path,
    mail_key: rsa.RSAPrivateKey,
    smtp_calls: list[tuple[str, ...]],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    identity = FakeIdentity(stored_smtp(mail_key, OLD))
    monkeypatch.setattr(FakeSmtp, "refuse_passwords", frozenset({OLD}))
    async with asgi_client(make_app(fake_issuer, identity.client(), key_dir)) as client:
        response = await client.post(SEND, json=BODY, headers=auth(fake_issuer))
    assert response.status_code == 503
    assert response.json()["code"] == "credentials-rejected"
    assert [c[2] for c in smtp_calls if c[0] == "login"] == [OLD]
    assert len(identity.config_requests) == 2  # the one unconditional refetch, no retry


async def test_a_second_rejection_after_the_retry_is_the_answer_and_there_is_no_third_try(
    fake_issuer: FakeIssuer,
    asgi_client: Client,
    key_dir: Path,
    mail_key: rsa.RSAPrivateKey,
    smtp_calls: list[tuple[str, ...]],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    identity = FakeIdentity(stored_smtp(mail_key, OLD))
    _rotate_on_old_password(monkeypatch, identity, mail_key, smtp_calls)
    monkeypatch.setattr(FakeSmtp, "refuse_passwords", frozenset({OLD, NEW}))
    async with asgi_client(make_app(fake_issuer, identity.client(), key_dir)) as client:
        response = await client.post(SEND, json=BODY, headers=auth(fake_issuer))
    assert response.status_code == 503
    assert response.json()["code"] == "credentials-rejected"
    assert [c[2] for c in smtp_calls if c[0] == "login"] == [OLD, NEW]
    assert len(identity.config_requests) == 2


async def test_when_identity_fails_on_the_refetch_the_original_failure_is_the_answer(
    fake_issuer: FakeIssuer,
    asgi_client: Client,
    key_dir: Path,
    mail_key: rsa.RSAPrivateKey,
    smtp_calls: list[tuple[str, ...]],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    identity = FakeIdentity(stored_smtp(mail_key, OLD))
    monkeypatch.setattr(FakeSmtp, "refuse_passwords", frozenset({OLD}))

    def identity_goes_away(user: str, password: str) -> None:
        identity.config_status = 409  # refused: the refetch cannot use any cached value

    monkeypatch.setattr(FakeSmtp, "login_hooks", [identity_goes_away])
    async with asgi_client(make_app(fake_issuer, identity.client(), key_dir)) as client:
        response = await client.post(SEND, json=BODY, headers=auth(fake_issuer))
    assert response.status_code == 503
    assert response.json()["type"] == "urn:dc:problem:mail-delivery-failed"
    assert response.json()["code"] == "credentials-rejected"
    assert [c[2] for c in smtp_calls if c[0] == "login"] == [OLD]


async def test_only_a_rejected_credential_triggers_the_refetch(
    fake_issuer: FakeIssuer,
    asgi_client: Client,
    key_dir: Path,
    mail_key: rsa.RSAPrivateKey,
    smtp_calls: list[tuple[str, ...]],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    identity = FakeIdentity(stored_smtp(mail_key, OLD))

    def unreachable(user: str, password: str) -> None:
        raise OSError("connection reset")

    monkeypatch.setattr(FakeSmtp, "login_hooks", [unreachable])
    async with asgi_client(make_app(fake_issuer, identity.client(), key_dir)) as client:
        response = await client.post(SEND, json=BODY, headers=auth(fake_issuer))
    assert response.status_code == 503
    assert response.json()["code"] == "connection-failed"
    assert len(identity.config_requests) == 1


async def test_a_rejected_helm_password_never_asks_identity_and_is_not_retried(
    fake_issuer: FakeIssuer,
    asgi_client: Client,
    key_dir: Path,
    mail_key: rsa.RSAPrivateKey,
    smtp_calls: list[tuple[str, ...]],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    identity = FakeIdentity(stored_smtp(mail_key, OLD))
    monkeypatch.setattr(FakeSmtp, "refuse_passwords", frozenset({HELM_PASSWORD}))
    app = make_app(
        fake_issuer,
        identity.client(),
        key_dir,
        smtp_host="relay.helm.example.test",
        smtp_tls="starttls",
        smtp_username="helm-user",
        smtp_password=HELM_PASSWORD,
        mail_managed_by_helm=True,
    )
    async with asgi_client(app) as client:
        response = await client.post(SEND, json=BODY, headers=auth(fake_issuer))
    assert response.status_code == 503
    assert response.json()["code"] == "credentials-rejected"
    assert identity.config_requests == []
    assert [c[2] for c in smtp_calls if c[0] == "login"] == [HELM_PASSWORD]


async def test_a_refused_graph_token_after_a_rotation_is_retried_once_with_the_new_secret(
    fake_issuer: FakeIssuer,
    asgi_client: Client,
    key_dir: Path,
    mail_key: rsa.RSAPrivateKey,
) -> None:
    identity = FakeIdentity(stored_graph(mail_key, "old-graph-secret"))
    secrets_seen: list[str] = []

    def microsoft(request: httpx.Request) -> httpx.Response:
        if request.url.host == "login.microsoftonline.com":
            form = request.content.decode()
            secrets_seen.append("new" if "new-graph-secret" in form else "old")
            if "old-graph-secret" in form:
                identity.config, identity.etag = stored_graph(mail_key, "new-graph-secret"), '"r2"'
                return httpx.Response(401, json={"error": "invalid_client"})
            return httpx.Response(200, json={"access_token": "tok", "expires_in": 3600})
        return httpx.Response(202)

    identity.other_handler = microsoft
    async with asgi_client(make_app(fake_issuer, identity.client(), key_dir)) as client:
        response = await client.post(SEND, json=BODY, headers=auth(fake_issuer))
    assert response.status_code == 200, response.text
    assert secrets_seen == ["old", "new"]
    assert len(identity.config_requests) == 2
