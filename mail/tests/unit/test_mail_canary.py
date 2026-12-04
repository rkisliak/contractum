"""A secret that identity serves to mail inside an envelope leaves mail nowhere but the wire.

The canary is the plaintext of a sealed SMTP password and of a sealed Graph client secret. Across
an accepted send, a rejected credential, an unreadable envelope, a failed connection, a refused
Graph token and the About call, neither the canary nor its base64 may appear in a response (body or
headers), in a log line, or in anything mail reports back to identity.
"""

from __future__ import annotations

import base64
import logging
import uuid
from collections.abc import Callable
from contextlib import AbstractAsyncContextManager
from pathlib import Path
from typing import Any

import httpx
import pytest
from cryptography.hazmat.primitives.asymmetric import rsa
from dc_auth.testing import FakeIssuer
from dc_core.secret_box import destination_of, seal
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
from structlog.testing import capture_logs

pytestmark = pytest.mark.unit

type Client = Callable[..., AbstractAsyncContextManager[httpx.AsyncClient]]

ABOUT = "/internal/v1/about"


@pytest.fixture(scope="module")
def mail_key() -> rsa.RSAPrivateKey:
    return rsa.generate_private_key(public_exponent=65537, key_size=3072)


@pytest.fixture
def key_dir(tmp_path: Path, mail_key: rsa.RSAPrivateKey) -> Path:
    directory = tmp_path / "keys"
    directory.mkdir()
    (directory / "mail_secret_private.pem").write_bytes(pem(mail_key))
    return directory


def _needles(canary: str) -> list[str]:
    raw = canary.encode()
    return [
        canary,
        base64.b64encode(raw).decode(),
        base64.urlsafe_b64encode(raw).decode(),
        base64.b64encode(raw).decode().rstrip("="),
    ]


def _use(identity: FakeIdentity, config: dict[str, object], etag: str) -> None:
    identity.config, identity.etag = config, etag


async def _run_scenarios(
    asgi_client: Client,
    fake_issuer: FakeIssuer,
    key_dir: Path,
    key: rsa.RSAPrivateKey,
    canary: str,
    logs: list[Any] | None = None,
) -> tuple[list[httpx.Response], FakeIdentity]:
    """Run every scenario; structlog events of each request are appended to ``logs``.

    ``capture_logs`` is entered per request, after the app started: starting the app configures
    structlog and would drop a capture that was already active.
    """
    sink: list[Any] = [] if logs is None else logs

    identity = FakeIdentity(stored_smtp(key, canary), '"smtp-ok"')

    def microsoft(request: httpx.Request) -> httpx.Response:
        if request.url.host == "login.microsoftonline.com":
            return httpx.Response(200, json={"access_token": "graph-token", "expires_in": 3600})
        return httpx.Response(202)

    identity.other_handler = microsoft
    app = make_app(fake_issuer, identity.client(), key_dir)
    headers = auth(fake_issuer)
    responses: list[httpx.Response] = []
    async with asgi_client(app) as client:

        async def call(method: str, url: str, **kw: object) -> httpx.Response:
            with capture_logs() as events:
                response = await client.request(method, url, **kw)  # type: ignore[arg-type]
            sink.extend(events)
            return response

        # 1. accepted over SMTP
        responses.append(await call("POST", SEND, json=BODY, headers=headers))
        # 2. the server rejects the password
        FakeSmtp.refuse_passwords = frozenset({canary})
        _use(identity, stored_smtp(key, canary), '"smtp-rejected"')
        responses.append(await call("POST", SEND, json=BODY, headers=headers))
        FakeSmtp.refuse_passwords = frozenset()

        # 3. the connection fails after the login
        def reset(user: str, password: str) -> None:
            raise OSError(f"reset while sending with {password}")

        FakeSmtp.login_hooks = [reset]
        _use(identity, stored_smtp(key, canary), '"smtp-reset"')
        responses.append(await call("POST", SEND, json=BODY, headers=headers))
        FakeSmtp.login_hooks = []
        # 4. the envelope belongs to another destination
        tampered = stored_smtp(key, canary)
        tampered["smtp"] = {**STORED_SMTP, "host": "elsewhere.example.test"}
        _use(identity, tampered, '"smtp-tampered"')
        responses.append(await call("POST", SEND, json=BODY, headers=headers))
        # 5. Graph accepted
        _use(identity, stored_graph(key, canary), '"graph-ok"')
        responses.append(await call("POST", SEND, json=BODY, headers=headers))

        # 6. Graph refuses the token
        def refuse(request: httpx.Request) -> httpx.Response:
            return httpx.Response(401, json={"error": f"invalid secret {canary}"})

        identity.other_handler = refuse
        _use(identity, stored_graph(key, canary), '"graph-refused"')
        responses.append(await call("POST", SEND, json=BODY, headers=headers))
        # 7. Graph answers 500 with the canary in its body
        identity.other_handler = lambda request: httpx.Response(
            500 if request.url.host == "graph.microsoft.com" else 200,
            json={"access_token": "graph-token", "expires_in": 3600, "echo": canary},
        )
        _use(identity, stored_graph(key, canary), '"graph-500"')
        responses.append(await call("POST", SEND, json=BODY, headers=headers))
        # 8. the About call
        responses.append(await call("GET", ABOUT, headers=headers))
        await app.state.status_reporter.join()
    return responses, identity


def _everything(responses: list[httpx.Response], identity: FakeIdentity) -> str:
    parts = [r.text + repr(sorted(r.headers.items())) for r in responses]
    parts += [repr(identity.status_posts)]
    return "\n".join(parts)


async def test_the_canary_is_in_no_response_no_log_event_and_no_status_report(
    fake_issuer: FakeIssuer,
    asgi_client: Client,
    key_dir: Path,
    mail_key: rsa.RSAPrivateKey,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    install_fake_smtp(monkeypatch)
    canary = f"canary-mail-{uuid.uuid4()}"
    logs: list[Any] = []
    responses, identity = await _run_scenarios(
        asgi_client, fake_issuer, key_dir, mail_key, canary, logs
    )
    assert [r.status_code for r in responses] == [200, 503, 503, 503, 200, 503, 503, 200]
    assert [r.json().get("code") for r in responses[:7]] == [
        None,
        "credentials-rejected",
        "connection-failed",
        "secret-unreadable",
        None,
        "graph-token-refused",
        "graph-error",
    ]
    haystack = _everything(responses, identity) + repr(logs)
    for needle in _needles(canary):
        assert needle not in haystack
    # The canary really was in play: the sends used it.
    assert ("login", STORED_SMTP["username"], canary) in FakeSmtp.calls
    assert logs, "the scenarios must have logged something for this check to mean anything"


async def test_the_canary_is_not_printed_or_logged_through_the_standard_library_either(
    fake_issuer: FakeIssuer,
    asgi_client: Client,
    key_dir: Path,
    mail_key: rsa.RSAPrivateKey,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    caplog: pytest.LogCaptureFixture,
) -> None:
    install_fake_smtp(monkeypatch)
    canary = f"canary-mail-{uuid.uuid4()}"
    caplog.set_level(logging.DEBUG)
    responses, identity = await _run_scenarios(asgi_client, fake_issuer, key_dir, mail_key, canary)
    captured = capsys.readouterr()
    haystack = _everything(responses, identity) + captured.out + captured.err + caplog.text
    for needle in _needles(canary):
        assert needle not in haystack


def test_the_helper_needles_cover_the_usual_encodings() -> None:
    needles = _needles("canary-mail-x")
    assert needles[0] == "canary-mail-x"
    assert len(set(needles)) >= 3
    envelope = seal(
        rsa.generate_private_key(public_exponent=65537, key_size=3072).public_key(),
        "smtp_password",
        "canary-mail-x",
        destination_of("smtp", STORED_SMTP),
    )
    assert "canary-mail-x" not in repr(envelope)
