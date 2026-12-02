"""Admin settings and Entra registrations through the gateway, leaving shared state as found.

* Before and after sign-in: ``GET /auth/policy`` answers with no token, and a per-run user with
  no grant reads ``GET /settings/public``.
* The Global admin's settings tools that change nothing: the Entra overview, the Graph connection
  test, a notification template preview, and an export imported back (dry run, then applied) as
  no changes. The combined settings ETag is the same before and after.
* The contracts test email: a temporary local Global admin (its own test-email quota, so the real
  admin's 5 per 10 minutes are never used up) sends one to a per-run address, and it arrives in
  the default Mailpit. The grant is revoked afterwards.
* Entra registrations: a per-run group and service principal are created in the fake Graph (the
  principal a member of the group), registered at ROOT, the group's live members list shows the
  registered principal, and the principal is deactivated, reactivated and deactivated again. The
  group registration is deleted and the principal left deactivated (there is no delete route for
  a service principal); the fake Graph is reset by its fixture. Fresh object ids make every
  registration a 201 on a warm stack too, and the shared Data Eng group and pipeline registrations
  are never touched.
"""

from __future__ import annotations

import uuid
from collections.abc import Callable
from typing import TYPE_CHECKING, Any

import httpx
import pytest

if TYPE_CHECKING:
    from conftest import FakeGraph, Mailpit

pytestmark = pytest.mark.e2e

# Mirrors conftest.ENTRA_TENANT (tests/e2e has no package, so a module does not import conftest).
ENTRA_TENANT = "11111111-2222-4333-8444-555555555555"
IDENTITY = "/api/v1/identity"
FOLDERS = f"{IDENTITY}/folders"
SETTINGS = f"{IDENTITY}/settings"
ENTRA = f"{IDENTITY}/entra"
TEST_EMAIL = "/api/v1/contracts/settings/test-email"
TEST_EMAIL_SUBJECT = "[Contractum] Test email"
DELIVERY_WAIT_S = 20.0
ENTRA_TEST_RESULTS = frozenset(
    {
        "ok",
        "not-configured",
        "token-refused",
        "graph-forbidden",
        "graph-throttled",
        "graph-unreachable",
        "graph-error",
    }
)

Headers = dict[str, str]


def _bearer(token: str) -> Headers:
    return {"Authorization": f"Bearer {token}"}


async def _root_id(gateway: httpx.AsyncClient, headers: Headers) -> str:
    roots = await gateway.get(FOLDERS, params={"limit": 1}, headers=headers)
    assert roots.status_code == 200, roots.text
    root = roots.json()["items"][0]
    assert root["kind"] == "root"
    return str(root["id"])


async def _combined_etag(gateway: httpx.AsyncClient, headers: Headers) -> str:
    listed = await gateway.get(SETTINGS, headers=headers)
    assert listed.status_code == 200, listed.text
    return str(listed.json()["etag"])


async def test_the_sign_in_policy_and_the_public_settings(
    gateway: httpx.AsyncClient, users: Any
) -> None:
    policy = await gateway.get(f"{IDENTITY}/auth/policy")
    assert policy.status_code == 200, policy.text
    assert policy.headers["cache-control"] == "no-store"
    body = policy.json()
    assert body["methods"]["local"] is True
    assert body["password_rules"]["min_length"] >= 1

    user = await users.create("public-settings")
    public = await gateway.get(f"{SETTINGS}/public", headers=_bearer(await users.token(user)))
    assert public.status_code == 200, public.text
    settings = public.json()
    # Set only when an admin stored a default tenant; never another tenant than the configured one.
    assert settings["entra_default_tenant_id"] in (None, ENTRA_TENANT)
    assert settings["password_rules"] == body["password_rules"]
    assert settings["credential_max_ttl_days"] >= 1
    assert isinstance(settings["require_lifecycle_reason"], bool)


async def test_the_admin_settings_tools_change_nothing(
    gateway: httpx.AsyncClient, admin_token: str
) -> None:
    admin = _bearer(admin_token)
    etag_before = await _combined_etag(gateway, admin)

    overview = await gateway.get(f"{SETTINGS}/entra/overview", headers=admin)
    assert overview.status_code == 200, overview.text
    assert [t["tenant_id"] for t in overview.json()["tenants"]] == [ENTRA_TENANT]
    assert overview.json()["signin_configured"] is True

    tested = await gateway.post(f"{SETTINGS}/entra/test", headers=admin)
    assert tested.status_code == 200, tested.text
    assert tested.json()["tenant_id"] == ENTRA_TENANT
    assert tested.json()["result"] in ENTRA_TEST_RESULTS

    preview = await gateway.post(
        f"{SETTINGS}/notifications/preview",
        json={"event_type": "contract.version.published", "subject": "{odcs} {semver} preview"},
        headers=admin,
    )
    assert preview.status_code == 200, preview.text
    assert preview.json()["subject"] == "orders 1.2.0 preview"
    assert "orders" in preview.json()["body"]

    exported = await gateway.get(f"{SETTINGS}/export", headers=admin)
    assert exported.status_code == 200, exported.text
    document = exported.json()
    dry = await gateway.post(f"{SETTINGS}/import", json=document, headers=admin)
    assert dry.status_code == 200, dry.text
    assert dry.json()["dry_run"] is True
    assert dry.json()["changes"] == []
    applied = await gateway.post(
        f"{SETTINGS}/import",
        params={"dry_run": "false"},
        json=document,
        headers={**admin, "If-Match": str(dry.json()["etag"])},
    )
    assert applied.status_code == 200, applied.text
    assert applied.json()["dry_run"] is False
    assert applied.json()["changes"] == []

    assert await _combined_etag(gateway, admin) == etag_before


async def test_a_test_email_reaches_the_default_catcher(
    gateway: httpx.AsyncClient,
    admin_token: str,
    users: Any,
    mailpit: Mailpit,
    wait_for: Callable[..., Any],
) -> None:
    admin = _bearer(admin_token)
    root_id = await _root_id(gateway, admin)
    user = await users.create("testmail-adm")
    granted = await gateway.post(
        f"{FOLDERS}/{root_id}/grants",
        json={"principal_type": "user", "principal_id": user.principal_id, "role": "global_admin"},
        headers=admin,
    )
    assert granted.status_code == 201, granted.text
    try:
        recipient = f"testmail-{uuid.uuid4().hex[:12]}@example.test"
        sent = await gateway.post(
            TEST_EMAIL, json={"to": recipient}, headers=_bearer(await users.token(user))
        )
        assert sent.status_code == 200, sent.text
        assert sent.json() == {"outcome": "sent", "error_code": None}
        found = await wait_for(
            lambda: mailpit.search(f"to:{recipient}"),
            DELIVERY_WAIT_S,
            description="the test email at the default catcher",
        )
        assert len(found) == 1
        assert found[0]["Subject"] == TEST_EMAIL_SUBJECT
    finally:
        revoked = await gateway.delete(f"{IDENTITY}/grants/{granted.json()['id']}", headers=admin)
        assert revoked.status_code == 204, revoked.text


async def test_a_per_run_entra_group_and_service_principal_are_registered_and_cleaned_up(
    gateway: httpx.AsyncClient, admin_token: str, fake_graph: FakeGraph
) -> None:
    admin = _bearer(admin_token)
    root_id = await _root_id(gateway, admin)
    run = uuid.uuid4().hex[:8]
    group_oid = str(uuid.uuid4())
    sp_oid = str(uuid.uuid4())
    await fake_graph.set_group(group_oid, f"E2E Group {run}")
    await fake_graph.set_principal(
        sp_oid, kind="servicePrincipals", displayName=f"E2E Pipeline {run}", groups=[group_oid]
    )

    group = await gateway.post(
        f"{ENTRA}/groups", json={"owner_folder_id": root_id, "object_id": group_oid}, headers=admin
    )
    assert group.status_code == 201, group.text
    group_id = str(group.json()["id"])
    try:
        assert group.json()["display_name"] == f"E2E Group {run}"
        assert group.json()["tenant_id"] == ENTRA_TENANT
        sp = await gateway.post(
            f"{ENTRA}/service-principals",
            json={"owner_folder_id": root_id, "object_id": sp_oid},
            headers=admin,
        )
        assert sp.status_code == 201, sp.text
        sp_id = str(sp.json()["id"])
        sp_path = f"{ENTRA}/service-principals/{sp_id}"
        try:
            assert sp.json()["display_name"] == f"E2E Pipeline {run}"
            assert sp.json()["is_active"] is True

            members = await gateway.get(f"{ENTRA}/groups/{group_id}/members", headers=admin)
            assert members.status_code == 200, members.text
            listed = members.json()
            assert listed["truncated"] is False
            assert [
                (m["object_id"], m["kind"], m["registered"], m["record_id"])
                for m in listed["items"]
            ] == [(sp_oid, "service_principal", True, sp_id)]

            off = await gateway.post(f"{sp_path}/deactivate", headers=admin)
            assert off.status_code == 200, off.text
            assert off.json()["is_active"] is False
            on = await gateway.post(f"{sp_path}/reactivate", headers=admin)
            assert on.status_code == 200, on.text
            assert on.json()["is_active"] is True
        finally:
            # Idempotent: an inactive registration answers 200 unchanged.
            ended = await gateway.post(f"{sp_path}/deactivate", headers=admin)
            assert ended.status_code == 200, ended.text
            assert ended.json()["is_active"] is False
    finally:
        removed = await gateway.delete(f"{ENTRA}/groups/{group_id}", headers=admin)
        assert removed.status_code == 204, removed.text
        gone = await gateway.get(f"{ENTRA}/groups/{group_id}", headers=admin)
        assert gone.status_code == 404, gone.text
