"""The mail transport section models and the wire models of the mail setup (phase 17)."""

from __future__ import annotations

from typing import Any, get_args

import pytest
from dc_core.mail import (
    MAIL_CONFIG_PATH,
    MAIL_FAILURE_CODES,
    MAIL_STATUS_PATH,
    MailOutcome,
    MailSecretEnvelope,
    MailStatusIn,
    MailTransportConfigOut,
)
from dc_core.platform_settings import (
    RUNTIME_SECTIONS,
    SECTION_ORDER,
    SECTIONS,
    GraphTarget,
    MailTransportSettings,
    SmtpTarget,
)
from pydantic import ValidationError

pytestmark = pytest.mark.unit

SMTP: dict[str, Any] = {"host": "smtp.example.com", "port": 587, "tls": "starttls", "username": "u"}
GRAPH: dict[str, Any] = {
    "tenant_id": "11111111-1111-4111-8111-111111111111",
    "client_id": "22222222-2222-4222-8222-222222222222",
    "mailbox": "noreply@example.com",
}


def test_the_outcome_vocabulary_is_closed_and_the_failures_are_all_but_accepted() -> None:
    codes = get_args(MailOutcome)
    assert len(codes) == 18
    assert len(set(codes)) == 18
    assert "accepted" in codes
    assert MAIL_FAILURE_CODES == set(codes) - {"accepted"}
    assert MAIL_CONFIG_PATH == "/internal/v1/settings/mail"
    assert MAIL_STATUS_PATH == "/internal/v1/settings/mail/status"


def test_a_status_write_back_takes_a_code_and_nothing_else() -> None:
    assert MailStatusIn(outcome="accepted").outcome == "accepted"
    with pytest.raises(ValidationError):
        MailStatusIn.model_validate({"outcome": "the server said no"})
    with pytest.raises(ValidationError):
        MailStatusIn.model_validate({"outcome": "accepted", "detail": "x"})


def test_an_envelope_has_a_version_a_16_hex_kid_and_a_bounded_ciphertext() -> None:
    good = {"v": 1, "kid": "0123456789abcdef", "ct": "A" * 512}
    assert MailSecretEnvelope.model_validate(good).kid == "0123456789abcdef"
    for bad in (
        {**good, "v": 2},
        {**good, "kid": "0123456789ABCDEF"},
        {**good, "kid": "0123"},
        {**good, "ct": "A" * 601},
        {**good, "extra": 1},
    ):
        with pytest.raises(ValidationError):
            MailSecretEnvelope.model_validate(bad)


def test_the_transport_config_defaults_to_nothing_stored() -> None:
    empty = MailTransportConfigOut(revision=0)
    assert empty.model_dump() == {
        "revision": 0,
        "provider": None,
        "smtp": None,
        "graph": None,
        "secret": None,
    }


def test_the_mail_section_is_registered_but_never_a_runtime_section() -> None:
    assert SECTIONS["mail"] is MailTransportSettings
    assert "mail" not in RUNTIME_SECTIONS
    assert SECTION_ORDER.index("mail") == SECTION_ORDER.index("notifications") + 1


def test_an_smtp_target_normalises_the_host_and_refuses_unsafe_values() -> None:
    target = SmtpTarget.model_validate({**SMTP, "host": "SMTP.Example.COM."})
    assert target.host == "smtp.example.com"
    assert SmtpTarget.model_validate({**SMTP, "host": "192.0.2.10"}).host == "192.0.2.10"
    assert SmtpTarget.model_validate({**SMTP, "host": "2001:DB8::1"}).host == "2001:db8::1"
    assert SmtpTarget.model_validate({**SMTP, "username": "  user@example.com "}).username == (
        "user@example.com"
    )
    for field, value in (
        ("host", "bad host!"),
        ("host", ""),
        ("host", "."),
        ("host", "a" * 254),
        ("host", "smtp.example.123"),
        ("host", "smtp.exämple.com"),
        ("host", "smtp.example.com:587"),
        ("port", 0),
        ("port", 65536),
        ("port", "587"),
        ("tls", "none"),
        ("tls", "plain"),
        ("username", ""),
        ("username", "   "),
        ("username", "a" * 257),
        ("username", "bad\nname"),
    ):
        with pytest.raises(ValidationError):
            SmtpTarget.model_validate({**SMTP, field: value})
    with pytest.raises(ValidationError):
        SmtpTarget.model_validate({**SMTP, "password": "x"})  # no secret in a target


def test_a_validation_message_never_contains_the_input() -> None:
    with pytest.raises(ValidationError) as error:
        SmtpTarget.model_validate({**SMTP, "host": "secret-looking host!"})
    assert "secret-looking" not in error.value.errors()[0]["msg"]


def test_a_graph_target_needs_lowercase_guids_and_a_plain_mailbox() -> None:
    target = GraphTarget.model_validate({**GRAPH, "secret_expires_at": "2027-06-30"})
    assert str(target.secret_expires_at) == "2027-06-30"
    assert GraphTarget.model_validate(GRAPH).secret_expires_at is None
    for field, value in (
        ("tenant_id", "11111111-1111-4111-8111-11111111111G"),
        ("tenant_id", "ABCDEFAB-1111-4111-8111-111111111111"),
        ("client_id", "not-a-guid"),
        ("mailbox", "Name <a@example.com>"),
        ("mailbox", "no-at-sign"),
        ("secret_expires_at", "tomorrow"),
    ):
        with pytest.raises(ValidationError):
            GraphTarget.model_validate({**GRAPH, field: value})


def test_the_mail_section_needs_the_chosen_providers_target() -> None:
    assert MailTransportSettings().provider is None
    smtp = MailTransportSettings.model_validate({"provider": "smtp", "smtp": SMTP})
    assert smtp.model_dump(mode="json")["graph"] is None
    both = MailTransportSettings.model_validate({"provider": "graph", "smtp": SMTP, "graph": GRAPH})
    assert both.smtp is not None  # the inactive provider's target may stay as a draft
    for bad in ({"provider": "smtp"}, {"provider": "graph", "smtp": SMTP}, {"provider": "other"}):
        with pytest.raises(ValidationError):
            MailTransportSettings.model_validate(bad)
    with pytest.raises(ValidationError):
        MailTransportSettings.model_validate({"unknown": 1})
