"""The mail public-key holder and the step-up of a principal that has no local password."""

from __future__ import annotations

import os
from pathlib import Path

import pytest
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import rsa
from dc_auth.principal import Principal
from dc_core.problems import ProblemError
from dc_identity.mail_settings import _confirm_change
from dc_identity.secret_store import SecretSealer

pytestmark = pytest.mark.unit


def _public_pem(bits: int = 3072) -> bytes:
    key = rsa.generate_private_key(public_exponent=65537, key_size=bits)
    return key.public_key().public_bytes(
        serialization.Encoding.PEM, serialization.PublicFormat.SubjectPublicKeyInfo
    )


async def test_the_key_is_loaded_on_first_use_and_cached_until_the_file_changes(
    tmp_path: Path,
) -> None:
    path = tmp_path / "mail_secret_public_key.pem"
    path.write_bytes(_public_pem())
    sealer = SecretSealer(path)
    first = await sealer.public_key()
    assert await sealer.public_key() is first  # same mtime: the cached key

    path.write_bytes(_public_pem())
    os.utime(path, ns=(1, 2_000_000_000_000_000_000))
    assert await sealer.public_key() is not first  # a rotated mount is picked up


@pytest.mark.parametrize("content", [b"", b"garbage", None])
async def test_an_unusable_key_file_is_a_fixed_503_and_never_stops_the_object(
    tmp_path: Path, content: bytes | None
) -> None:
    path = tmp_path / "key.pem"
    if content is not None:
        path.write_bytes(content)
    sealer = SecretSealer(path)
    with pytest.raises(ProblemError) as error:
        await sealer.public_key()
    assert error.value.status == 503
    assert error.value.slug == "secret-store-unavailable"
    assert error.value.detail == (
        "Secrets cannot be stored right now. The mail secret key is not available."
    )
    assert error.value.__cause__ is None


async def test_a_weak_key_is_refused_and_a_later_good_file_recovers(tmp_path: Path) -> None:
    path = tmp_path / "key.pem"
    path.write_bytes(_public_pem(2048))
    sealer = SecretSealer(path)
    with pytest.raises(ProblemError):
        await sealer.public_key()
    path.write_bytes(_public_pem())
    os.utime(path, ns=(1, 3_000_000_000_000_000_000))
    assert await sealer.public_key() is not None


ENTRA_ID = "entra:11111111-1111-4111-8111-111111111111:22222222-2222-4222-8222-222222222222"


@pytest.mark.parametrize(
    ("principal_id", "slug"),
    [
        (
            ENTRA_ID,
            "step-up-required",
        ),  # a Microsoft account must present a grant, not type a password
        ("fake:someone", "step-up-unavailable"),
        ("sa:11111111-1111-4111-8111-111111111111", "step-up-unavailable"),
    ],
)
async def test_a_principal_that_is_not_a_local_user_has_no_password_to_confirm_with(
    principal_id: str, slug: str
) -> None:
    principal = Principal(
        id=principal_id,
        type="user",
        display="Someone",
        issuer="https://issuer.example",
        subject="someone",
        via="jwt",
        scopes=frozenset({"api"}),
    )
    with pytest.raises(ProblemError) as error:
        await _confirm_change(None, None, principal, None, None)  # type: ignore[arg-type]
    assert error.value.status == 403
    assert error.value.slug == slug
