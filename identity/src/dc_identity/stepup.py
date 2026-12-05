"""Microsoft re-authentication for a mail change: a nonce, an ID-token check and a single-use grant.

A local admin confirms a mail change with their own password. An Entra admin has none here, so
Microsoft is asked again instead:

1. ``start_step_up`` hands the signed-in Entra admin a single-use nonce (5 minutes) for the purpose
   ``mail-settings``. The browser sends it to Microsoft with ``prompt=login``.
2. ``verify_id_token_step_up`` checks the ID token that comes back: signature against the Entra
   issuer's key set (through the verifier's own async key cache), ``RS256`` only, issuer, audience,
   expiry, tenant, the caller's own ``oid``, the nonce row and a fresh ``auth_time``. Then it hands
   out a single-use grant (10 minutes).
3. The mail save that needs confirmation presents the grant; ``consume_grant`` spends it in the
   same transaction as the save, so a refused or rolled-back save leaves it usable until it
   expires.

Rows hold only the SHA-256 of a token. Every refusal is a 403 with a fixed message (never an
authentication failure, which would sign the admin out of the UI), and no token, claim or key
detail is ever echoed or logged. A token that carries ``scp`` is an access token and is refused:
only an ID token proves a sign-in. A nonce is spent by the first verified token that names it, so a
token that fails a later check (tenant, user, age) cannot be retried with the same nonce.

The grant is bound to the principal and the purpose and is a secret held only in the browser tab's
memory; Entra token ids change on silent renewal, so they cannot serve as a session binding.
"""

from __future__ import annotations

import hashlib
import secrets
import time
from collections.abc import Mapping
from datetime import datetime, timedelta
from typing import Any, Final

import jwt
from dc_auth.issuers import IssuerConfig
from dc_auth.jwks import JwksUnavailableError, KeyNotFoundError
from dc_auth.principal import Principal
from dc_auth.verify import TokenVerifier
from dc_core.problems import ProblemError
from sqlalchemy import delete, func, insert, select, update
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from dc_identity.models import MailStepUp
from dc_identity.principal_ids import parse_principal_id
from dc_identity.settings import IdentitySettings

PURPOSE: Final = "mail-settings"
NONCE_TTL_S: Final = 300
GRANT_TTL_S: Final = 600
_MAX_ID_TOKEN_BYTES: Final = 8192
_LEEWAY_S: Final = 30
_MAX_OPEN_NONCES: Final = 5
_REQUIRED_CLAIMS: Final = ["exp", "iat", "aud", "iss", "nonce", "oid", "tid"]


def _digest(token: str) -> bytes:
    return hashlib.sha256(token.encode("utf-8")).digest()


def _invalid() -> ProblemError:
    return ProblemError(
        403,
        "step-up-invalid",
        "Forbidden",
        "The confirmation is not valid. Sign in with Microsoft again.",
    )


def _unavailable() -> ProblemError:
    return ProblemError(
        403,
        "step-up-unavailable",
        "Forbidden",
        "This account cannot confirm the change with Microsoft.",
    )


def require_entra_user(principal: Principal) -> tuple[str, str]:
    """The ``(tenant_id, object_id)`` of an Entra user, or 403 ``step-up-unavailable``."""
    ref = parse_principal_id(principal.id)
    if (
        ref is None
        or ref.kind != "entra"
        or principal.type != "user"
        or ref.tenant_id is None
        or ref.object_id is None
    ):
        raise _unavailable()
    return ref.tenant_id, ref.object_id


async def _issue(
    session: AsyncSession, principal: Principal, kind: str, ttl_s: int
) -> tuple[str, datetime]:
    token = secrets.token_urlsafe(32)
    expires_at = (
        await session.execute(
            insert(MailStepUp)
            .values(
                kind=kind,
                token_sha256=_digest(token),
                principal_id=principal.id,
                purpose=PURPOSE,
                expires_at=func.now() + timedelta(seconds=ttl_s),
                created_by=principal.id,
                updated_by=principal.id,
            )
            .returning(MailStepUp.expires_at)
        )
    ).scalar_one()
    return token, expires_at


async def start_step_up(session: AsyncSession, principal: Principal) -> tuple[str, datetime]:
    """A single-use nonce for this Entra admin, valid ``NONCE_TTL_S`` seconds. The caller commits.

    Expired rows are removed here, and at most ``_MAX_OPEN_NONCES`` unspent nonces stay open per
    admin (the oldest go first), so the table cannot be filled from one account.
    """
    require_entra_user(principal)
    await session.execute(delete(MailStepUp).where(MailStepUp.expires_at < func.now()))
    open_ids = (
        (
            await session.execute(
                select(MailStepUp.id)
                .where(
                    MailStepUp.principal_id == principal.id,
                    MailStepUp.kind == "nonce",
                    MailStepUp.used_at.is_(None),
                )
                .order_by(MailStepUp.created_at.desc(), MailStepUp.id.desc())
                .offset(_MAX_OPEN_NONCES - 1)
            )
        )
        .scalars()
        .all()
    )
    if open_ids:
        await session.execute(delete(MailStepUp).where(MailStepUp.id.in_(open_ids)))
    return await _issue(session, principal, "nonce", NONCE_TTL_S)


async def _spend(session: AsyncSession, principal: Principal, kind: str, token: str) -> bool:
    """Spend the unused, unexpired row of this principal that holds ``token``'s digest.

    One atomic ``UPDATE ... RETURNING``: of two concurrent attempts only one gets the row.
    """
    spent = (
        await session.execute(
            update(MailStepUp)
            .where(
                MailStepUp.token_sha256 == _digest(token),
                MailStepUp.kind == kind,
                MailStepUp.principal_id == principal.id,
                MailStepUp.purpose == PURPOSE,
                MailStepUp.used_at.is_(None),
                MailStepUp.expires_at > func.now(),
            )
            .values(used_at=func.now(), updated_by=principal.id, updated_at=func.now())
            .returning(MailStepUp.id)
        )
    ).scalar_one_or_none()
    return spent is not None


async def consume_grant(session: AsyncSession, principal: Principal, grant: str) -> None:
    """Spend a grant of this principal inside the caller's transaction, else 403
    ``step-up-invalid``. A save that is refused or rolled back later leaves the grant unspent."""
    if not await _spend(session, principal, "grant", grant):
        raise _invalid()


async def _verified_claims(
    id_token: str, verifier: TokenVerifier, cfg: IssuerConfig, settings: IdentitySettings
) -> dict[str, Any]:
    """The claims of an ID token that this Entra issuer signed for an allowed audience."""
    audiences = list(settings.mail_step_up_audiences or cfg.audiences)
    try:
        header = jwt.get_unverified_header(id_token)
        kid = header.get("kid")
        if header.get("alg") != "RS256" or not isinstance(kid, str) or not kid:
            raise _invalid()
        key = await verifier.signing_key(cfg, kid)
        claims: dict[str, Any] = jwt.decode(
            id_token,
            key,
            algorithms=["RS256"],
            audience=audiences,
            issuer=cfg.issuer,
            options={"require": _REQUIRED_CLAIMS},
            leeway=_LEEWAY_S,
        )
    except JwksUnavailableError:
        raise ProblemError(
            503,
            "service-unavailable",
            "Service Unavailable",
            "Microsoft sign-in could not be checked right now. Try again shortly.",
        ) from None
    except jwt.PyJWTError, KeyNotFoundError, ValueError, TypeError:
        raise _invalid() from None
    return claims


def _check_claims(
    claims: Mapping[str, Any], tenant_id: str, object_id: str, settings: IdentitySettings
) -> None:
    """The token must be the caller's own ID token of a recent enough sign-in."""
    if claims.get("tid") != tenant_id or claims.get("oid") != object_id or "scp" in claims:
        raise _invalid()
    auth_time = claims.get("auth_time")
    if auth_time is None:
        raise _unavailable()
    if isinstance(auth_time, bool) or not isinstance(auth_time, int | float):
        raise _invalid()
    age = int(time.time()) - int(auth_time)
    if age > settings.mail_step_up_max_auth_age_s or age < -_LEEWAY_S:
        raise _invalid()


async def verify_id_token_step_up(
    factory: async_sessionmaker[AsyncSession],
    principal: Principal,
    id_token: str,
    verifier: TokenVerifier,
    settings: IdentitySettings,
) -> tuple[str, datetime]:
    """Check the ID token of a fresh Microsoft sign-in and issue a grant (``GRANT_TTL_S``).

    The nonce is spent in its own transaction as soon as a verified token names it, so it stays
    spent when a later check refuses the token. Every refusal is 403: ``step-up-unavailable``
    when the ID token carries no ``auth_time`` (the optional claim is not configured in Entra) or
    the account is not an Entra user, ``step-up-invalid`` for everything else.
    """
    tenant_id, object_id = require_entra_user(principal)
    cfg = verifier.issuer_config(principal.issuer)
    if cfg is None or cfg.kind != "entra" or not id_token or len(id_token) > _MAX_ID_TOKEN_BYTES:
        raise _invalid()
    claims = await _verified_claims(id_token, verifier, cfg, settings)

    nonce = claims["nonce"]
    if not isinstance(nonce, str) or not nonce:
        raise _invalid()
    async with factory() as session:
        spent = await _spend(session, principal, "nonce", nonce)
        await session.commit()  # kept even when a check below refuses the token
    if not spent:
        raise _invalid()

    _check_claims(claims, tenant_id, object_id, settings)

    async with factory() as session:
        grant, expires_at = await _issue(session, principal, "grant", GRANT_TTL_S)
        await session.commit()
    return grant, expires_at
