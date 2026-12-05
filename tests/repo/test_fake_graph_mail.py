"""The compose fake Graph accepts the mail app and records ``sendMail`` for read-back.

The app is loaded by path (it is not a package) with its own client ids and secret files in a
temporary directory, then driven with FastAPI's TestClient.
"""

from __future__ import annotations

import importlib.util
import logging
import sys
from collections.abc import Iterator
from pathlib import Path
from types import ModuleType

import pytest
from fastapi.testclient import TestClient

pytestmark = pytest.mark.unit

APP = Path(__file__).resolve().parents[2] / "infra" / "fake-graph" / "app.py"
DIRECTORY = APP.parent / "directory.json"
TENANT = "11111111-2222-4333-8444-555555555555"
DIRECTORY_CLIENT = "identity-graph-dev"
MAIL_CLIENT = "7c1e5d2a-4b8f-4a36-9e0d-3f2a6b1c8d54"
DIRECTORY_SECRET = "directory-secret-canary-91ab"  # noqa: S105 - test value
MAIL_SECRET = "mail-secret-canary-3d7e"  # noqa: S105 - test value
MAILBOX = "sender@dev.example"
SEND = f"/v1.0/users/{MAILBOX}/sendMail"


def _body(**overrides: object) -> dict[str, object]:
    message: dict[str, object] = {
        "subject": "Hello ü 契約",
        "body": {"contentType": "Text", "content": "Body text"},
        "toRecipients": [
            {"emailAddress": {"address": "b@example.test"}},
            {"emailAddress": {"address": "a@example.test"}},
        ],
        "from": {"emailAddress": {"address": MAILBOX, "name": "Contractum"}},
    }
    message.update(overrides)
    return {"message": message, "saveToSentItems": True}


@pytest.fixture
def fake(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[ModuleType]:
    (tmp_path / "graph_client_secret").write_text(DIRECTORY_SECRET + "\n", encoding="utf-8")
    (tmp_path / "mail_graph_client_secret").write_text(MAIL_SECRET + "\n", encoding="utf-8")
    monkeypatch.setenv("FAKE_GRAPH_DIRECTORY", str(DIRECTORY))
    monkeypatch.setenv("FAKE_GRAPH_CLIENT_ID", DIRECTORY_CLIENT)
    monkeypatch.setenv("FAKE_GRAPH_SECRET_FILE", str(tmp_path / "graph_client_secret"))
    monkeypatch.setenv("FAKE_GRAPH_MAIL_CLIENT_ID", MAIL_CLIENT)
    monkeypatch.setenv("FAKE_GRAPH_MAIL_SECRET_FILE", str(tmp_path / "mail_graph_client_secret"))
    spec = importlib.util.spec_from_file_location("fake_graph_mail_app", APP)
    assert spec is not None
    assert spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules["fake_graph_mail_app"] = module
    spec.loader.exec_module(module)
    try:
        yield module
    finally:
        sys.modules.pop("fake_graph_mail_app", None)


@pytest.fixture
def client(fake: ModuleType) -> TestClient:
    return TestClient(fake.app)


def _token(client: TestClient, client_id: str, secret: str, tenant: str = TENANT) -> str:
    response = client.post(
        f"/{tenant}/oauth2/v2.0/token",
        data={
            "grant_type": "client_credentials",
            "client_id": client_id,
            "client_secret": secret,
            "scope": "https://graph.microsoft.com/.default",
        },
    )
    assert response.status_code == 200, response.text
    token = response.json()["access_token"]
    assert isinstance(token, str)
    return token


def _mail_token(client: TestClient) -> str:
    return _token(client, MAIL_CLIENT, MAIL_SECRET)


def _send(client: TestClient, token: str, body: object | None = None) -> object:
    return client.post(SEND, json=_body() if body is None else body, headers=_auth(token))


def _auth(token: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {token}"}


def test_the_mail_app_gets_its_own_token_distinct_from_the_directory_one(
    client: TestClient,
) -> None:
    mail = _mail_token(client)
    directory = _token(client, DIRECTORY_CLIENT, DIRECTORY_SECRET)
    assert mail != directory


@pytest.mark.parametrize(
    ("client_id", "secret", "tenant"),
    [
        (MAIL_CLIENT, DIRECTORY_SECRET, TENANT),
        (DIRECTORY_CLIENT, MAIL_SECRET, TENANT),
        (MAIL_CLIENT, "wrong", TENANT),
        ("someone-else", MAIL_SECRET, TENANT),
        (MAIL_CLIENT, MAIL_SECRET, "99999999-2222-4333-8444-555555555555"),
        ("", "", TENANT),
    ],
)
def test_credentials_are_checked_as_a_pair_per_app_and_per_tenant(
    client: TestClient, client_id: str, secret: str, tenant: str
) -> None:
    response = client.post(
        f"/{tenant}/oauth2/v2.0/token",
        data={
            "grant_type": "client_credentials",
            "client_id": client_id,
            "client_secret": secret,
        },
    )
    assert response.status_code == 401
    assert response.json()["error"] == "invalid_client"


def test_a_wrong_grant_type_is_refused(client: TestClient) -> None:
    response = client.post(
        f"/{TENANT}/oauth2/v2.0/token",
        data={"grant_type": "password", "client_id": MAIL_CLIENT, "client_secret": MAIL_SECRET},
    )
    assert response.status_code == 401


def test_the_mail_app_is_unknown_when_no_mail_client_id_is_configured(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, fake: ModuleType
) -> None:
    monkeypatch.setattr(fake, "MAIL_CLIENT_ID", "")
    response = TestClient(fake.app).post(
        f"/{TENANT}/oauth2/v2.0/token",
        data={"grant_type": "client_credentials", "client_id": "", "client_secret": MAIL_SECRET},
    )
    assert response.status_code == 401


def test_a_missing_secret_file_refuses_every_token_request(
    client: TestClient, fake: ModuleType, tmp_path: Path
) -> None:
    (tmp_path / "mail_graph_client_secret").unlink()
    response = client.post(
        f"/{TENANT}/oauth2/v2.0/token",
        data={
            "grant_type": "client_credentials",
            "client_id": MAIL_CLIENT,
            "client_secret": "",
        },
    )
    assert response.status_code == 401


def test_send_mail_with_the_mail_token_is_a_202_and_is_recorded_for_read_back(
    client: TestClient,
) -> None:
    response = client.post(SEND, json=_body(), headers=_auth(_mail_token(client)))
    assert response.status_code == 202
    assert response.content == b""
    assert client.get("/_fake/mail/sent").json() == [
        {
            "mailbox": MAILBOX,
            "toRecipients": ["b@example.test", "a@example.test"],
            "subject": "Hello ü 契約",
            "body": "Body text",
            "saveToSentItems": True,
            "from": {"address": MAILBOX, "name": "Contractum"},
        }
    ]


def test_save_to_sent_items_defaults_to_true_and_false_is_recorded(client: TestClient) -> None:
    token = _mail_token(client)
    no_flag = _body()
    del no_flag["saveToSentItems"]
    assert client.post(SEND, json=no_flag, headers=_auth(token)).status_code == 202
    off = _body()
    off["saveToSentItems"] = False
    assert client.post(SEND, json=off, headers=_auth(token)).status_code == 202
    assert [m["saveToSentItems"] for m in client.get("/_fake/mail/sent").json()] == [True, False]


def test_a_message_without_a_from_is_recorded_with_an_empty_sender(client: TestClient) -> None:
    body = _body()
    del body["message"]["from"]  # type: ignore[attr-defined]
    assert client.post(SEND, json=body, headers=_auth(_mail_token(client))).status_code == 202
    (sent,) = client.get("/_fake/mail/sent").json()
    assert sent["from"] == {"address": None, "name": None}


def test_the_directory_token_is_refused_by_send_mail_and_the_mail_token_by_the_directory(
    client: TestClient,
) -> None:
    directory = _token(client, DIRECTORY_CLIENT, DIRECTORY_SECRET)
    assert client.post(SEND, json=_body(), headers=_auth(directory)).status_code == 401
    mail = _mail_token(client)
    assert client.get("/v1.0/users/anything", headers=_auth(mail)).status_code == 401
    assert client.get("/v1.0/users", headers=_auth(mail)).status_code == 401
    assert client.get("/_fake/mail/sent").json() == []


@pytest.mark.parametrize("header", [None, "", "Bearer", "Basic abc", "Bearer wrong"])
def test_send_mail_needs_the_bearer(client: TestClient, header: str | None) -> None:
    headers = {} if header is None else {"Authorization": header}
    assert client.post(SEND, json=_body(), headers=headers).status_code == 401


@pytest.mark.parametrize(
    "body",
    [
        [],
        {},
        {"message": []},
        _body(subject=3),
        _body(toRecipients=[]),
        _body(toRecipients="a@example.test"),
        _body(toRecipients=[{"emailAddress": {}}]),
        _body(toRecipients=["a@example.test"]),
        _body(body={"contentType": "Rtf", "content": "x"}),
        _body(body={"contentType": "Text", "content": 1}),
        _body(body="text"),
        _body(**{"from": "me"}),
        _body(**{"from": {"emailAddress": "me"}}),
        {**_body(), "saveToSentItems": "yes"},
    ],
)
def test_a_malformed_body_is_a_400_and_nothing_is_recorded(
    client: TestClient, body: object
) -> None:
    response = client.post(SEND, json=body, headers=_auth(_mail_token(client)))
    assert response.status_code == 400
    assert client.get("/_fake/mail/sent").json() == []


def test_a_body_that_is_not_json_is_a_400(client: TestClient) -> None:
    response = client.post(SEND, content=b"not json", headers=_auth(_mail_token(client)))
    assert response.status_code == 400


def test_mode_429_answers_once_with_retry_after_then_works(client: TestClient) -> None:
    token = _mail_token(client)
    assert client.post("/_fake/mail/mode", json={"mode": "429"}).json()["mode"] == "429"
    throttled = client.post(SEND, json=_body(), headers=_auth(token))
    assert throttled.status_code == 429
    assert throttled.headers["retry-after"] == "1"
    assert client.post(SEND, json=_body(), headers=_auth(token)).status_code == 202


def test_mode_401_once_answers_one_401_then_works(client: TestClient) -> None:
    token = _mail_token(client)
    client.post("/_fake/mail/mode", json={"mode": "401-once"})
    assert client.post(SEND, json=_body(), headers=_auth(token)).status_code == 401
    assert client.post(SEND, json=_body(), headers=_auth(token)).status_code == 202
    assert len(client.get("/_fake/mail/sent").json()) == 1


@pytest.mark.parametrize(("mode", "status"), [("403", 403), ("500", 500)])
def test_modes_403_and_500_stay_until_changed(client: TestClient, mode: str, status: int) -> None:
    token = _mail_token(client)
    client.post("/_fake/mail/mode", json={"mode": mode})
    for _ in range(2):
        assert client.post(SEND, json=_body(), headers=_auth(token)).status_code == status
    assert client.get("/_fake/mail/sent").json() == []
    client.post("/_fake/mail/mode", json={"mode": "ok"})
    assert client.post(SEND, json=_body(), headers=_auth(token)).status_code == 202


def test_a_bad_bearer_does_not_use_up_a_one_shot_mode(client: TestClient) -> None:
    client.post("/_fake/mail/mode", json={"mode": "429"})
    assert client.post(SEND, json=_body(), headers=_auth("wrong")).status_code == 401
    assert client.post(SEND, json=_body(), headers=_auth(_mail_token(client))).status_code == 429


@pytest.mark.parametrize("body", [{"mode": "teapot"}, {}, [], {"mode": 5}])
def test_an_unknown_mode_is_refused_and_changes_nothing(client: TestClient, body: object) -> None:
    assert client.post("/_fake/mail/mode", json=body).status_code == 400
    assert client.post(SEND, json=_body(), headers=_auth(_mail_token(client))).status_code == 202


def test_reset_clears_the_sent_messages_and_the_mode(client: TestClient) -> None:
    token = _mail_token(client)
    client.post(SEND, json=_body(), headers=_auth(token))
    client.post("/_fake/mail/mode", json={"mode": "500"})
    assert client.post("/_fake/reset").status_code == 200
    assert client.get("/_fake/mail/sent").json() == []
    assert client.post(SEND, json=_body(), headers=_auth(token)).status_code == 202


def test_the_directory_routes_still_answer_the_directory_app(client: TestClient) -> None:
    token = _token(client, DIRECTORY_CLIENT, DIRECTORY_SECRET)
    assert client.get("/v1.0/users", headers=_auth(token)).status_code == 200


def test_neither_secret_nor_any_token_reaches_the_logs_or_a_response_body(
    client: TestClient, caplog: pytest.LogCaptureFixture, capfd: pytest.CaptureFixture[str]
) -> None:
    caplog.set_level(logging.DEBUG)
    token = _mail_token(client)
    client.post(SEND, json=_body(), headers=_auth(token))
    refused = client.post(
        f"/{TENANT}/oauth2/v2.0/token",
        data={"grant_type": "client_credentials", "client_id": MAIL_CLIENT, "client_secret": "x"},
    )
    client.post("/_fake/mail/mode", json={"mode": "403"})
    forbidden = client.post(SEND, json=_body(), headers=_auth(token))
    seen = caplog.text + "".join(capfd.readouterr()) + refused.text + forbidden.text
    for private in (MAIL_SECRET, DIRECTORY_SECRET, token):
        assert private not in seen
