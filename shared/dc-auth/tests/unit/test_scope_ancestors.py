"""Ancestors of a scope: the oracle, the oracle-backed fake and the remote client.

Lower folders see their ancestors' glossary terms. The ancestors of a caller's scope come from the
folder tree only, never from grants on those ancestors, so a block flag cannot hide a ROOT or
Organization folder from a Team user, and no sibling or descendant outside the scope is returned.
"""

from __future__ import annotations

import json
from uuid import UUID

import httpx
import pytest
import respx
from dc_auth.authorizer import AncestorAuthorizer, AuthorizerUnavailable, FolderScope, Outcome
from dc_auth.authz_wire import AccessibleFoldersIn, AccessibleFoldersOut
from dc_auth.oracle import Grant, Tree, TreeFolder, ancestors_outside, folders_with, scope_ancestors
from dc_auth.principal import Principal
from dc_auth.remote import RemoteAuthorizer
from dc_auth.testing import OracleAuthorizer
from dc_core.http import make_client
from dc_core.problems import ProblemError
from hypothesis import given
from hypothesis import strategies as st
from pydantic import SecretStr

pytestmark = pytest.mark.unit

# root -> acme -> payments -> {ledger, fraud}; root -> globex -> retail -> shop
ROOT, ACME, PAYMENTS, LEDGER, FRAUD, GLOBEX, RETAIL, SHOP = (UUID(int=i) for i in range(1, 9))
TREE = Tree(
    {
        ROOT: TreeFolder(ROOT, None, "root"),
        ACME: TreeFolder(ACME, ROOT, "organization"),
        PAYMENTS: TreeFolder(PAYMENTS, ACME, "project"),
        LEDGER: TreeFolder(LEDGER, PAYMENTS, "team"),
        FRAUD: TreeFolder(FRAUD, PAYMENTS, "team"),
        GLOBEX: TreeFolder(GLOBEX, ROOT, "organization"),
        RETAIL: TreeFolder(RETAIL, GLOBEX, "project"),
        SHOP: TreeFolder(SHOP, RETAIL, "team"),
    }
)
ME = ("user", "me")
PERMISSION = "glossary:read-approved"
BASE = "http://identity:8000"
FOLDERS = f"{BASE}/internal/v1/authz/accessible-folders"
PRINCIPAL = Principal(
    id="me", type="user", display="Me", issuer="https://fake-issuer.test", subject="me",
    via="jwt", scopes=frozenset({"api"}),
)  # fmt: skip


def _grant(folder: UUID, role: str) -> Grant:
    return Grant(folder, "user", "me", role)


def _ancestors(grants: list[Grant], blocks: frozenset[UUID] = frozenset()) -> frozenset[UUID]:
    return scope_ancestors(TREE, blocks, grants, {ME}, PERMISSION)


def _scope(grants: list[Grant], blocks: frozenset[UUID] = frozenset()) -> frozenset[UUID]:
    return folders_with(TREE, blocks, grants, {ME}, PERMISSION)


def test_a_team_reader_sees_root_acme_and_payments_above_the_team() -> None:
    grants = [_grant(LEDGER, "team_reader")]
    assert _scope(grants) == {LEDGER}
    assert _ancestors(grants) == {ROOT, ACME, PAYMENTS}


def test_an_org_reader_sees_only_root_above_the_organization() -> None:
    grants = [_grant(ACME, "org_reader")]
    assert _scope(grants) == {ACME, PAYMENTS, LEDGER, FRAUD}
    assert _ancestors(grants) == {ROOT}


def test_a_global_admin_and_a_user_with_no_grant_have_no_ancestors() -> None:
    assert _ancestors([_grant(ROOT, "global_admin")]) == frozenset()
    assert _scope([]) == frozenset()
    assert _ancestors([]) == frozenset()


def test_a_block_flag_never_removes_root_or_acme_and_never_adds_a_sibling() -> None:
    grants = [_grant(LEDGER, "team_reader")]
    for blocks in ({PAYMENTS}, {ACME}, {ACME, LEDGER}, {LEDGER}):
        ancestors = _ancestors(grants, frozenset(blocks))
        assert ancestors == {ROOT, ACME, PAYMENTS}, blocks
        assert FRAUD not in ancestors
        assert GLOBEX not in ancestors


def test_a_global_reader_cut_by_a_blocked_org_sees_the_blocked_folders_above_its_grant() -> None:
    # all minus the acme subtree, plus ledger granted inside it: acme and payments are ancestors
    grants = [_grant(ROOT, "global_reader"), _grant(LEDGER, "team_reader")]
    blocks = frozenset({ACME})
    scope = _scope(grants, blocks)
    assert scope == {ROOT, GLOBEX, RETAIL, SHOP, LEDGER}
    assert _ancestors(grants, blocks) == {ACME, PAYMENTS}


def test_ancestors_never_include_a_folder_the_scope_covers() -> None:
    grants = [_grant(PAYMENTS, "project_editor"), _grant(LEDGER, "team_reader")]
    assert _ancestors(grants) == {ROOT, ACME}
    assert ancestors_outside(TREE, {PAYMENTS, LEDGER, ROOT}) == {ACME}


FOLDERS_ALL = tuple(TREE.folders)
ROLES = ("global_admin", "global_reader", "org_reader", "project_editor", "team_reader", "consumer")


@given(
    grants=st.lists(
        st.builds(_grant, st.sampled_from(FOLDERS_ALL), st.sampled_from(ROLES)), max_size=6
    ),
    blocks=st.frozensets(st.sampled_from((ACME, GLOBEX, LEDGER, FRAUD, SHOP))),
)
def test_ancestors_are_exactly_the_tree_ancestors_of_the_scope_outside_it(
    grants: list[Grant], blocks: frozenset[UUID]
) -> None:
    scope = _scope(grants, blocks)
    ancestors = _ancestors(grants, blocks)
    assert not ancestors & scope
    for folder in scope:
        assert set(TREE.chain(folder)) <= scope | ancestors
    for ancestor in ancestors:  # never a sibling or a descendant: above some scope folder
        assert any(ancestor in TREE.chain(folder) for folder in scope)


async def test_the_oracle_fake_answers_the_same_scope_and_ancestors() -> None:
    fake = OracleAuthorizer(TREE, grants=[_grant(LEDGER, "team_reader")])
    assert isinstance(fake, AncestorAuthorizer)
    scope, ancestors = await fake.accessible_folders_with_ancestors(PRINCIPAL, PERMISSION)
    assert scope == FolderScope(all=False, folder_ids=frozenset({LEDGER}))
    assert ancestors == {ROOT, ACME, PAYMENTS}
    assert await fake.accessible_folders(PRINCIPAL, PERMISSION) == scope
    allowed = await fake.check(PRINCIPAL, PERMISSION, LEDGER)
    assert allowed.outcome is Outcome.ALLOW
    assert allowed.folder is not None
    assert allowed.folder.ancestor_ids == (ROOT, ACME, PAYMENTS, LEDGER)
    assert allowed.folder.organization_id == ACME
    refused = await fake.check(PRINCIPAL, PERMISSION, FRAUD)
    assert refused.outcome is Outcome.NOT_FOUND
    assert refused.folder is None


async def test_the_oracle_fake_fails_closed_in_an_outage() -> None:
    fake = OracleAuthorizer(TREE, grants=[_grant(LEDGER, "team_reader")], outage=True)
    with pytest.raises(AuthorizerUnavailable):
        await fake.accessible_folders_with_ancestors(PRINCIPAL, PERMISSION)
    with pytest.raises(AuthorizerUnavailable):
        await fake.check(PRINCIPAL, PERMISSION, LEDGER)


def _remote(http: httpx.AsyncClient) -> RemoteAuthorizer:
    return RemoteAuthorizer(http, base_url=BASE, bearer=SecretStr("tok-123"), timeout_s=2.0)


async def test_the_remote_client_asks_for_ancestors_and_maps_the_answer() -> None:
    http = make_client()
    with respx.mock() as router:
        route = router.post(FOLDERS).respond(
            json={
                "all": False,
                "folder_ids": [str(LEDGER)],
                "excluded_subtrees": [],
                "ancestor_ids": [str(ROOT), str(ACME), str(PAYMENTS)],
            }
        )
        authz = _remote(http)
        assert isinstance(authz, AncestorAuthorizer)
        scope, ancestors = await authz.accessible_folders_with_ancestors(PRINCIPAL, PERMISSION)
    await http.aclose()
    assert scope.folder_ids == {LEDGER}
    assert ancestors == {ROOT, ACME, PAYMENTS}
    body = json.loads(route.calls.last.request.content)
    assert body == {"permission": PERMISSION, "include_ancestors": True}
    assert "principal" not in body
    assert route.calls.last.request.headers["authorization"] == "Bearer tok-123"


@pytest.mark.parametrize(
    "answer",
    [
        httpx.Response(500, json={"title": "boom"}),
        httpx.Response(503),
        httpx.Response(429),
        httpx.Response(200, content=b"not json"),
        httpx.Response(200, json={"all": False, "ancestor_ids": ["not-a-uuid"]}),
    ],
)
async def test_an_identity_problem_on_the_ancestors_call_is_unavailable(
    answer: httpx.Response,
) -> None:
    http = make_client()
    with respx.mock() as router:
        router.post(FOLDERS).mock(return_value=answer)
        remote = _remote(http)
        with pytest.raises(AuthorizerUnavailable):
            await remote.accessible_folders_with_ancestors(PRINCIPAL, PERMISSION)
    await http.aclose()


async def test_a_timeout_on_the_ancestors_call_is_unavailable() -> None:
    http = make_client()
    with respx.mock() as router:
        router.post(FOLDERS).mock(side_effect=httpx.ReadTimeout("slow"))
        remote = _remote(http)
        with pytest.raises(AuthorizerUnavailable):
            await remote.accessible_folders_with_ancestors(PRINCIPAL, PERMISSION)
    await http.aclose()


async def test_identity_401_on_the_ancestors_call_stays_an_answer_about_the_caller() -> None:
    http = make_client()
    with respx.mock() as router:
        router.post(FOLDERS).respond(401)
        remote = _remote(http)
        with pytest.raises(ProblemError) as raised:
            await remote.accessible_folders_with_ancestors(PRINCIPAL, PERMISSION)
    await http.aclose()
    assert raised.value.status == 401


def test_the_wire_defaults_keep_the_old_shapes() -> None:
    assert AccessibleFoldersIn(permission="folder:read").include_ancestors is False
    old = AccessibleFoldersOut.model_validate_json('{"all":false,"folder_ids":[]}')
    assert old.ancestor_ids == []
