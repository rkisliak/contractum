"""The mail service's private key ring: every ``mail_secret_private*.pem`` in one directory.

Each key's id is derived from the key itself (``dc_core.secret_box.kid_of``), never read from the
file name, so a rotated or renamed file still opens the envelopes sealed for it. An empty or
unreadable directory is an empty ring, not a crash: sends that need no stored secret keep working
and a stored setup answers 503. The ring looks at the key files at most every ``recheck_s``
seconds and reloads when a file appears, changes or goes away; ``refresh`` looks at once (the send
path calls it when an envelope names a key id the ring does not hold).
"""

from __future__ import annotations

import time
from collections.abc import Callable
from pathlib import Path

import structlog
from cryptography.hazmat.primitives.asymmetric import rsa
from dc_core.secret_box import SecretBoxError, load_private_keys

_log = structlog.get_logger("dc_mail")

KEY_FILE_PATTERN = "mail_secret_private*.pem"

DEFAULT_RECHECK_S = 30.0

_Signature = tuple[tuple[str, int, int], ...]


class PrivateKeyRing:
    """The private keys found in ``directory``, by key id."""

    def __init__(
        self,
        directory: Path,
        *,
        clock: Callable[[], float] = time.monotonic,
        recheck_s: float = DEFAULT_RECHECK_S,
    ) -> None:
        self._directory = directory
        self._clock = clock
        self._recheck_s = recheck_s
        self._checked_at: float | None = None
        self._signature: _Signature | None = None
        self._keys: dict[str, rsa.RSAPrivateKey] = {}

    def _scan(self) -> list[tuple[Path, tuple[str, int, int]]]:
        try:
            paths = sorted(self._directory.glob(KEY_FILE_PATTERN))
        except OSError:
            return []
        found: list[tuple[Path, tuple[str, int, int]]] = []
        for path in paths:
            try:
                stat = path.stat()
            except OSError:
                continue
            found.append((path, (path.name, stat.st_mtime_ns, stat.st_size)))
        return found

    def _refresh(self) -> None:
        found = self._scan()
        signature = tuple(sig for _path, sig in found)
        if signature == self._signature:
            return
        keys: dict[str, rsa.RSAPrivateKey] = {}
        skipped = 0
        for path, _sig in found:
            try:
                keys.update(load_private_keys([path]))
            except SecretBoxError:
                skipped += 1
        if skipped:
            # A count only: which file or why is not logged (the loader's message is fixed).
            _log.warning("mail_key_unreadable", skipped=skipped)
        self._keys = keys
        self._signature = signature

    def refresh(self) -> dict[str, rsa.RSAPrivateKey]:
        """Look at the key files now, not only when ``recheck_s`` has passed; return the ring."""
        self._refresh()
        self._checked_at = self._clock()
        return dict(self._keys)

    def keys(self) -> dict[str, rsa.RSAPrivateKey]:
        """The ring: key id to private key. Empty when no key file can be read."""
        if self._checked_at is None or self._clock() - self._checked_at >= self._recheck_s:
            return self.refresh()
        return dict(self._keys)

    def kids(self) -> list[str]:
        """The key ids of the ring, sorted."""
        return sorted(self.keys())
