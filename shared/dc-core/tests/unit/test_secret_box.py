"""SecretBox: the envelope identity and the mail service share (phase 17).

The tests pin the format both services rely on: the 256-byte cap, the destination binding, the
length-prefixed label (a golden vector, so identity and mail can never drift) and the refusal of a
key file that holds private material. Every raised message is a fixed text that never contains the
secret.
"""

from __future__ import annotations

import base64
import re
import struct
from pathlib import Path
from typing import Any

import pytest
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import ec, rsa
from dc_core.secret_box import (
    ENVELOPE_VERSION,
    LABEL_PREFIX,
    SECRET_MAX_BYTES,
    NotAPublicKey,
    SecretBoxError,
    SecretTooLong,
    SecretUnreadable,
    canonical_label,
    destination_of,
    kid_of,
    load_private_keys,
    load_public_key,
    open_secret,
    seal,
)
from hypothesis import HealthCheck, given, settings
from hypothesis import strategies as st

pytestmark = pytest.mark.unit

PLAINTEXT = "correct horse battery staple"
SMTP_DESTINATION = ("smtp", "smtp.example.com", 587, "starttls", "u")
KID = "0123456789abcdef"
# canonical_label("smtp_password", KID, SMTP_DESTINATION), recorded once and never recomputed from
# the code under test. Mail's opening side must produce the same bytes.
GOLDEN_LABEL = (
    "00000019636f6e7472616374756d2f6d61696c2d7365637265742f76310000000d736d74705f70617373776f7264"
    "000000103031323334353637383961626364656600000004736d747000000010736d74702e6578616d706c652e63"
    "6f6d00000003353837000000087374617274746c730000000175"
)


def _pem_public(key: rsa.RSAPrivateKey | ec.EllipticCurvePrivateKey) -> bytes:
    return key.public_key().public_bytes(
        serialization.Encoding.PEM, serialization.PublicFormat.SubjectPublicKeyInfo
    )


def _pem_private(key: rsa.RSAPrivateKey | ec.EllipticCurvePrivateKey) -> bytes:
    return key.private_bytes(
        serialization.Encoding.PEM,
        serialization.PrivateFormat.PKCS8,
        serialization.NoEncryption(),
    )


@pytest.fixture(scope="module")
def private_key() -> rsa.RSAPrivateKey:
    return rsa.generate_private_key(public_exponent=65537, key_size=3072)


@pytest.fixture(scope="module")
def other_key() -> rsa.RSAPrivateKey:
    return rsa.generate_private_key(public_exponent=65537, key_size=3072)


def _sealed(key: rsa.RSAPrivateKey, plaintext: str = PLAINTEXT) -> dict[str, Any]:
    return seal(key.public_key(), "smtp_password", plaintext, SMTP_DESTINATION)


def _open(key: rsa.RSAPrivateKey, envelope: dict[str, Any], **changes: Any) -> str:
    slot = changes.get("slot", "smtp_password")
    destination = changes.get("destination", SMTP_DESTINATION)
    return open_secret({kid_of(key.public_key()): key}, slot, envelope, destination)


def test_seal_then_open_with_the_same_slot_and_destination_returns_the_plaintext(
    private_key: rsa.RSAPrivateKey,
) -> None:
    envelope = _sealed(private_key)
    assert envelope["v"] == ENVELOPE_VERSION
    assert envelope["kid"] == kid_of(private_key.public_key())
    assert len(base64.b64decode(envelope["ct"], validate=True)) == 384
    assert PLAINTEXT not in str(envelope)
    assert _open(private_key, envelope) == PLAINTEXT


def test_a_secret_of_exactly_256_utf8_bytes_seals_and_257_bytes_and_empty_do_not(
    private_key: rsa.RSAPrivateKey,
) -> None:
    exact = "é" * 128  # two bytes each
    assert len(exact.encode()) == SECRET_MAX_BYTES
    assert _open(private_key, _sealed(private_key, exact)) == exact

    too_long = exact + "a"
    with pytest.raises(SecretTooLong) as long_error:
        _sealed(private_key, too_long)
    assert str(long_error.value) == "A secret is at most 256 bytes long."
    assert too_long not in str(long_error.value)

    with pytest.raises(SecretBoxError) as empty_error:
        _sealed(private_key, "")
    assert str(empty_error.value) == "A secret must not be empty."
    assert not isinstance(empty_error.value, SecretTooLong)


def test_an_unknown_slot_or_provider_is_refused(private_key: rsa.RSAPrivateKey) -> None:
    public_key = private_key.public_key()
    with pytest.raises(SecretBoxError, match="Unknown secret slot"):
        seal(public_key, "other_slot", PLAINTEXT, SMTP_DESTINATION)
    with pytest.raises(SecretBoxError, match="Unknown mail provider"):
        destination_of("pigeon", {})


@pytest.mark.parametrize(
    "destination",
    [
        ("smtp", "other.example.com", 587, "starttls", "u"),
        ("smtp", "smtp.example.com", 465, "starttls", "u"),
        ("smtp", "smtp.example.com", 587, "implicit", "u"),
        ("smtp", "smtp.example.com", 587, "starttls", "v"),
        ("graph", "smtp.example.com", 587, "starttls", "u"),
        ("smtp", "smtp.example.com", 587, "starttls"),
    ],
)
def test_opening_with_any_one_destination_item_changed_fails(
    private_key: rsa.RSAPrivateKey, destination: tuple[str | int, ...]
) -> None:
    envelope = _sealed(private_key)
    with pytest.raises(SecretUnreadable) as error:
        _open(private_key, envelope, destination=destination)
    assert str(error.value) == "The stored secret cannot be opened."


def test_opening_in_another_slot_with_another_kid_or_a_flipped_byte_fails(
    private_key: rsa.RSAPrivateKey, other_key: rsa.RSAPrivateKey
) -> None:
    envelope = _sealed(private_key)
    with pytest.raises(SecretUnreadable):
        _open(private_key, envelope, slot="graph_client_secret")

    ring = {
        kid_of(private_key.public_key()): private_key,
        kid_of(other_key.public_key()): other_key,
    }
    swapped = {**envelope, "kid": kid_of(other_key.public_key())}
    with pytest.raises(SecretUnreadable):
        open_secret(ring, "smtp_password", swapped, SMTP_DESTINATION)

    raw = bytearray(base64.b64decode(envelope["ct"]))
    raw[10] ^= 0x01
    flipped = {**envelope, "ct": base64.b64encode(bytes(raw)).decode()}
    with pytest.raises(SecretUnreadable):
        _open(private_key, flipped)


def test_opening_with_an_empty_key_ring_or_a_malformed_envelope_fails(
    private_key: rsa.RSAPrivateKey,
) -> None:
    envelope = _sealed(private_key)
    with pytest.raises(SecretUnreadable):
        open_secret({}, "smtp_password", envelope, SMTP_DESTINATION)
    for broken in (
        {**envelope, "v": 2},
        {**envelope, "kid": 7},
        {**envelope, "ct": "not base64!"},
        {"v": 1, "kid": envelope["kid"]},
    ):
        with pytest.raises(SecretUnreadable) as error:
            _open(private_key, broken)
        assert str(error.value) == "The stored secret cannot be opened."
        assert error.value.__cause__ is None


def test_the_label_matches_the_golden_vector_and_an_independent_construction() -> None:
    label = canonical_label("smtp_password", KID, SMTP_DESTINATION)
    assert label.hex() == GOLDEN_LABEL
    parts = [LABEL_PREFIX, b"smtp_password", KID.encode(), b"smtp", b"smtp.example.com", b"587"]
    parts += [b"starttls", b"u"]
    assert label == b"".join(struct.pack(">I", len(part)) + part for part in parts)


_TEXT = st.text(alphabet=st.sampled_from(list("ab|:/.é 0123\x00")), max_size=6)
_INPUT = st.tuples(_TEXT, _TEXT, st.lists(_TEXT, max_size=5).map(tuple))


@settings(max_examples=500, deadline=None, suppress_health_check=[HealthCheck.too_slow])
@given(_INPUT, _INPUT)
def test_the_label_is_injective_over_slots_key_ids_and_destinations(
    first: tuple[str, str, tuple[str, ...]], second: tuple[str, str, tuple[str, ...]]
) -> None:
    same_label = canonical_label(*first) == canonical_label(*second)
    assert same_label == (first == second)


def test_the_target_to_destination_mapping_uses_the_bound_fields_only() -> None:
    smtp = {"host": "smtp.example.com", "port": 587, "tls": "starttls", "username": "u", "x": 1}
    assert destination_of("smtp", smtp) == SMTP_DESTINATION
    graph = {"tenant_id": "t", "client_id": "c", "mailbox": "m@example.com", "secret_expires_at": 1}
    assert destination_of("graph", graph) == ("graph", "t", "c", "m@example.com")


def test_load_public_key_accepts_a_public_key_and_the_kid_is_stable_hex(
    private_key: rsa.RSAPrivateKey,
) -> None:
    public = load_public_key(_pem_public(private_key))
    assert kid_of(public) == kid_of(private_key.public_key())
    assert re.fullmatch(r"[0-9a-f]{16}", kid_of(public))


def test_load_public_key_refuses_private_material_weak_and_foreign_keys(
    private_key: rsa.RSAPrivateKey,
) -> None:
    weak = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    curve = ec.generate_private_key(ec.SECP256R1())
    refused = {
        "bundle": _pem_public(private_key) + _pem_private(private_key),
        "private": _pem_private(private_key),
        "rsa-2048": _pem_public(weak),
        "ec": _pem_public(curve),
        "garbage": b"not a key at all",
        "empty": b"",
    }
    for name, pem in refused.items():
        with pytest.raises(NotAPublicKey) as error:
            load_public_key(pem)
        assert str(error.value) == "Not an RSA public key of at least 3072 bits.", name


def test_load_private_keys_builds_the_ring_by_kid_and_refuses_unusable_files(
    private_key: rsa.RSAPrivateKey, other_key: rsa.RSAPrivateKey, tmp_path: Path
) -> None:
    first, second = tmp_path / "a.pem", tmp_path / "b.pem"
    first.write_bytes(_pem_private(private_key))
    second.write_bytes(_pem_private(other_key))
    ring = load_private_keys([first, second])
    assert set(ring) == {kid_of(private_key.public_key()), kid_of(other_key.public_key())}
    assert _open_with(ring, _sealed(private_key)) == PLAINTEXT

    bad_files = {
        "garbage": b"nope",
        "ec": _pem_private(ec.generate_private_key(ec.SECP256R1())),
        "rsa-2048": _pem_private(rsa.generate_private_key(public_exponent=65537, key_size=2048)),
    }
    for name, content in bad_files.items():
        path = tmp_path / f"{name}.pem"
        path.write_bytes(content)
        with pytest.raises(SecretBoxError, match="could not be loaded"):
            load_private_keys([path])
    with pytest.raises(SecretBoxError, match="could not be loaded"):
        load_private_keys([tmp_path / "missing.pem"])


def _open_with(ring: dict[str, rsa.RSAPrivateKey], envelope: dict[str, Any]) -> str:
    return open_secret(ring, "smtp_password", envelope, SMTP_DESTINATION)
