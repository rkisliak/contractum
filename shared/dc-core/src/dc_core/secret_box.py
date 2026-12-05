"""SecretBox: the asymmetric envelope that keeps mail secrets out of identity's reach.

Identity holds only the *public* key and seals a mail secret (an SMTP password or an Entra client
secret) when an admin saves it; only the mail service holds the *private* key and opens the
envelope at send time. Identity can therefore never read a stored secret back.

The envelope is ``{"v": 1, "kid": <16 hex>, "ct": <base64 of one RSA block>}``. Encryption is
RSA-OAEP with MGF1-SHA256 and SHA-256. The OAEP *label* binds the ciphertext to its slot, the key
id and the destination the secret was entered for (SMTP host, port, TLS mode and user name; Graph
tenant, client id and mailbox), so an envelope copied next to a different destination fails to open.
The label is length-prefixed, never a separator join, so no two inputs share a label.

This module is the only place that calls the RSA primitives. Every error carries a fixed message:
never the secret, the label, the key or the underlying cause (``from None``).
"""

from __future__ import annotations

import base64
import hashlib
from collections.abc import Iterable, Mapping, Sequence
from pathlib import Path
from typing import Any, Final

from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import padding, rsa

LABEL_PREFIX: Final = b"contractum/mail-secret/v1"
SECRET_SLOTS: Final = ("smtp_password", "graph_client_secret")
SECRET_MAX_BYTES: Final = 256
MIN_KEY_BITS: Final = 3072
ENVELOPE_VERSION: Final = 1

_PRIVATE_MARKER: Final = b"PRIVATE KEY"


class SecretBoxError(Exception):
    """Base of every SecretBox failure; the message is a fixed text."""


# A domain term, not an error suffix.
class SecretTooLong(SecretBoxError):  # noqa: N818
    """The secret is longer than ``SECRET_MAX_BYTES`` UTF-8 bytes."""


class SecretUnreadable(SecretBoxError):  # noqa: N818
    """The envelope cannot be opened with this key ring, slot and destination."""


class NotAPublicKey(SecretBoxError):  # noqa: N818
    """The key material is not an RSA public key of at least ``MIN_KEY_BITS`` bits."""


_MSG_EMPTY: Final = "A secret must not be empty."
_MSG_TOO_LONG: Final = "A secret is at most 256 bytes long."
_MSG_UNREADABLE: Final = "The stored secret cannot be opened."
_MSG_NOT_PUBLIC: Final = "Not an RSA public key of at least 3072 bits."
_MSG_PRIVATE_FILE: Final = "A private key file could not be loaded."
_MSG_SLOT: Final = "Unknown secret slot."
_MSG_PROVIDER: Final = "Unknown mail provider."


def _oaep(label: bytes) -> padding.OAEP:
    return padding.OAEP(mgf=padding.MGF1(hashes.SHA256()), algorithm=hashes.SHA256(), label=label)


def kid_of(public_key: rsa.RSAPublicKey) -> str:
    """The first 16 hex digits of SHA-256 over the SubjectPublicKeyInfo DER."""
    der = public_key.public_bytes(
        serialization.Encoding.DER, serialization.PublicFormat.SubjectPublicKeyInfo
    )
    return hashlib.sha256(der).hexdigest()[:16]


def canonical_label(slot: str, kid: str, destination: Sequence[str | int]) -> bytes:
    """The OAEP label: prefix, slot, key id and each destination item, each as its 4-byte
    big-endian length followed by its UTF-8 bytes."""
    parts = [
        LABEL_PREFIX,
        slot.encode(),
        kid.encode(),
        *(str(item).encode() for item in destination),
    ]
    return b"".join(len(part).to_bytes(4, "big") + part for part in parts)


# The target fields a secret is bound to, in label order, for each provider.
_DESTINATION_FIELDS: Final = {
    "smtp": ("host", "port", "tls", "username"),
    "graph": ("tenant_id", "client_id", "mailbox"),
}


def destination_of(provider: str, target: Mapping[str, Any]) -> tuple[str | int, ...]:
    """The destination a secret is bound to, from the stored (already normalised) target values:
    the provider name, then that provider's target fields in order."""
    fields = _DESTINATION_FIELDS.get(provider)
    if fields is None:
        raise SecretBoxError(_MSG_PROVIDER)
    return (provider, *(target[name] for name in fields))


def load_public_key(pem: bytes) -> rsa.RSAPublicKey:
    """Parse a public key PEM; refuse anything with private material or a weak or non-RSA key.

    A bundle of a public and a private block parses as the public key alone, so the text is
    refused before parsing.
    """
    if _PRIVATE_MARKER in pem:
        raise NotAPublicKey(_MSG_NOT_PUBLIC)
    try:
        key = serialization.load_pem_public_key(pem)
    # One fixed message, never the parser's text.
    except Exception:  # noqa: BLE001
        raise NotAPublicKey(_MSG_NOT_PUBLIC) from None
    if not isinstance(key, rsa.RSAPublicKey) or key.key_size < MIN_KEY_BITS:
        raise NotAPublicKey(_MSG_NOT_PUBLIC)
    return key


def load_private_keys(paths: Iterable[Path]) -> dict[str, rsa.RSAPrivateKey]:
    """The key ring of the mail service: every private key file, by the kid of its public half."""
    ring: dict[str, rsa.RSAPrivateKey] = {}
    for path in paths:
        try:
            key = serialization.load_pem_private_key(path.read_bytes(), password=None)
        # One fixed message, never the parser's text.
        except Exception:  # noqa: BLE001
            raise SecretBoxError(_MSG_PRIVATE_FILE) from None
        if not isinstance(key, rsa.RSAPrivateKey) or key.key_size < MIN_KEY_BITS:
            raise SecretBoxError(_MSG_PRIVATE_FILE)
        ring[kid_of(key.public_key())] = key
    return ring


def seal(
    public_key: rsa.RSAPublicKey,
    slot: str,
    plaintext: str,
    destination: Sequence[str | int],
) -> dict[str, Any]:
    """Seal one secret for ``slot`` and ``destination``; returns the envelope."""
    if slot not in SECRET_SLOTS:
        raise SecretBoxError(_MSG_SLOT)
    data = plaintext.encode()
    if not data:
        raise SecretBoxError(_MSG_EMPTY)
    if len(data) > SECRET_MAX_BYTES:
        raise SecretTooLong(_MSG_TOO_LONG)
    kid = kid_of(public_key)
    ciphertext = public_key.encrypt(data, _oaep(canonical_label(slot, kid, destination)))
    return {"v": ENVELOPE_VERSION, "kid": kid, "ct": base64.b64encode(ciphertext).decode("ascii")}


def open_secret(
    keys: Mapping[str, rsa.RSAPrivateKey],
    slot: str,
    envelope: Mapping[str, Any],
    destination: Sequence[str | int],
) -> str:
    """Open an envelope for ``slot`` and ``destination``; any failure is ``SecretUnreadable``."""
    try:
        if envelope.get("v") != ENVELOPE_VERSION:
            raise SecretUnreadable(_MSG_UNREADABLE)
        kid = envelope["kid"]
        key = keys.get(kid) if isinstance(kid, str) else None
        if key is None:
            raise SecretUnreadable(_MSG_UNREADABLE)
        ciphertext = base64.b64decode(envelope["ct"], validate=True)
        data = key.decrypt(ciphertext, _oaep(canonical_label(slot, kid, destination)))
        return data.decode()
    except SecretUnreadable:
        raise
    # One fixed message, never the cause.
    except Exception:  # noqa: BLE001
        raise SecretUnreadable(_MSG_UNREADABLE) from None


__all__ = [
    "ENVELOPE_VERSION",
    "LABEL_PREFIX",
    "MIN_KEY_BITS",
    "SECRET_MAX_BYTES",
    "SECRET_SLOTS",
    "NotAPublicKey",
    "SecretBoxError",
    "SecretTooLong",
    "SecretUnreadable",
    "canonical_label",
    "destination_of",
    "kid_of",
    "load_private_keys",
    "load_public_key",
    "open_secret",
    "seal",
]
