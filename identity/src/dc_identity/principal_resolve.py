"""Bulk, tri-state principal existence check (D-153, VAL-05).

Answers, per submitted name, exactly one of ``found``, ``not_found`` or ``unverifiable``: never a
display name, id, e-mail, membership or activity. A user name matches, lower-cased and trimmed, a
local user's username or e-mail or a known Entra user's UPN hint. An unmatched name that looks like
an e-mail or UPN while an Entra issuer is configured is ``unverifiable`` (identity has simply never
seen that Entra user), any other unmatched name is ``not_found``. A group name matches a local
group's name or a registered Entra group's display name, case-insensitively.

The existence check stays existence-only. Owner fields need more, because an owner is stored as a
typed id, so ``lookup_principals`` uses the same matching to return ids, found only: a name that
matches exactly one active principal gives its ``{type, id}`` in the grants API's canonical shape,
and every other name (unknown, deactivated, or matching two principals, such as a username equal
to a group name) is simply absent, with no reason.

``known_principals`` is the id twin of the lookup: an owner picked in the UI arrives as a typed id,
and only the ids that name a live principal (an active user, an existing local group, an active
Entra group registration) come back, again with no reason for the rest.
"""

from __future__ import annotations

import math
import re
import time
import uuid
from collections import defaultdict, deque
from collections.abc import Callable, Iterable
from dataclasses import dataclass, field
from typing import Any

from dc_auth.authz_wire import PrincipalRef, PrincipalResolveOut, RefState
from dc_core.problems import ProblemError
from fastapi import FastAPI
from sqlalchemy import Select, func, select, tuple_
from sqlalchemy.ext.asyncio import AsyncSession

from dc_identity.models import EntraRegistration, EntraUser, LocalGroup, User
from dc_identity.principal_ids import (
    GUID_PATTERN,
    entra_principal_id,
    local_principal_id,
    parse_principal_id,
)

_EMAIL_SHAPE = re.compile(r"^[^@\s]+@[^@\s]+$")
_WINDOW_S = 60.0
_SWEEP_ABOVE = 1024


def _normalise(name: str) -> str:
    return name.strip().lower()


async def _existing(session: AsyncSession, statements: Iterable[Select[Any]]) -> set[str]:
    found: set[str] = set()
    for statement in statements:
        found.update(row[0] for row in (await session.execute(statement)).all())
    return found


async def resolve_principals(
    session: AsyncSession, *, entra_configured: bool, users: list[str], groups: list[str]
) -> PrincipalResolveOut:
    """Set-based lookups (one query per source), then the tri-state per submitted name."""
    user_keys = {_normalise(name) for name in users}
    group_keys = {_normalise(name) for name in groups}

    known_users: set[str] = set()
    if user_keys:
        known_users = await _existing(
            session,
            [
                select(func.lower(User.username)).where(func.lower(User.username).in_(user_keys)),
                select(func.lower(User.email)).where(func.lower(User.email).in_(user_keys)),
                select(func.lower(EntraUser.preferred_username)).where(
                    func.lower(EntraUser.preferred_username).in_(user_keys)
                ),
            ],
        )
    known_groups: set[str] = set()
    if group_keys:
        known_groups = await _existing(
            session,
            [
                select(func.lower(LocalGroup.name)).where(
                    func.lower(LocalGroup.name).in_(group_keys)
                ),
                select(func.lower(EntraRegistration.display_name)).where(
                    EntraRegistration.kind == "group",
                    func.lower(EntraRegistration.display_name).in_(group_keys),
                ),
            ],
        )

    def user_state(name: str) -> RefState:
        key = _normalise(name)
        if key in known_users:
            return "found"
        if entra_configured and _EMAIL_SHAPE.match(key):
            return "unverifiable"
        return "not_found"

    return PrincipalResolveOut(
        users={name: user_state(name) for name in users},
        groups={
            name: "found" if _normalise(name) in known_groups else "not_found" for name in groups
        },
    )


async def lookup_principals(session: AsyncSession, names: list[str]) -> dict[str, PrincipalRef]:
    """Typed ids of the names that match exactly one active principal, keyed as submitted.

    One query per source over the normalised names: a local user by username or e-mail, a known
    Entra user by UPN, a local group by name, a registered Entra group by display name. A name with
    no match or with two or more distinct matches is left out.
    """
    keys = {_normalise(name) for name in names}
    matches: defaultdict[str, set[PrincipalRef]] = defaultdict(set)
    if not keys:
        return {}

    def add(rows: Iterable[Any], kind: Any, ident: Callable[[Any], str]) -> None:
        for row in rows:
            matches[row[0]].add(PrincipalRef(type=kind, id=ident(row)))

    for column in (User.username, User.email):
        rows = await session.execute(
            select(func.lower(column), User.id).where(
                User.is_active.is_(True), func.lower(column).in_(keys)
            )
        )
        add(rows.all(), "user", lambda row: local_principal_id(row[1]))
    entra_users = await session.execute(
        select(
            func.lower(EntraUser.preferred_username), EntraUser.tenant_id, EntraUser.object_id
        ).where(EntraUser.is_active.is_(True), func.lower(EntraUser.preferred_username).in_(keys))
    )
    add(entra_users.all(), "user", lambda row: entra_principal_id(row[1], row[2]))
    groups = await session.execute(
        select(func.lower(LocalGroup.name), LocalGroup.id).where(
            func.lower(LocalGroup.name).in_(keys)
        )
    )
    add(groups.all(), "local_group", lambda row: str(row[1]))
    entra_groups = await session.execute(
        select(func.lower(EntraRegistration.display_name), EntraRegistration.object_id).where(
            EntraRegistration.kind == "group",
            EntraRegistration.is_active.is_(True),
            func.lower(EntraRegistration.display_name).in_(keys),
        )
    )
    add(entra_groups.all(), "entra_group", lambda row: str(row[1]))

    found: dict[str, PrincipalRef] = {}
    for name in names:
        refs = matches.get(_normalise(name), set())
        if len(refs) == 1:
            found[name] = next(iter(refs))
    return found


async def known_principals(session: AsyncSession, refs: list[PrincipalRef]) -> list[PrincipalRef]:
    """The refs that name a live principal, in the order submitted (duplicates once).

    A ``user`` is the canonical ``local:<uuid>`` of an active local user or ``entra:<tid>:<oid>``
    of an active Entra user, the same rule as a user grant. A ``local_group`` is the canonical
    uuid of an existing group, an ``entra_group`` the canonical GUID of an active group
    registration. Any other spelling (upper case, a service account, another namespace) is absent.
    """
    wanted = _wanted(refs)
    live = await _live_users(session, wanted) | await _live_groups(session, wanted)
    return [ref for ref in dict.fromkeys(refs) if ref in live]


@dataclass
class _Wanted:
    """The ids of the submitted refs, by the table that can confirm them."""

    local_users: set[uuid.UUID] = field(default_factory=set)
    entra_users: set[tuple[str, str]] = field(default_factory=set)
    local_groups: set[uuid.UUID] = field(default_factory=set)
    entra_groups: set[str] = field(default_factory=set)


def _wanted(refs: list[PrincipalRef]) -> _Wanted:
    wanted = _Wanted()
    for ref in refs:
        if ref.type == "user":
            parsed = parse_principal_id(ref.id)
            if parsed is not None and parsed.local_id is not None:
                wanted.local_users.add(parsed.local_id)
            elif parsed is not None and parsed.kind == "entra":
                wanted.entra_users.add((str(parsed.tenant_id), str(parsed.object_id)))
        elif GUID_PATTERN.fullmatch(ref.id) is not None:
            if ref.type == "local_group":
                wanted.local_groups.add(uuid.UUID(ref.id))
            else:
                wanted.entra_groups.add(ref.id)
    return wanted


async def _live_users(session: AsyncSession, wanted: _Wanted) -> set[PrincipalRef]:
    local_users, entra_users = wanted.local_users, wanted.entra_users
    live: set[PrincipalRef] = set()
    if local_users:
        user_ids = await session.execute(
            select(User.id).where(User.id.in_(local_users), User.is_active.is_(True))
        )
        live.update(
            PrincipalRef(type="user", id=local_principal_id(row)) for row in user_ids.scalars()
        )
    if entra_users:
        entra_rows = await session.execute(
            select(EntraUser.tenant_id, EntraUser.object_id).where(
                tuple_(EntraUser.tenant_id, EntraUser.object_id).in_(entra_users),
                EntraUser.is_active.is_(True),
            )
        )
        live.update(
            PrincipalRef(type="user", id=entra_principal_id(tenant, obj))
            for tenant, obj in entra_rows.tuples()
        )
    return live


async def _live_groups(session: AsyncSession, wanted: _Wanted) -> set[PrincipalRef]:
    local_groups, entra_groups = wanted.local_groups, wanted.entra_groups
    live: set[PrincipalRef] = set()
    if local_groups:
        group_ids = await session.execute(
            select(LocalGroup.id).where(LocalGroup.id.in_(local_groups))
        )
        live.update(PrincipalRef(type="local_group", id=str(row)) for row in group_ids.scalars())
    if entra_groups:
        object_ids = await session.execute(
            select(EntraRegistration.object_id).where(
                EntraRegistration.kind == "group",
                EntraRegistration.is_active.is_(True),
                EntraRegistration.object_id.in_(entra_groups),
            )
        )
        live.update(PrincipalRef(type="entra_group", id=str(row)) for row in object_ids.scalars())
    return live


class PrincipalResolveThrottle:
    """Per-principal rolling-minute budget of submitted names, in process memory (Pitfall 12).

    The residual risk is accepted: identity may run several replicas, so the effective budget is
    the limit times the replica count. The route stays a bounded existence oracle, not a directory.
    """

    def __init__(self, names_per_minute: int, clock: Callable[[], float] = time.monotonic) -> None:
        self._limit = names_per_minute
        self._clock = clock
        self._spent: dict[str, deque[tuple[float, int]]] = {}

    def spend(self, principal_id: str, names: int) -> None:
        """Take ``names`` from the principal's budget, or raise 429 with ``Retry-After``."""
        now = self._clock()
        if len(self._spent) > _SWEEP_ABOVE:
            self._sweep(now)
        window = self._spent.setdefault(principal_id, deque())
        while window and window[0][0] <= now - _WINDOW_S:
            window.popleft()
        if sum(count for _, count in window) + names > self._limit:
            oldest = window[0][0] if window else now
            retry_after = max(1, math.ceil(oldest + _WINDOW_S - now))
            raise ProblemError(
                429,
                "too-many-requests",
                "Too Many Requests",
                "Too many principal lookups. Try again later.",
                headers={"Retry-After": str(retry_after)},
            )
        window.append((now, names))

    def _sweep(self, now: float) -> None:
        for key in [k for k, w in self._spent.items() if not w or w[-1][0] <= now - _WINDOW_S]:
            del self._spent[key]


def throttle_of(app: FastAPI) -> PrincipalResolveThrottle:
    """The process-wide throttle, created on first use from the identity settings."""
    throttle = getattr(app.state, "principal_resolve_throttle", None)
    if throttle is None:
        throttle = PrincipalResolveThrottle(app.state.settings.principal_resolve_names_per_minute)
        app.state.principal_resolve_throttle = throttle
    return throttle
