"""Candidate helpers on their refusal paths, without a database.

The list cursor is strict (too long, another list's cursor and a non-canonical spelling are one
422 at ``/query/cursor``); a scope that cannot be read is a 503 and never an unfiltered answer; a
partition outside an evidence folder's chain has no chain; and a caller that sees no folder sees
no candidate.
"""

from __future__ import annotations

import base64
import uuid
from types import SimpleNamespace
from typing import Any

import pytest
from dc_auth.authorizer import AuthorizerUnavailable, FolderScope
from dc_contracts.glossary import candidates
from dc_core.problems import ProblemError

pytestmark = pytest.mark.unit

POSITION = uuid.UUID("019aaaaa-aaaa-7aaa-8aaa-aaaaaaaaaaaa")


def _b64(raw: str) -> str:
    return base64.urlsafe_b64encode(raw.encode()).decode("ascii").rstrip("=")


def _assert_invalid_cursor(raw: str) -> None:
    with pytest.raises(ProblemError) as caught:
        candidates.decode_cursor(raw)
    assert caught.value.status == 422
    assert caught.value.extensions["errors"] == [
        {"pointer": "/query/cursor", "detail": "cursor is not valid"}
    ]


def test_the_canonical_cursor_round_trips() -> None:
    assert candidates.decode_cursor(candidates.encode_cursor(POSITION)) == POSITION


@pytest.mark.parametrize(
    "raw",
    [
        "A" * (candidates.MAX_CURSOR_CHARS + 1),
        _b64(f"x:{POSITION}"),
        _b64(f"g:{str(POSITION).upper()}"),
    ],
    ids=["too-long", "another-list", "not-canonical"],
)
def test_a_cursor_that_is_not_the_canonical_one_is_refused(raw: str) -> None:
    _assert_invalid_cursor(raw)


def test_a_partition_outside_the_chain_has_no_chain() -> None:
    root, org, team = uuid.uuid4(), uuid.uuid4(), uuid.uuid4()
    assert candidates.partition_ancestors(uuid.uuid4(), [root, org, team]) is None
    assert candidates.partition_ancestors(org, [root, org, team]) == (root, org)


async def test_a_caller_that_sees_no_folder_sees_no_candidate() -> None:
    nothing = FolderScope(all=False)
    scopes = candidates.CandidateScopes(published=nothing, curate=nothing)
    session: Any = None  # never used: no query is issued without a visible folder
    assert await candidates.is_candidate_visible(session, scopes, uuid.uuid4()) is False


def _request(authorizer: object) -> Any:
    return SimpleNamespace(
        app=SimpleNamespace(state=SimpleNamespace(authorizer_factory=lambda _request: authorizer)),
        state=SimpleNamespace(principal=object()),
    )


class _Unavailable:
    async def accessible_folders(self, principal: object, permission: str) -> FolderScope:
        raise AuthorizerUnavailable("down")


class _NotAScope:
    async def accessible_folders(self, principal: object, permission: str) -> object:
        return {"all": True}


@pytest.mark.parametrize("authorizer", [_Unavailable(), _NotAScope()], ids=["down", "no-scope"])
async def test_a_scope_that_cannot_be_read_is_a_503(authorizer: object) -> None:
    request = _request(authorizer)
    with pytest.raises(ProblemError) as caught:
        await candidates.load_candidate_scopes(request)
    assert (caught.value.status, caught.value.slug) == (503, "service-unavailable")
