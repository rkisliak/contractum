"""The system resolver behind the save-time mail destination check (phase 17).

Every other test replaces it with a stub, so this one runs the real call once, on a name that
needs no network."""

from __future__ import annotations

import pytest
from dc_identity.mail_destination import _system_resolver

pytestmark = pytest.mark.unit


async def test_the_system_resolver_answers_the_loopback_name_with_stream_addresses() -> None:
    answers = await _system_resolver("localhost", 587)
    assert answers
    assert {sockaddr[1] for *_rest, sockaddr in answers} == {587}
    assert {sockaddr[0] for *_rest, sockaddr in answers} <= {"127.0.0.1", "::1"}
