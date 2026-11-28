"""Helpers for tests that drive the mail route end to end with a fake identity and a fake SMTP.

Importable from a test module (``conftest.py`` puts this directory on ``sys.path``).
"""

from __future__ import annotations

import smtplib
import socket
from collections.abc import Callable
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
from dc_core.secret_box import destination_of, seal
from dc_mail.main import create_mail_app
from dc_mail.settings import MailSettings

SEND = "/internal/v1/mail/send"
CONFIG_PATH = "/internal/v1/settings/mail"
STATUS_PATH = "/internal/v1/settings/mail/status"
RELAY_ADDRESS = "10.20.30.40"
BODY = {"to": ["a@example.test"], "subject": "orders 2.3.0 deprecated", "text": "Line 1"}
STORED_SMTP: dict[str, Any] = {
    "host": "relay.corp.example.test",
    "port": 587,
    "tls": "starttls",
    "username": "mailer",
}
GRAPH: dict[str, Any] = {
    "tenant_id": "11111111-1111-1111-1111-111111111111",
    "client_id": "22222222-2222-2222-2222-222222222222",
    "mailbox": "no-reply@corp.example.test",
}


def pem(key: rsa.RSAPrivateKey) -> bytes:
    return key.private_bytes(
        serialization.Encoding.PEM,
        serialization.PrivateFormat.PKCS8,
        serialization.NoEncryption(),
    )


def stored_smtp(
    key: rsa.RSAPrivateKey, password: str, target: dict[str, Any] | None = None
) -> dict[str, Any]:
    """The config identity serves for a stored SMTP setup with ``password`` sealed in."""
    target = target or STORED_SMTP
    envelope = seal(key.public_key(), "smtp_password", password, destination_of("smtp", target))
    return {"revision": 3, "provider": "smtp", "smtp": target, "secret": envelope}


def stored_graph(key: rsa.RSAPrivateKey, secret: str) -> dict[str, Any]:
    envelope = seal(key.public_key(), "graph_client_secret", secret, destination_of("graph", GRAPH))
    return {"revision": 4, "provider": "graph", "graph": GRAPH, "secret": envelope}


class Authorizer:
    async def check(
        self, principal: Principal, permission: str, folder_id: Any = None, *, fresh: bool = False
    ) -> Decision:
        return Decision(outcome=Outcome.ALLOW)

    async def accessible_folders(self, principal: Principal, permission: str) -> FolderScope:
        return FolderScope(all=False)


class FakeIdentity:
    """A fake identity: the mail config route (ETag, 304) and the status route, with a record."""

    def __init__(self, config: dict[str, Any], etag: str = '"r1"') -> None:
        self.config = config
        self.etag = etag
        self.config_requests: list[dict[str, str]] = []
        self.status_posts: list[tuple[str, str]] = []
        self.config_status: int | None = None
        self.status_handler: Callable[[httpx.Request], httpx.Response] | None = None
        # Requests to any other host (the Graph token and sendMail endpoints).
        self.other_handler: Callable[[httpx.Request], httpx.Response] | None = None

    def handler(self, request: httpx.Request) -> httpx.Response:
        if self.other_handler is not None and request.url.host.endswith(
            ("microsoft.com", "microsoftonline.com")
        ):
            return self.other_handler(request)
        if request.url.path == CONFIG_PATH:
            self.config_requests.append(dict(request.headers))
            if self.config_status is not None:
                return httpx.Response(self.config_status)
            if request.headers.get("if-none-match") == self.etag:
                return httpx.Response(304, headers={"ETag": self.etag})
            return httpx.Response(200, json=self.config, headers={"ETag": self.etag})
        if request.url.path == STATUS_PATH:
            self.status_posts.append(
                (request.headers.get("authorization", ""), request.content.decode())
            )
            if self.status_handler is not None:
                return self.status_handler(request)
            return httpx.Response(204)
        return httpx.Response(200, json={"sections": {"notifications": {}}})

    def client(self) -> httpx.AsyncClient:
        return httpx.AsyncClient(transport=httpx.MockTransport(self.handler))


class FakeSmtp:
    """Stands in for smtplib.SMTP and SMTP_SSL: records what the send would have done."""

    calls: list[tuple[str, ...]] = []
    pins: list[str] = []
    login_hooks: list[Callable[[str, str], None]] = []
    refuse_passwords: frozenset[str] = frozenset()

    def __init__(self, kind: str, host: str, port: int) -> None:
        self.calls.append((kind, host, str(port)))

    def __enter__(self) -> FakeSmtp:
        return self

    def __exit__(self, *exc: object) -> None:
        return None

    def starttls(self, **kwargs: Any) -> None:
        self.calls.append(("starttls",))

    def close(self) -> None:
        self.calls.append(("close",))

    def login(self, user: str, password: str) -> None:
        self.calls.append(("login", user, password))
        for hook in self.login_hooks:
            hook(user, password)
        if password in self.refuse_passwords:
            raise smtplib.SMTPAuthenticationError(535, b"rejected")

    def send_message(self, message: Any, to_addrs: Any = None) -> dict[str, Any]:
        self.calls.append(("send_message",))
        return {}


def install_fake_smtp(monkeypatch: pytest.MonkeyPatch) -> list[tuple[str, ...]]:
    """Replace every SMTP class and the DNS lookup; returns the list of recorded calls."""
    calls: list[tuple[str, ...]] = []
    FakeSmtp.calls = calls
    FakeSmtp.pins = []
    FakeSmtp.login_hooks = []
    FakeSmtp.refuse_passwords = frozenset()
    monkeypatch.setattr("smtplib.SMTP", lambda host, port, **kw: FakeSmtp("SMTP", host, port))
    monkeypatch.setattr(
        "smtplib.SMTP_SSL", lambda host, port, **kw: FakeSmtp("SMTP_SSL", host, port)
    )

    def _pinned(kind: str) -> Any:
        def _make(host: str, port: int, *, pinned_ip: str, **kw: Any) -> FakeSmtp:
            FakeSmtp.pins.append(pinned_ip)
            return FakeSmtp(kind, host, port)

        return _make

    async def _dns(host: str, port: int) -> list[tuple[Any, Any, Any, str, tuple[str, int]]]:
        return [(socket.AF_INET, socket.SOCK_STREAM, 6, "", (RELAY_ADDRESS, port))]

    monkeypatch.setattr("dc_mail.smtp.PinnedSMTP", _pinned("SMTP"))
    monkeypatch.setattr("dc_mail.smtp.PinnedSMTP_SSL", _pinned("SMTP_SSL"))
    monkeypatch.setattr("dc_mail.guards._system_resolver", _dns)
    return calls


def make_app(
    fake_issuer: FakeIssuer,
    identity: httpx.AsyncClient,
    key_dir: Path,
    **settings: Any,
) -> Any:
    settings.setdefault("smtp_host", "env-relay.example.test")
    return create_mail_app(
        MailSettings(smtp_from="dc@example.test", mail_secret_key_dir=key_dir, **settings),
        AuthSettings(issuers=[fake_issuer.issuer_config()]),
        http_client=identity,
        authorizer_factory=lambda request: Authorizer(),
    )


def auth(fake_issuer: FakeIssuer) -> dict[str, str]:
    return {"Authorization": f"Bearer {fake_issuer.mint('notifier', ptype='service_account')}"}
