"""Active sessions through the gateway (quick 261120-s0p): self-service and the Global admin.

A per-run local user signs in three times, so it holds three sessions (refresh-token families):

* it lists them with ``GET /me/sessions`` (the one making the request is ``current``), signs one
  out with ``DELETE /me/sessions/{id}`` and every other one with ``POST
  /me/sessions/revoke-others``; the refresh token of a revoked session is refused at once;
* the Global admin lists the user's sessions with ``GET /users/{id}/sessions`` (none is current
  for the admin), signs the last one out with ``DELETE /users/{id}/sessions/{session_id}`` and,
  after two new sign-ins, all of them with ``POST /users/{id}/sessions/revoke-all``.

Only the per-run user's sessions are ever revoked, never the admin's working session or a shared
persona's, so the journey leaves the stack as it found it and re-runs on a warm stack.
"""

from __future__ import annotations

import asyncio
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any

import httpx
import pytest

if TYPE_CHECKING:
    from conftest import E2EUser

pytestmark = pytest.mark.e2e

IDENTITY = "/api/v1/identity"
LOGIN = f"{IDENTITY}/auth/login"
REFRESH = f"{IDENTITY}/auth/refresh"
MY_SESSIONS = f"{IDENTITY}/me/sessions"
USERS = f"{IDENTITY}/users"


def _bearer(token: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {token}"}


@dataclass(frozen=True)
class SignIn:
    """One password sign-in: its access token and the refresh token of its session."""

    access_token: str
    refresh_token: str


async def _sign_in(gateway: httpx.AsyncClient, user: E2EUser) -> SignIn:
    """A fresh password sign-in (a new session); the gateway rate-limits ``/auth/``, so a 429 is
    retried after a second."""
    for attempt in range(5):
        response = await gateway.post(
            LOGIN, json={"username": user.username, "password": user.password}
        )
        if response.status_code == 429 and attempt < 4:
            await asyncio.sleep(1.0)
            continue
        assert response.status_code == 200, response.text
        body = response.json()
        return SignIn(
            access_token=str(body["access_token"]), refresh_token=str(body["refresh_token"])
        )
    raise AssertionError("unreachable")


async def _sessions(gateway: httpx.AsyncClient, path: str, token: str) -> list[dict[str, Any]]:
    response = await gateway.get(path, headers=_bearer(token))
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["total"] == len(body["items"])
    assert body["max_sessions"] >= 1
    assert body["access_token_lifetime_s"] > 0
    items: list[dict[str, Any]] = body["items"]
    return items


async def _refresh_status(gateway: httpx.AsyncClient, refresh_token: str) -> int:
    for attempt in range(5):
        response = await gateway.post(REFRESH, json={"refresh_token": refresh_token})
        if response.status_code == 429 and attempt < 4:
            await asyncio.sleep(1.0)
            continue
        return response.status_code
    raise AssertionError("unreachable")


async def test_a_user_lists_and_ends_their_own_sessions(
    gateway: httpx.AsyncClient, users: Any
) -> None:
    user = await users.create("sessions-self")
    first = await _sign_in(gateway, user)
    second = await _sign_in(gateway, user)
    third = await _sign_in(gateway, user)

    listed = await _sessions(gateway, MY_SESSIONS, first.access_token)
    assert len(listed) == 3, listed
    current = [s for s in listed if s["current"]]
    assert len(current) == 1, listed
    keep_id = str(current[0]["id"])
    # The third sign-in's session is the one the third token marks as current.
    third_view = await _sessions(gateway, MY_SESSIONS, third.access_token)
    third_id = next(str(s["id"]) for s in third_view if s["current"])
    assert third_id != keep_id

    one = await gateway.delete(f"{MY_SESSIONS}/{third_id}", headers=_bearer(first.access_token))
    assert one.status_code == 204, one.text
    assert await _refresh_status(gateway, third.refresh_token) == 401
    # Signing out a session that already ended is still 204 (no second event).
    again = await gateway.delete(f"{MY_SESSIONS}/{third_id}", headers=_bearer(first.access_token))
    assert again.status_code == 204, again.text

    others = await gateway.post(f"{MY_SESSIONS}/revoke-others", headers=_bearer(first.access_token))
    assert others.status_code == 200, others.text
    assert others.json() == {"revoked": 1}
    assert await _refresh_status(gateway, second.refresh_token) == 401

    remaining = await _sessions(gateway, MY_SESSIONS, first.access_token)
    assert [(str(s["id"]), s["current"]) for s in remaining] == [(keep_id, True)]


async def test_the_global_admin_lists_and_ends_a_users_sessions(
    gateway: httpx.AsyncClient, admin_token: str, users: Any
) -> None:
    user = await users.create("sessions-admin")
    signed = await _sign_in(gateway, user)
    admin_path = f"{USERS}/{user.id}/sessions"

    listed = await _sessions(gateway, admin_path, admin_token)
    assert len(listed) == 1, listed
    # The admin's own token is never one of the user's sessions.
    assert listed[0]["current"] is False
    session_id = str(listed[0]["id"])

    ended = await gateway.delete(f"{admin_path}/{session_id}", headers=_bearer(admin_token))
    assert ended.status_code == 204, ended.text
    assert await _refresh_status(gateway, signed.refresh_token) == 401
    assert await _sessions(gateway, admin_path, admin_token) == []

    later = [await _sign_in(gateway, user), await _sign_in(gateway, user)]
    assert len(await _sessions(gateway, admin_path, admin_token)) == 2
    revoked = await gateway.post(f"{admin_path}/revoke-all", headers=_bearer(admin_token))
    assert revoked.status_code == 200, revoked.text
    assert revoked.json() == {"revoked": 2}
    assert await _sessions(gateway, admin_path, admin_token) == []
    for sign_in in later:
        assert await _refresh_status(gateway, sign_in.refresh_token) == 401
