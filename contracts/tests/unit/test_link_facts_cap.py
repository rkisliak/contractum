"""Link facts stop at the wire cap, the link list never does (WR-04).

``_document_links`` reads every link of a gated document and answers facts for the first
``MAX_LINK_FACTS`` in document order; validation keys the rest as ``unverifiable``. A document over
the gate's ``MAX_REFS`` is 422 ``too-many-links``, never a shortened list.
"""

from __future__ import annotations

import uuid
from typing import Any

import pytest
from dc_contracts.link_facts import MAX_LINK_FACTS, _document_links
from dc_core.problems import ProblemError
from dc_odcs import MAX_REFS

pytestmark = pytest.mark.unit


def link(i: int) -> str:
    return f"https://dc.example/api/v1/contracts/contracts/{uuid.UUID(int=i)}"


def doc(count: int) -> dict[str, Any]:
    return {"authoritativeDefinitions": [{"url": link(i)} for i in range(count)]}


def test_250_links_give_the_first_200_in_document_order() -> None:
    links = _document_links(doc(250))
    assert len(links) == MAX_LINK_FACTS == 200
    assert [raw for raw, _, _ in links] == [link(i) for i in range(200)]
    assert links[0][1:] == ("contract_uuid", str(uuid.UUID(int=0)))


def test_a_gated_document_at_the_cap_never_raises() -> None:
    assert len(_document_links(doc(MAX_REFS))) == MAX_LINK_FACTS


def test_skipped_links_do_not_use_up_the_fact_cap() -> None:
    too_long = link(0) + "/" + "x" * 2048
    document = {
        "authoritativeDefinitions": [{"url": too_long}, *({"url": link(i)} for i in range(250))]
    }
    links = _document_links(document)
    assert len(links) == MAX_LINK_FACTS
    assert links[0][0] == link(0)


def test_an_ungated_document_over_the_cap_is_a_422() -> None:
    document = doc(MAX_REFS + 1)
    with pytest.raises(ProblemError) as excinfo:
        _document_links(document)
    assert (excinfo.value.status, excinfo.value.slug) == (422, "too-many-links")
