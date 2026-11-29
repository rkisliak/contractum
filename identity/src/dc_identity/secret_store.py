"""The sealing side of the mail secrets: identity holds the public key and never the private one.

``SecretSealer`` loads the mail service's public key from ``mail_secret_public_key_file`` on first
use and caches it with the file's modification time, so a rotated mount is picked up without a
restart. A missing, unreadable or refused file (a private key, a weak or non-RSA key) never stops
identity starting: it only makes a save that carries a secret answer 503
``secret-store-unavailable`` with a fixed detail. The key text and the loader's message never
leave this module.
"""

from __future__ import annotations

import asyncio
from pathlib import Path

import structlog
from cryptography.hazmat.primitives.asymmetric import rsa
from dc_core.problems import ProblemError
from dc_core.secret_box import NotAPublicKey, load_public_key

_log = structlog.get_logger("dc_identity.secret_store")


def _unavailable() -> ProblemError:
    return ProblemError(
        503,
        "secret-store-unavailable",
        "Service Unavailable",
        "Secrets cannot be stored right now. The mail secret key is not available.",
    )


def secret_unreadable_by_mail() -> ProblemError:
    """The sealing key is not one the mail service can open: a secret sealed with it would be
    stored and then never usable, so the save is refused instead."""
    return ProblemError(
        503,
        "secret-store-unavailable",
        "Service Unavailable",
        "Secrets cannot be stored right now. The mail service cannot open secrets sealed with "
        "this key.",
    )


class SecretSealer:
    """Lazy, mtime-cached holder of the mail public key."""

    def __init__(self, path: Path) -> None:
        self._path = path
        self._key: rsa.RSAPublicKey | None = None
        self._mtime_ns: int | None = None

    def _load(self) -> rsa.RSAPublicKey:
        try:
            mtime_ns = self._path.stat().st_mtime_ns
            if self._key is not None and mtime_ns == self._mtime_ns:
                return self._key
            key = load_public_key(self._path.read_bytes())
        except (OSError, NotAPublicKey) as exc:
            self._key = None
            self._mtime_ns = None
            # The class only: neither the path content nor the parser's text is logged.
            _log.warning("mail_secret_public_key_unusable", error=type(exc).__name__)
            raise _unavailable() from None
        self._key = key
        self._mtime_ns = mtime_ns
        return key

    async def public_key(self) -> rsa.RSAPublicKey:
        """The public key, or 503 ``secret-store-unavailable``."""
        return await asyncio.to_thread(self._load)
