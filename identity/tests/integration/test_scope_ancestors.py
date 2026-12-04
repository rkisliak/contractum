"""Ancestors of a scope: identity's SQL equals ``dc_auth.oracle.scope_ancestors``.

``accessible-folders`` with ``include_ancestors`` also answers the ancestor ids of every folder in
the caller's scope, read off the folder tree, so lower folders can see their ancestors' glossary
terms. Hypothesis draws trees, block flags, group membership and grants (inserted by SQL, so level
binding is bypassed on purpose) and compares the SQL with the oracle. Without the flag the route
answers exactly its old shape.
"""

from __future__ import annotations

import asyncio
import os
import uuid
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from typing import Any

import httpx
import psycopg
import pytest
from dc_auth.oracle import Grant, Tree, TreeFolder, folders_with, scope_ancestors
from dc_auth.principal import Principal
from dc_auth.remote import RemoteAuthorizer
from dc_auth.roles import Role
from dc_core.db import make_async_engine, make_session_factory
from dc_core.migrations import run_alembic
from dc_identity.authz import LocalAuthorizer
from dc_identity.migrate import SCRIPT_LOCATION, VERSION_TABLE
from hypothesis import HealthCheck, given, settings
from hypothesis import strategies as st
from pydantic import SecretStr

pytestmark = pytest.mark.integration

_HEALTH = [HealthCheck.function_scoped_fixture, HealthCheck.too_slow]
_EXAMPLES = 150 if os.environ.get("HYPOTHESIS_PROFILE") == "ci" else 40
USER = "fake:u1"
OTHER = "fake:u2"
PERMISSIONS = ("glossary:read-approved", "glossary:read", "folder:read", "contract:create")
ROLES = tuple(str(role) for role in Role if role != Role.NOTIFIER)
FOLDERS = "/internal/v1/authz/accessible-folders"
AdminFlow = Callable[[Any, Any], Awaitable[str]]


@dataclass(frozen=True)
class Scenario:
    shape: tuple[tuple[int, ...], ...]  # per org: teams per project
    blocks: frozenset[int]
    in_group: bool  # USER is a member of the one local group
    grants: tuple[tuple[int, str, str], ...]  # (folder index, grantee, role); grantee user or group

    def folders(self) -> tuple[tuple[str, int | None, str], ...]:
        """``(kind, parent index, path)`` per folder, parents first."""
        out: list[tuple[str, int | None, str]] = [("root", None, "root")]
        for o, projects in enumerate(self.shape):
            org = len(out)
            out.append(("organization", 0, f"root.o{o}"))
            for p, teams in enumerate(projects):
                project = len(out)
                out.append(("project", org, f"root.o{o}.p{p}"))
                out.extend(("team", project, f"root.o{o}.p{p}.t{t}") for t in range(teams))
        return tuple(out)


@st.composite
def scenarios(draw: st.DrawFn) -> Scenario:
    shape = tuple(
        tuple(draw(st.integers(1, 2)) for _ in range(draw(st.integers(1, 2))))
        for _ in range(draw(st.integers(1, 3)))
    )
    probe = Scenario(shape, frozenset(), False, ())
    kinds = [kind for kind, _, _ in probe.folders()]
    blockable = [i for i, kind in enumerate(kinds) if kind in ("organization", "team")]
    blocks = draw(st.frozensets(st.sampled_from(blockable)))
    grants = draw(
        st.lists(
            st.tuples(
                st.integers(0, len(kinds) - 1),
                st.sampled_from((USER, OTHER, "group")),
                st.sampled_from(ROLES),
            ),
            unique=True,
            max_size=8,
        )
    )
    return Scenario(shape, blocks, draw(st.booleans()), tuple(sorted(grants)))


def _sync_url(db_url: str) -> str:
    return db_url.replace("postgresql+psycopg://", "postgresql://")


def load(db_url: str, scenario: Scenario) -> tuple[Tree, frozenset[uuid.UUID], list[Grant], Any]:
    folders = scenario.folders()
    ids = [uuid.uuid4() for _ in folders]
    group_id = uuid.uuid4()
    audit = ("system:test", "system:test")
    with psycopg.connect(_sync_url(db_url), autocommit=True) as conn:
        conn.execute(
            "TRUNCATE folder, role_assignments, group_members, local_groups, entra_registrations, "
            "entra_users, service_accounts, api_credentials"
        )
        for index, (kind, parent, path) in enumerate(folders):
            conn.execute(
                "INSERT INTO folder (id, parent_id, kind, slug, display_name, path, "
                "block_inheritance, created_by, updated_by) "
                "VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s)",
                (
                    ids[index],
                    None if parent is None else ids[parent],
                    kind,
                    path.rsplit(".", 1)[-1],
                    path,
                    path,
                    index in scenario.blocks,
                    *audit,
                ),
            )
        conn.execute(
            "INSERT INTO local_groups (id, owner_folder_id, name, created_by, updated_by) "
            "VALUES (%s, %s, 'ancestors', %s, %s)",
            (group_id, ids[0], *audit),
        )
        if scenario.in_group:
            conn.execute(
                "INSERT INTO group_members (group_id, member_type, member_id, created_by, "
                "updated_by) VALUES (%s, 'user', %s, %s, %s)",
                (group_id, USER, *audit),
            )
        grants: list[Grant] = []
        for index, grantee, role in scenario.grants:
            ptype, pid = ("local_group", str(group_id)) if grantee == "group" else ("user", grantee)
            conn.execute(
                "INSERT INTO role_assignments (folder_id, principal_type, principal_id, role, "
                "created_by, updated_by) VALUES (%s, %s, %s, %s, %s, %s)",
                (ids[index], ptype, pid, role, *audit),
            )
            grants.append(Grant(ids[index], ptype, pid, role))
    tree = Tree(
        {
            ids[i]: TreeFolder(ids[i], None if parent is None else ids[parent], kind)
            for i, (kind, parent, _) in enumerate(folders)
        }
    )
    grantees = {("user", USER)} | ({("local_group", str(group_id))} if scenario.in_group else set())
    return tree, frozenset(ids[i] for i in scenario.blocks), grants, grantees


def _principal(user: str) -> Principal:
    subject = user.split(":", 1)[1]
    return Principal(
        id=user, type="user", display=subject, issuer="test", subject=subject, via="jwt",
        scopes=frozenset({"api"}),
    )  # fmt: skip


async def assert_matches_oracle(db_url: str, scenario: Scenario) -> None:
    tree, blocks, grants, grantees = load(db_url, scenario)
    engine = make_async_engine(db_url)
    try:
        authorizer = LocalAuthorizer(make_session_factory(engine))
        for permission in PERMISSIONS:
            scope, ancestors = await authorizer.accessible_folders_with_ancestors(
                _principal(USER), permission
            )
            want_scope = folders_with(tree, blocks, grants, grantees, permission)
            want = scope_ancestors(tree, blocks, grants, grantees, permission)
            assert ancestors == want, (permission, scenario)
            for folder_id in tree.folders:
                covered = scope.covers(folder_id, tree.chain(folder_id))
                assert covered == (folder_id in want_scope), (permission, scenario)
            assert scope == await authorizer.accessible_folders(_principal(USER), permission)
    finally:
        await engine.dispose()


@pytest.fixture
def rbac_db(fresh_db_url: str) -> str:
    run_alembic(
        script_location=SCRIPT_LOCATION,
        version_table=VERSION_TABLE,
        url=fresh_db_url,
        command="upgrade",
    )
    return fresh_db_url


@settings(deadline=None, max_examples=_EXAMPLES, suppress_health_check=_HEALTH)
@given(scenarios())
def test_sql_scope_ancestors_equal_the_oracle(rbac_db: str, scenario: Scenario) -> None:
    asyncio.run(assert_matches_oracle(rbac_db, scenario))


def test_hand_cases_team_org_admin_blocked_and_nothing(rbac_db: str) -> None:
    # folders: 0 root, 1 org (blocked), 2 project, 3 team, 4 team (a sibling)
    for grants, blocks in (
        (((3, USER, "team_reader"),), frozenset({1})),  # a block never hides root or the org
        (((1, USER, "org_reader"),), frozenset()),
        (((0, USER, "global_admin"),), frozenset({1, 3})),
        (((0, USER, "global_reader"), (3, USER, "team_reader")), frozenset({1})),
        ((), frozenset()),
    ):
        asyncio.run(assert_matches_oracle(rbac_db, Scenario(((2,),), blocks, False, grants)))


def _bearer(token: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {token}"}


async def test_the_route_answers_ancestors_only_when_asked(
    make_identity: Callable[..., Any],
    asgi_client: Any,
    admin_token: AdminFlow,
    create_user: Callable[..., Awaitable[Any]],
    login: Callable[..., Awaitable[str]],
    folder_chain: Callable[..., Awaitable[tuple[str, str, str]]],
    grant_sql: Callable[..., None],
    sql: Callable[..., list[dict[str, Any]]],
) -> None:
    env = make_identity()
    async with asgi_client(env.app) as client:
        admin = await admin_token(client, env)
        listed = await client.get("/api/v1/identity/folders", headers=_bearer(admin))
        root = next(f["id"] for f in listed.json()["items"] if f["kind"] == "root")
        org, project, team = await folder_chain(client, admin, root, "acme")
        _, _, sibling = await folder_chain(client, admin, root, "globex")
        ana = await create_user(client, admin, "ana")
        grant_sql(env.db_url, ana.principal_id, "team_reader", team)
        sql(env.db_url, "UPDATE folder SET block_inheritance = true WHERE id = %s", org)
        token = await login(client, "ana", ana.password)
        body = {"permission": "glossary:read-approved"}
        old = await client.post(FOLDERS, json=body, headers=_bearer(token))
        asked = await client.post(
            FOLDERS, json={**body, "include_ancestors": True}, headers=_bearer(token)
        )
        admin_asked = await client.post(
            FOLDERS, json={**body, "include_ancestors": True}, headers=_bearer(admin)
        )
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=env.app)) as http:
            remote = RemoteAuthorizer(
                http, base_url="http://identity", bearer=SecretStr(token), timeout_s=2.0
            )
            scope, ancestors = await remote.accessible_folders_with_ancestors(
                _principal(USER), "glossary:read-approved"
            )
    assert old.status_code == 200, old.text
    assert old.json() == {"all": False, "folder_ids": [team], "excluded_subtrees": []}
    assert asked.status_code == 200, asked.text
    assert asked.json() == {
        "all": False,
        "folder_ids": [team],
        "excluded_subtrees": [],
        "ancestor_ids": sorted([root, org, project]),
    }
    assert sibling not in asked.text
    assert admin_asked.json() == {
        "all": True,
        "folder_ids": [],
        "excluded_subtrees": [],
        "ancestor_ids": [],
    }
    assert {str(f) for f in scope.folder_ids} == {team}
    assert {str(a) for a in ancestors} == {root, org, project}
