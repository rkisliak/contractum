"""Edges of the facts, the policy loader and the policy route helper that no other test reaches."""

from __future__ import annotations

import uuid
from types import SimpleNamespace
from typing import Any
from unittest.mock import AsyncMock

import pytest
from dc_auth.authorizer import Decision, Outcome
from dc_core.problems import ProblemError
from dc_odcs import MAX_TERM_BINDINGS
from dc_validation.api import glossary_policy
from dc_validation.facts import contract_facts, term_facts
from dc_validation.glossary import load_policy_rows

pytestmark = pytest.mark.unit

LINK = "https://dc.example/api/v1/contracts/contracts/0198aaaa-bbbb-7ccc-8ddd-eeeeeeeeeeee"


def test_a_link_under_a_mapping_key_that_is_not_text_gets_no_fact_key() -> None:
    # The pointer to it names the key as text, which the document does not hold: no key, no crash.
    document: dict[Any, Any] = {
        "authoritativeDefinitions": [{"type": "x", "url": LINK}],
        7: {"authoritativeDefinitions": [{"type": "x", "url": LINK + "-other"}]},
    }
    assert contract_facts(document, None) == {LINK: {"state": "unverifiable"}}


def test_a_document_over_the_binding_cap_is_422_too_many_links() -> None:
    properties = [
        {
            "name": f"c{index}",
            "authoritativeDefinitions": [
                {
                    "type": "x",
                    "url": f"https://dc.example/api/v1/glossary/terms/{uuid.UUID(int=index + 1)}"
                    "/versions/1",
                }
            ],
        }
        for index in range(MAX_TERM_BINDINGS + 1)
    ]
    document = {"schema": [{"name": "orders", "properties": properties}]}
    with pytest.raises(ProblemError) as caught:
        term_facts(document, None)
    assert (caught.value.status, caught.value.slug) == (422, "too-many-links")


async def test_no_folders_means_no_policy_rows_and_no_query() -> None:
    session = AsyncMock()
    assert await load_policy_rows(session, []) == []
    session.execute.assert_not_called()


def test_a_decision_without_folder_facts_is_the_uniform_404() -> None:
    decision = Decision(outcome=Outcome.ALLOW, folder=None)
    request = SimpleNamespace(method="GET", state=SimpleNamespace(decision=decision))
    with pytest.raises(ProblemError) as caught:
        glossary_policy._chain(request)
    assert (caught.value.status, caught.value.slug) == (404, "not-found")
