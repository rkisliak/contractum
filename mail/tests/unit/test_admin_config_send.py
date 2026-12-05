"""The stored mail setup on the send path: key ring, per-send pull and the opened password."""

from __future__ import annotations

import copy
import socket
from collections.abc import Callable
from contextlib import AbstractAsyncContextManager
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
from dc_core.mail import MailTransportConfigOut
from dc_core.secret_box import destination_of, kid_of, seal
from dc_mail.config_client import ConfigUnavailable, MailConfigClient
from dc_mail.effective import EffectiveConfigError, resolve_effective
from dc_mail.keyring import PrivateKeyRing
from dc_mail.main import create_mail_app
from dc_mail.settings import MailSettings
from structlog.testing import capture_logs

pytestmark = pytest.mark.unit

SEND = "/internal/v1/mail/send"
RELAY_ADDRESS = "10.20.30.40"
BODY = {"to": ["a@example.test"], "subject": "orders 2.3.0 deprecated", "text": "Line 1"}
PASSWORD = "stored-pw-9f3"  # noqa: S105
STORED_SMTP = {
    "host": "relay.corp.example.test",
    "port": 587,
    "tls": "starttls",
    "username": "mailer",
}

type Client = Callable[..., AbstractAsyncContextManager[httpx.AsyncClient]]


def _pem(key: rsa.RSAPrivateKey) -> bytes:
    return key.private_bytes(
        serialization.Encoding.PEM,
        serialization.PrivateFormat.PKCS8,
        serialization.NoEncryption(),
    )


@pytest.fixture(scope="module")
def mail_key() -> rsa.RSAPrivateKey:
    return rsa.generate_private_key(public_exponent=65537, key_size=3072)


@pytest.fixture
def key_dir(tmp_path: Path, mail_key: rsa.RSAPrivateKey) -> Path:
    directory = tmp_path / "keys"
    directory.mkdir()
    (directory / "mail_secret_private.pem").write_bytes(_pem(mail_key))
    return directory


def _stored(mail_key: rsa.RSAPrivateKey, target: dict[str, Any] | None = None) -> dict[str, Any]:
    target = target or STORED_SMTP
    envelope = seal(
        mail_key.public_key(), "smtp_password", PASSWORD, destination_of("smtp", target)
    )
    return {"revision": 3, "provider": "smtp", "smtp": target, "secret": envelope}


def _fetched(config: dict[str, Any]) -> MailTransportConfigOut:
    return MailTransportConfigOut.model_validate(config)


def _settings(**overrides: Any) -> MailSettings:
    return MailSettings(
        smtp_host="mailpit", smtp_tls="none", smtp_from="dc@example.test", **overrides
    )


# --- the key ring ------------------------------------------------------------------------------


def test_the_ring_loads_every_private_key_file_and_derives_each_kid_itself(
    tmp_path: Path, mail_key: rsa.RSAPrivateKey
) -> None:
    other = rsa.generate_private_key(public_exponent=65537, key_size=3072)
    (tmp_path / "mail_secret_private.pem").write_bytes(_pem(mail_key))
    (tmp_path / "mail_secret_private.2.pem").write_bytes(_pem(other))
    (tmp_path / "unrelated.pem").write_bytes(_pem(rsa.generate_private_key(65537, 3072)))
    ring = PrivateKeyRing(tmp_path)
    expected = sorted([kid_of(mail_key.public_key()), kid_of(other.public_key())])
    assert ring.kids() == expected
    assert set(ring.keys()) == set(expected)


@pytest.mark.parametrize("where", ["empty", "missing", "file"])
def test_an_empty_or_unreadable_directory_is_an_empty_ring(tmp_path: Path, where: str) -> None:
    target = tmp_path / "keys"
    if where == "empty":
        target.mkdir()
    elif where == "file":
        target.write_text("not a directory")
    ring = PrivateKeyRing(target)
    assert ring.keys() == {}
    assert ring.kids() == []


def test_a_garbage_key_file_is_skipped_and_the_good_one_still_loads(
    key_dir: Path, mail_key: rsa.RSAPrivateKey
) -> None:
    (key_dir / "mail_secret_private.broken.pem").write_text("-----BEGIN nothing-----")
    with capture_logs() as logs:
        ring = PrivateKeyRing(key_dir)
        assert ring.kids() == [kid_of(mail_key.public_key())]
        ring.keys()  # unchanged directory: not scanned and not logged again
    assert [e for e in logs if e["event"] == "mail_key_unreadable"] == [
        {"event": "mail_key_unreadable", "skipped": 1, "log_level": "warning"}
    ]


def test_the_ring_picks_up_a_key_that_appears_later(
    tmp_path: Path, mail_key: rsa.RSAPrivateKey
) -> None:
    ring = PrivateKeyRing(tmp_path, recheck_s=0.0)
    assert ring.kids() == []
    (tmp_path / "mail_secret_private.pem").write_bytes(_pem(mail_key))
    assert ring.kids() == [kid_of(mail_key.public_key())]


def test_a_dangling_key_file_is_ignored(tmp_path: Path, mail_key: rsa.RSAPrivateKey) -> None:
    (tmp_path / "mail_secret_private.pem").write_bytes(_pem(mail_key))
    (tmp_path / "mail_secret_private.dangling.pem").symlink_to(tmp_path / "gone.pem")
    assert PrivateKeyRing(tmp_path).kids() == [kid_of(mail_key.public_key())]


def test_a_directory_that_cannot_be_listed_is_an_empty_ring(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def refuse(self: Path, pattern: str) -> Any:
        raise PermissionError

    monkeypatch.setattr(Path, "glob", refuse)
    assert PrivateKeyRing(tmp_path).keys() == {}


# --- resolve_effective -------------------------------------------------------------------------


def test_nothing_stored_resolves_to_the_environment_default(key_dir: Path) -> None:
    effective = resolve_effective(
        _settings(), _fetched({"revision": 0, "provider": None}), PrivateKeyRing(key_dir)
    )
    assert effective.source == "default"
    assert effective.connection is not None
    assert (effective.connection.host, effective.connection.tls) == ("mailpit", "none")


def test_a_stored_setup_resolves_to_the_stored_destination_and_the_opened_password(
    key_dir: Path, mail_key: rsa.RSAPrivateKey
) -> None:
    effective = resolve_effective(
        _settings(smtp_timeout_s=7), _fetched(_stored(mail_key)), PrivateKeyRing(key_dir)
    )
    assert effective.source == "admin"
    assert effective.provider == "smtp"
    connection = effective.connection
    assert connection is not None
    assert (connection.host, connection.port, connection.tls, connection.username) == (
        "relay.corp.example.test",
        587,
        "starttls",
        "mailer",
    )
    assert connection.password == PASSWORD
    assert connection.timeout_s == 7
    assert PASSWORD not in repr(effective)


@pytest.mark.parametrize(
    "change",
    [
        {"host": "evil.example.test"},
        {"port": 2525},
        {"tls": "implicit"},
        {"username": "someone-else"},
    ],
)
def test_an_envelope_served_next_to_a_changed_destination_does_not_open(
    key_dir: Path, mail_key: rsa.RSAPrivateKey, change: dict[str, Any]
) -> None:
    config = _stored(mail_key)
    config["smtp"] = {**STORED_SMTP, **change}
    settings = _settings()
    fetched = _fetched(config)
    ring = PrivateKeyRing(key_dir)
    with pytest.raises(EffectiveConfigError) as caught:
        resolve_effective(settings, fetched, ring)
    assert caught.value.code == "secret-unreadable"
    assert PASSWORD not in repr(caught.value)


def test_an_empty_ring_cannot_open_a_stored_setup_but_serves_the_default(
    tmp_path: Path, mail_key: rsa.RSAPrivateKey
) -> None:
    ring = PrivateKeyRing(tmp_path)
    settings = _settings()
    fetched = _fetched(_stored(mail_key))
    with pytest.raises(EffectiveConfigError) as caught:
        resolve_effective(settings, fetched, ring)
    assert caught.value.code == "secret-unreadable"
    default = resolve_effective(_settings(), _fetched({"revision": 0, "provider": None}), ring)
    assert default.source == "default"


def test_a_stored_provider_without_its_secret_or_target_is_incomplete(
    key_dir: Path, mail_key: rsa.RSAPrivateKey
) -> None:
    ring = PrivateKeyRing(key_dir)
    no_secret = {**_stored(mail_key), "secret": None}
    no_target = {**_stored(mail_key), "smtp": None}
    for config in (no_secret, no_target):
        settings = _settings()
        fetched = _fetched(config)
        with pytest.raises(EffectiveConfigError) as caught:
            resolve_effective(settings, fetched, ring)
        assert caught.value.code == "incomplete"


def test_a_stored_graph_setup_opens_its_client_secret(
    key_dir: Path, mail_key: rsa.RSAPrivateKey
) -> None:
    graph = {
        "tenant_id": "11111111-1111-1111-1111-111111111111",
        "client_id": "22222222-2222-2222-2222-222222222222",
        "mailbox": "no-reply@corp.example.test",
    }
    envelope = seal(
        mail_key.public_key(), "graph_client_secret", "graph-secret", destination_of("graph", graph)
    )
    config = {"revision": 1, "provider": "graph", "graph": graph, "secret": envelope}
    effective = resolve_effective(_settings(), _fetched(config), PrivateKeyRing(key_dir))
    assert effective.source == "admin"
    assert effective.provider == "graph"
    assert effective.connection is None
    assert effective.secret == "graph-secret"
    no_graph = {**config, "graph": None}
    settings = _settings()
    fetched = _fetched(no_graph)
    ring = PrivateKeyRing(key_dir)
    with pytest.raises(EffectiveConfigError):
        resolve_effective(settings, fetched, ring)


# --- the config client -------------------------------------------------------------------------


def _client_for(handler: Callable[[httpx.Request], httpx.Response]) -> MailConfigClient:
    http = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    return MailConfigClient("http://identity.test", http)


async def test_the_client_keeps_the_last_answer_through_a_server_error_and_a_timeout() -> None:
    state: dict[str, Any] = {"mode": "ok"}

    def handler(request: httpx.Request) -> httpx.Response:
        if state["mode"] == "5xx":
            return httpx.Response(503)
        if state["mode"] == "timeout":
            raise httpx.ReadTimeout("slow", request=request)
        return httpx.Response(200, json={"revision": 2, "provider": None}, headers={"ETag": '"r2"'})

    client = _client_for(handler)
    first = await client.get("tok")
    state["mode"] = "5xx"
    assert await client.get("tok") == first
    state["mode"] = "timeout"
    assert await client.get("tok") == first


async def test_an_answer_without_an_etag_is_served_but_never_asked_for_conditionally() -> None:
    seen: list[str | None] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request.headers.get("if-none-match"))
        return httpx.Response(200, json={"revision": 1, "provider": None})

    client = _client_for(handler)
    await client.get("tok")
    await client.get("tok")
    assert seen == [None, None]


async def test_the_client_has_no_answer_to_reuse_at_first() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("down", request=request)

    client = _client_for(handler)
    with pytest.raises(ConfigUnavailable):
        await client.get("tok")


@pytest.mark.parametrize("status", [401, 403, 409, 404])
async def test_a_refusal_is_never_served_from_the_cache(status: int) -> None:
    state = {"status": 200}

    def handler(request: httpx.Request) -> httpx.Response:
        if state["status"] == 200:
            return httpx.Response(
                200, json={"revision": 1, "provider": None}, headers={"ETag": '"r1"'}
            )
        return httpx.Response(state["status"])

    client = _client_for(handler)
    await client.get("tok")
    state["status"] = status
    with pytest.raises(ConfigUnavailable):
        await client.get("tok")


async def test_an_unusable_body_is_unavailable_and_replaces_nothing() -> None:
    state = {"body": b'{"revision": 1, "provider": null}'}

    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, content=state["body"], headers={"ETag": '"r1"'})

    client = _client_for(handler)
    good = await client.get("tok")
    state["body"] = b'{"revision": "x"}'
    with pytest.raises(ConfigUnavailable):
        await client.get("tok")
    state["body"] = b'{"revision": 1, "provider": null}'
    assert await client.get("tok") == good


# --- through the route -------------------------------------------------------------------------


class _Authorizer:
    async def check(
        self, principal: Principal, permission: str, folder_id: Any = None, *, fresh: bool = False
    ) -> Decision:
        return Decision(outcome=Outcome.ALLOW)

    async def accessible_folders(self, principal: Principal, permission: str) -> FolderScope:
        return FolderScope(all=False)


def _identity(config: dict[str, Any]) -> httpx.AsyncClient:
    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/internal/v1/settings/mail":
            return httpx.Response(200, json=config, headers={"ETag": '"mail-r3"'})
        return httpx.Response(200, json={"sections": {"notifications": {}}})

    return httpx.AsyncClient(transport=httpx.MockTransport(handler))


class _FakeSmtp:
    """Stands in for smtplib.SMTP and SMTP_SSL: records what the send would have done."""

    calls: list[tuple[str, ...]]
    pins: list[str] = []

    def __init__(self, kind: str, host: str, port: int) -> None:
        self.calls.append((kind, host, str(port)))

    def __enter__(self) -> _FakeSmtp:
        return self

    def __exit__(self, *exc: object) -> None:
        return None

    def starttls(self, **kwargs: Any) -> None:
        self.calls.append(("starttls",))

    def close(self) -> None:
        self.calls.append(("close",))

    def login(self, user: str, password: str) -> None:
        self.calls.append(("login", user, password))

    def send_message(self, message: Any, to_addrs: Any = None) -> dict[str, Any]:
        self.calls.append(("send_message",))
        return {}


@pytest.fixture
def smtp_calls(monkeypatch: pytest.MonkeyPatch) -> list[tuple[str, ...]]:
    calls: list[tuple[str, ...]] = []
    _FakeSmtp.calls = calls
    monkeypatch.setattr("smtplib.SMTP", lambda host, port, **kw: _FakeSmtp("SMTP", host, port))
    monkeypatch.setattr(
        "smtplib.SMTP_SSL", lambda host, port, **kw: _FakeSmtp("SMTP_SSL", host, port)
    )
    # A stored (admin) host is resolved and pinned: the name answers one private relay address and
    # the pinned classes are replaced by the same recorder, which also notes the address used.
    _FakeSmtp.pins = []

    def _pinned(kind: str) -> Any:
        def _make(host: str, port: int, *, pinned_ip: str, **kw: Any) -> _FakeSmtp:
            _FakeSmtp.pins.append(pinned_ip)
            return _FakeSmtp(kind, host, port)

        return _make

    async def _dns(host: str, port: int) -> list[tuple[Any, Any, Any, str, tuple[str, int]]]:
        return [(socket.AF_INET, socket.SOCK_STREAM, 6, "", (RELAY_ADDRESS, port))]

    monkeypatch.setattr("dc_mail.smtp.PinnedSMTP", _pinned("SMTP"))
    monkeypatch.setattr("dc_mail.smtp.PinnedSmtpSsl", _pinned("SMTP_SSL"))
    monkeypatch.setattr("dc_mail.guards._system_resolver", _dns)
    return calls


def _app(fake_issuer: FakeIssuer, identity: httpx.AsyncClient, key_dir: Path) -> Any:
    return create_mail_app(
        MailSettings(
            smtp_host="env-relay.example.test",
            smtp_from="dc@example.test",
            mail_secret_key_dir=key_dir,
        ),
        AuthSettings(issuers=[fake_issuer.issuer_config()]),
        http_client=identity,
        authorizer_factory=lambda request: _Authorizer(),
    )


def _auth(fake_issuer: FakeIssuer) -> dict[str, str]:
    return {"Authorization": f"Bearer {fake_issuer.mint('notifier', ptype='service_account')}"}


async def test_a_stored_setup_sends_with_the_stored_destination_and_the_opened_password(
    fake_issuer: FakeIssuer,
    asgi_client: Client,
    key_dir: Path,
    mail_key: rsa.RSAPrivateKey,
    smtp_calls: list[tuple[str, ...]],
) -> None:
    app = _app(fake_issuer, _identity(_stored(mail_key)), key_dir)
    async with asgi_client(app) as client:
        response = await client.post(SEND, json=BODY, headers=_auth(fake_issuer))
    assert response.status_code == 200, response.text
    assert response.json() == {"accepted": 1, "refused": 0, "deferred": 0}
    assert smtp_calls == [
        ("SMTP", "relay.corp.example.test", "587"),
        ("starttls",),
        ("login", "mailer", PASSWORD),
        ("send_message",),
    ]
    assert _FakeSmtp.pins == [RELAY_ADDRESS]


async def test_a_tampered_destination_is_503_before_any_connection_and_nothing_is_logged(
    fake_issuer: FakeIssuer,
    asgi_client: Client,
    key_dir: Path,
    mail_key: rsa.RSAPrivateKey,
    smtp_calls: list[tuple[str, ...]],
) -> None:
    config = _stored(mail_key)
    config["smtp"] = {**STORED_SMTP, "host": "evil.example.test"}
    app = _app(fake_issuer, _identity(config), key_dir)
    async with asgi_client(app) as client:
        with capture_logs() as logs:
            response = await client.post(SEND, json=BODY, headers=_auth(fake_issuer))
    assert response.status_code == 503
    assert response.json()["type"] == "urn:dc:problem:mail-delivery-failed"
    assert response.json()["code"] == "secret-unreadable"
    assert smtp_calls == []
    failed = [e for e in logs if e["event"] == "mail_send_failed"]
    assert [e["outcome"] for e in failed] == ["secret-unreadable"]
    everything = repr(logs) + response.text
    for needle in ("evil.example", "corp.example", "a@example.test", PASSWORD, "mailer"):
        assert needle not in everything


async def test_an_empty_key_directory_keeps_the_default_path_and_refuses_a_stored_setup(
    fake_issuer: FakeIssuer,
    asgi_client: Client,
    tmp_path: Path,
    mail_key: rsa.RSAPrivateKey,
    smtp_calls: list[tuple[str, ...]],
) -> None:
    empty = tmp_path / "empty"
    empty.mkdir()
    headers = _auth(fake_issuer)
    async with asgi_client(
        _app(fake_issuer, _identity({"revision": 0, "provider": None}), empty)
    ) as client:
        default = await client.post(SEND, json=BODY, headers=headers)
    async with asgi_client(_app(fake_issuer, _identity(_stored(mail_key)), empty)) as client:
        stored = await client.post(SEND, json=BODY, headers=headers)
    assert default.status_code == 200
    assert smtp_calls[0] == ("SMTP", "env-relay.example.test", "25")
    assert stored.status_code == 503
    assert [c for c in smtp_calls if c[0] == "login"] == []


async def test_a_stored_graph_setup_goes_to_the_graph_transport_and_never_to_smtp(
    fake_issuer: FakeIssuer,
    asgi_client: Client,
    key_dir: Path,
    mail_key: rsa.RSAPrivateKey,
    smtp_calls: list[tuple[str, ...]],
) -> None:
    graph = {
        "tenant_id": "11111111-1111-1111-1111-111111111111",
        "client_id": "22222222-2222-2222-2222-222222222222",
        "mailbox": "no-reply@corp.example.test",
    }
    envelope = seal(
        mail_key.public_key(), "graph_client_secret", "graph-secret", destination_of("graph", graph)
    )
    config = {"revision": 1, "provider": "graph", "graph": graph, "secret": envelope}
    async with asgi_client(_app(fake_issuer, _identity(config), key_dir)) as client:
        response = await client.post(SEND, json=BODY, headers=_auth(fake_issuer))
    assert response.status_code == 503
    assert response.json()["type"] == "urn:dc:problem:mail-delivery-failed"
    assert response.json()["code"] == "graph-error"  # the slot refuses until Graph sending exists
    assert smtp_calls == []


def test_the_served_config_is_not_mutated_by_resolving(
    key_dir: Path, mail_key: rsa.RSAPrivateKey
) -> None:
    fetched = _fetched(_stored(mail_key))
    before = copy.deepcopy(fetched)
    resolve_effective(_settings(), fetched, PrivateKeyRing(key_dir))
    assert fetched == before
