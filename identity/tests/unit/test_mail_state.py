"""The write-only mail state: expiry levels, which setup is in force, secret states, guards."""

from __future__ import annotations

from datetime import UTC, date, datetime
from typing import Any

import pytest
from dc_core.problems import ProblemError
from dc_identity.mail_state import expiry_level, mail_facts, mail_state
from dc_identity.models import MailStatus, PlatformSecret
from dc_identity.platform_settings import (
    StoredSection,
    check_mail_import,
    mail_default_view,
    section_defaults,
    update_section,
)

pytestmark = pytest.mark.unit

TODAY = date(2026, 11, 28)
GUID_A = "11111111-1111-4111-8111-111111111111"
GUID_B = "22222222-2222-4222-8222-222222222222"
KID = "kid-current"


class _Result:
    def __init__(self, rows: list[Any]) -> None:
        self._rows = rows

    def scalars(self) -> _Result:
        return self

    def all(self) -> list[Any]:
        return self._rows

    def scalar_one_or_none(self) -> Any:
        return self._rows[0] if self._rows else None


class FakeSession:
    """Answers the two reads of ``mail_state`` without a database."""

    def __init__(self, secrets: list[PlatformSecret], status: MailStatus | None = None) -> None:
        self._secrets = secrets
        self._status = status

    async def execute(self, statement: Any) -> _Result:
        entity = statement.column_descriptions[0]["entity"]
        if entity is PlatformSecret:
            return _Result(self._secrets)
        return _Result([] if self._status is None else [self._status])


def secret(slot: str, kid: str = KID) -> PlatformSecret:
    return PlatformSecret(
        section="mail", name=slot, envelope={"v": 1, "kid": kid, "ct": "AAAA"}, generation=1
    )


def stored(value: dict[str, Any]) -> StoredSection:
    return StoredSection("mail", value, 1 if value else 0, None, None)


def facts_answer(mode: str = "open", **extra: Any) -> dict[str, dict[str, Any]]:
    smtp = {"host": "smtp.helm.example", "port": 587, "tls": "starttls", "username": "svc"}
    return {
        "mail": {
            "mail": {
                "mode": mode,
                "allowed_hosts": None,
                "allowed_ports": [25, 465, 587, 2525],
                "key_ids": [KID],
                "smtp": {**smtp, "password_set": True, **extra},
            }
        }
    }


SMTP_VALUE: dict[str, Any] = {
    "provider": "smtp",
    "smtp": {"host": "smtp.admin.example", "port": 465, "tls": "implicit", "username": "u"},
}


def graph_value(expires: str | None = None) -> dict[str, Any]:
    graph: dict[str, Any] = {
        "tenant_id": GUID_A,
        "client_id": GUID_B,
        "mailbox": "mail@example.com",
    }
    if expires is not None:
        graph["secret_expires_at"] = expires
    return {"provider": "graph", "graph": graph}


@pytest.mark.parametrize(
    ("days_left", "level"),
    [
        (365, "none"),
        (31, "none"),
        (30, "warning"),
        (8, "warning"),
        (7, "danger"),
        (1, "danger"),
        (0, "expired"),
        (-3, "expired"),
    ],
)
def test_expiry_level_follows_the_30_and_7_day_thresholds(days_left: int, level: str) -> None:
    assert expiry_level(days_left) == level


def test_facts_are_read_from_the_mail_about_and_malformed_ones_count_as_absent() -> None:
    facts = mail_facts(facts_answer("helm"))
    assert facts is not None
    assert facts.mode == "helm"
    assert facts.key_ids == {KID}
    assert facts.smtp.password_set is True
    assert mail_facts({}) is None  # the mail service did not answer
    assert mail_facts({"mail": {}}) is None  # no mail entry
    assert mail_facts({"mail": {"mail": "nope"}}) is None
    assert mail_facts({"mail": {"mail": {"mode": "wild"}}}) is None
    assert mail_facts({"contracts": {"mail": facts_answer()["mail"]["mail"]}}) is None


async def test_helm_management_wins_over_a_stored_setup_and_fills_the_helm_view() -> None:
    state = await mail_state(
        FakeSession([secret("smtp_password")]),  # type: ignore[arg-type]
        stored(SMTP_VALUE),
        mail_facts(facts_answer("helm")),
        TODAY,
    )
    assert state.source == "helm"
    assert state.managed_by_helm is True
    assert state.mailpit_evaluation is False
    assert state.active_method == "smtp"
    assert state.helm_smtp is not None
    assert (state.helm_smtp.host, state.helm_smtp.port, state.helm_smtp.password_set) == (
        "smtp.helm.example",
        587,
        True,
    )
    assert state.active_server is not None
    assert state.active_server.host == "smtp.helm.example"


async def test_mailpit_evaluation_overrides_a_stored_graph_setup_but_the_source_stays_admin() -> (
    None
):
    state = await mail_state(
        FakeSession([secret("graph_client_secret")]),  # type: ignore[arg-type]
        stored(graph_value()),
        mail_facts(facts_answer("mailpit", host="mailpit")),
        TODAY,
    )
    assert state.active_method == "mailpit"
    assert state.mailpit_evaluation is True
    assert state.source == "admin"
    assert state.helm_smtp is None
    assert state.active_server is not None
    assert state.active_server.kind == "smtp"


async def test_nothing_stored_and_open_mode_is_the_default_setup() -> None:
    state = await mail_state(
        FakeSession([]),  # type: ignore[arg-type]
        stored({}),
        mail_facts(facts_answer("open")),
        TODAY,
    )
    assert state.source == "default"
    assert state.active_method == "smtp"
    assert state.managed_by_helm is False
    assert state.mail_service_reachable is True
    assert state.active_server is not None
    assert (state.active_server.host, state.active_server.port) == ("smtp.helm.example", 587)
    assert state.secrets == {"smtp_password": "not-set", "graph_client_secret": "not-set"}
    assert (state.last_test, state.last_send, state.secret_expiry) == (None, None, None)


async def test_a_stored_smtp_setup_is_the_active_server() -> None:
    state = await mail_state(
        FakeSession([secret("smtp_password")]),  # type: ignore[arg-type]
        stored(SMTP_VALUE),
        mail_facts(facts_answer("open")),
        TODAY,
    )
    assert state.source == "admin"
    assert state.active_method == "smtp"
    assert state.active_server is not None
    assert (state.active_server.host, state.active_server.port, state.active_server.tls) == (
        "smtp.admin.example",
        465,
        "implicit",
    )
    assert state.secrets["smtp_password"] == "set"


async def test_a_default_with_no_known_host_has_no_active_server() -> None:
    answer = facts_answer("open")
    answer["mail"]["mail"]["smtp"]["host"] = None
    state = await mail_state(
        FakeSession([]),  # type: ignore[arg-type]
        stored({}),
        mail_facts(answer),
        TODAY,
    )
    assert state.active_server is None


async def test_a_stored_graph_setup_reports_its_mailbox_and_the_expiry_level() -> None:
    state = await mail_state(
        FakeSession([secret("graph_client_secret")]),  # type: ignore[arg-type]
        stored(graph_value("2026-12-03")),
        mail_facts(facts_answer("open")),
        TODAY,
    )
    assert state.active_method == "graph"
    assert state.active_server is not None
    assert (state.active_server.kind, state.active_server.mailbox) == ("graph", "mail@example.com")
    assert state.secret_expiry is not None
    assert (state.secret_expiry.days_left, state.secret_expiry.level) == (5, "danger")
    assert state.secret_expiry.expires_on == date(2026, 12, 3)


async def test_no_expiry_date_or_an_smtp_provider_reports_no_expiry() -> None:
    session = FakeSession([secret("graph_client_secret")])
    facts = mail_facts(facts_answer("open"))
    no_date = await mail_state(session, stored(graph_value()), facts, TODAY)  # type: ignore[arg-type]
    assert no_date.secret_expiry is None
    draft = {**SMTP_VALUE, "graph": graph_value("2026-12-03")["graph"]}
    smtp_active = await mail_state(session, stored(draft), facts, TODAY)  # type: ignore[arg-type]
    assert smtp_active.secret_expiry is None


async def test_a_secret_whose_key_id_the_mail_service_does_not_know_is_unreadable() -> None:
    state = await mail_state(
        FakeSession([secret("smtp_password", "kid-retired")]),  # type: ignore[arg-type]
        stored(SMTP_VALUE),
        mail_facts(facts_answer("open")),
        TODAY,
    )
    assert state.secrets == {"smtp_password": "unreadable", "graph_client_secret": "not-set"}


async def test_without_facts_a_stored_secret_counts_as_set_and_the_service_is_not_reachable() -> (
    None
):
    state = await mail_state(
        FakeSession([secret("smtp_password", "kid-retired")]),  # type: ignore[arg-type]
        stored(SMTP_VALUE),
        None,
        TODAY,
    )
    assert state.secrets["smtp_password"] == "set"
    assert state.mail_service_reachable is False
    assert state.managed_by_helm is False
    assert state.mailpit_evaluation is False
    assert state.source == "admin"
    assert state.active_server is not None
    assert state.active_server.host == "smtp.admin.example"


async def test_last_test_and_last_send_come_from_the_status_row_and_carry_codes_only() -> None:
    status = MailStatus(
        id=1,
        last_test_outcome="accepted",
        last_test_at=datetime(2026, 11, 27, 10, 0, tzinfo=UTC),
        last_test_by="local:abc",
        last_send_outcome=None,
        last_send_at=None,
    )
    state = await mail_state(
        FakeSession([], status),  # type: ignore[arg-type]
        stored({}),
        mail_facts(facts_answer()),
        TODAY,
    )
    assert state.last_test is not None
    assert (state.last_test.outcome, state.last_test.at) == (
        "accepted",
        datetime(2026, 11, 27, 10, 0, tzinfo=UTC),
    )
    assert state.last_send is None
    assert "local:abc" not in repr(state)


async def test_the_state_never_holds_an_envelope_or_a_key_id() -> None:
    state = await mail_state(
        FakeSession([secret("smtp_password")]),  # type: ignore[arg-type]
        stored(SMTP_VALUE),
        mail_facts(facts_answer()),
        TODAY,
    )
    text = repr(state)
    assert KID not in text
    assert "AAAA" not in text


async def test_a_stored_row_that_does_not_validate_is_shown_as_unset() -> None:
    state = await mail_state(
        FakeSession([]),  # type: ignore[arg-type]
        stored({"provider": "smtp"}),  # the chosen provider has no settings
        mail_facts(facts_answer()),
        TODAY,
    )
    assert state.source == "default"


def test_the_mail_default_view_is_the_mail_services_own_smtp_setup() -> None:
    view = mail_default_view({"mail": facts_answer()["mail"]["mail"]})
    assert view == {
        "provider": "smtp",
        "smtp": {
            "host": "smtp.helm.example",
            "port": 587,
            "tls": "starttls",
            "username": "svc",
            "password_set": True,
        },
        "graph": None,
    }
    assert mail_default_view({}) == {"provider": None, "smtp": None, "graph": None}
    assert section_defaults("mail", entra_tenant_ids=()) == {
        "provider": None,
        "smtp": None,
        "graph": None,
    }


async def test_the_generic_section_save_refuses_the_mail_section_before_touching_anything() -> None:
    with pytest.raises(ProblemError) as caught:
        await update_section(
            None,  # type: ignore[arg-type]
            None,  # type: ignore[arg-type]
            "mail",
            {"provider": None},
            if_match=None,
            entra_tenant_ids=(),
        )
    assert caught.value.status == 409
    assert caught.value.slug == "settings-dedicated-route"


@pytest.mark.parametrize(
    ("incoming", "pointer"),
    [
        ({**SMTP_VALUE, "provider": "graph", "graph": graph_value()["graph"]}, "provider"),
        ({"provider": "smtp", "smtp": {**SMTP_VALUE["smtp"], "host": "evil.example"}}, "smtp/host"),
        ({"provider": "smtp", "smtp": {**SMTP_VALUE["smtp"], "port": 25}}, "smtp/port"),
        ({"provider": "smtp", "smtp": {**SMTP_VALUE["smtp"], "tls": "starttls"}}, "smtp/tls"),
        ({"provider": "smtp", "smtp": {**SMTP_VALUE["smtp"], "username": "x"}}, "smtp/username"),
    ],
)
def test_an_import_cannot_change_a_bound_smtp_field(incoming: dict[str, Any], pointer: str) -> None:
    with pytest.raises(ProblemError) as caught:
        check_mail_import(SMTP_VALUE, incoming)
    assert caught.value.status == 422
    assert caught.value.slug == "settings-import-invalid"
    assert caught.value.extensions["errors"][0]["pointer"] == f"/sections/mail/{pointer}"
    assert "evil.example" not in str(caught.value.detail)


@pytest.mark.parametrize(
    ("field", "value"),
    [("tenant_id", GUID_B), ("client_id", GUID_A), ("mailbox", "other@example.com")],
)
def test_an_import_cannot_change_a_bound_graph_field(field: str, value: str) -> None:
    stored_value = graph_value()
    changed = {"provider": "graph", "graph": {**stored_value["graph"], field: value}}
    with pytest.raises(ProblemError) as caught:
        check_mail_import(stored_value, changed)
    assert caught.value.extensions["errors"][0]["pointer"] == f"/sections/mail/graph/{field}"


def test_an_import_may_change_only_the_expiry_date_and_null_fields_do_not_count() -> None:
    stored_value = {**graph_value(), "smtp": None}  # a stored row keeps its null fields
    check_mail_import(stored_value, graph_value("2027-01-31"))
    check_mail_import(stored_value, graph_value())
    check_mail_import({}, {})
    check_mail_import({"provider": None, "smtp": None, "graph": None}, {})
