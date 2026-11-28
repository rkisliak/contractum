"""The reloadable private key ring: rechecks on a clock, an immediate refresh, bad files."""

from __future__ import annotations

import os
from pathlib import Path

import pytest
from cryptography.hazmat.primitives.asymmetric import rsa
from dc_core.secret_box import kid_of
from dc_mail.keyring import PrivateKeyRing
from route_helpers import pem
from structlog.testing import capture_logs

pytestmark = pytest.mark.unit


@pytest.fixture(scope="module")
def keys() -> list[rsa.RSAPrivateKey]:
    return [rsa.generate_private_key(public_exponent=65537, key_size=3072) for _ in range(2)]


class _Clock:
    def __init__(self) -> None:
        self.now = 0.0

    def __call__(self) -> float:
        return self.now


def _kid(key: rsa.RSAPrivateKey) -> str:
    return kid_of(key.public_key())


def test_a_key_file_added_later_is_used_after_the_recheck_interval(
    tmp_path: Path, keys: list[rsa.RSAPrivateKey]
) -> None:
    clock = _Clock()
    ring = PrivateKeyRing(tmp_path, clock=clock, recheck_s=30)
    assert ring.kids() == []
    (tmp_path / "mail_secret_private.pem").write_bytes(pem(keys[0]))
    clock.now = 29
    assert ring.kids() == []  # not looked at yet
    clock.now = 30
    assert ring.kids() == [_kid(keys[0])]


def test_a_changed_key_file_is_reloaded_without_a_restart(
    tmp_path: Path, keys: list[rsa.RSAPrivateKey]
) -> None:
    clock = _Clock()
    path = tmp_path / "mail_secret_private.pem"
    path.write_bytes(pem(keys[0]))
    ring = PrivateKeyRing(tmp_path, clock=clock, recheck_s=30)
    assert ring.kids() == [_kid(keys[0])]
    path.write_bytes(pem(keys[1]))
    os.utime(path, ns=(10**18, 10**18))  # a different mtime even on a coarse file system
    clock.now = 31
    assert ring.kids() == [_kid(keys[1])]


def test_a_removed_key_file_leaves_the_ring(tmp_path: Path, keys: list[rsa.RSAPrivateKey]) -> None:
    clock = _Clock()
    path = tmp_path / "mail_secret_private.pem"
    path.write_bytes(pem(keys[0]))
    ring = PrivateKeyRing(tmp_path, clock=clock, recheck_s=30)
    assert ring.kids() == [_kid(keys[0])]
    path.unlink()
    clock.now = 31
    assert ring.kids() == []


def test_refresh_looks_at_once_and_resets_the_interval(
    tmp_path: Path, keys: list[rsa.RSAPrivateKey]
) -> None:
    clock = _Clock()
    ring = PrivateKeyRing(tmp_path, clock=clock, recheck_s=30)
    assert ring.kids() == []
    (tmp_path / "mail_secret_private.pem").write_bytes(pem(keys[0]))
    clock.now = 1
    assert set(ring.refresh()) == {_kid(keys[0])}
    assert ring.kids() == [_kid(keys[0])]


def test_an_unchanged_directory_is_not_reloaded(
    tmp_path: Path, keys: list[rsa.RSAPrivateKey], monkeypatch: pytest.MonkeyPatch
) -> None:
    (tmp_path / "mail_secret_private.pem").write_bytes(pem(keys[0]))
    clock = _Clock()
    ring = PrivateKeyRing(tmp_path, clock=clock, recheck_s=1)
    ring.kids()
    loads: list[object] = []
    monkeypatch.setattr("dc_mail.keyring.load_private_keys", lambda paths: loads.append(paths))
    clock.now = 5
    assert ring.kids() == [_kid(keys[0])]
    assert loads == []


def test_kids_are_sorted(tmp_path: Path, keys: list[rsa.RSAPrivateKey]) -> None:
    (tmp_path / "mail_secret_private.pem").write_bytes(pem(keys[0]))
    (tmp_path / "mail_secret_private.2.pem").write_bytes(pem(keys[1]))
    assert PrivateKeyRing(tmp_path).kids() == sorted(_kid(k) for k in keys)


def test_a_garbage_file_is_skipped_logged_by_count_and_never_crashes(
    tmp_path: Path, keys: list[rsa.RSAPrivateKey]
) -> None:
    (tmp_path / "mail_secret_private.pem").write_bytes(pem(keys[0]))
    (tmp_path / "mail_secret_private.bad.pem").write_text("secret-looking-garbage-text")
    with capture_logs() as logs:
        ring = PrivateKeyRing(tmp_path)
        assert ring.kids() == [_kid(keys[0])]
    assert "secret-looking-garbage-text" not in repr(logs)
    assert "mail_secret_private.bad" not in repr(logs)
    assert [e["skipped"] for e in logs if e["event"] == "mail_key_unreadable"] == [1]


def test_a_directory_that_disappears_gives_an_empty_ring_not_a_crash(
    tmp_path: Path, keys: list[rsa.RSAPrivateKey]
) -> None:
    clock = _Clock()
    directory = tmp_path / "keys"
    directory.mkdir()
    (directory / "mail_secret_private.pem").write_bytes(pem(keys[0]))
    ring = PrivateKeyRing(directory, clock=clock, recheck_s=1)
    assert ring.kids() == [_kid(keys[0])]
    (directory / "mail_secret_private.pem").unlink()
    directory.rmdir()
    clock.now = 2
    assert ring.kids() == []
