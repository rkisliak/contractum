"""dev-init writes the mail key pair once and places each half where it belongs.

Identity gets the public PEM only, the mail service the private PEM only (named by the key id the
mail key ring derives itself), and the TLS-and-password Mailpit gets a leaf certificate for
``mailpit-auth`` from the dev CA with a login file whose password the e2e runner also holds.
"""

from __future__ import annotations

import importlib.util
import os
import sys
from collections.abc import Iterator
from pathlib import Path
from types import ModuleType

import pytest
from cryptography import x509
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import rsa
from dc_core.secret_box import kid_of, load_private_keys, load_public_key, open_secret, seal

pytestmark = [
    pytest.mark.unit,
    pytest.mark.skipif(not hasattr(os, "fchown"), reason="POSIX file ownership"),
]

ROOT = Path(__file__).resolve().parents[2]
SCRIPT = ROOT / "infra" / "dev-init" / "generate.py"
PRIVATE_MARKER = b"PRIVATE KEY"


def _load() -> ModuleType:
    spec = importlib.util.spec_from_file_location("dev_init_generate_mail", SCRIPT)
    assert spec is not None
    assert spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules["dev_init_generate_mail"] = module
    spec.loader.exec_module(module)
    return module


gen = _load()


@pytest.fixture(scope="module")
def mail_private() -> bytes:
    return bytes(gen._new_mail_key())


def test_the_generated_key_is_rsa_3072_and_its_kid_equals_the_secret_box_kid(
    mail_private: bytes,
) -> None:
    key = serialization.load_pem_private_key(mail_private, password=None)
    assert isinstance(key, rsa.RSAPrivateKey)
    assert key.key_size == 3072
    assert gen.mail_kid(mail_private) == kid_of(key.public_key())
    assert len(gen.mail_kid(mail_private)) == 16


@pytest.fixture(scope="module")
def out(tmp_path_factory: pytest.TempPathFactory) -> Iterator[Path]:
    """One dev-init run in a temporary volume owned by the test user (a run needs no root here:
    chown to oneself is allowed; the 0500 directory modes are kept off so the run can go on)."""
    root = tmp_path_factory.mktemp("dev-secrets")
    me = (os.getuid(), os.getgid())
    patch = pytest.MonkeyPatch()
    patch.setattr(gen, "OUT", root)
    patch.setattr(gen, "OUT_HOST", root / "no-host-mirror")
    patch.setattr(gen, "INFRA", ROOT / "infra")
    patch.setattr(gen, "OWNERS", dict.fromkeys(gen.OWNERS, me))

    def ensure_dir(consumer: str) -> Path:
        path = root / consumer
        path.mkdir(exist_ok=True)
        return path

    patch.setattr(gen, "_ensure_dir", ensure_dir)
    try:
        assert gen.main() == 0
        yield root
    finally:
        patch.undo()


def _files(root: Path) -> dict[str, bytes]:
    return {
        str(path.relative_to(root)): path.read_bytes() for path in root.rglob("*") if path.is_file()
    }


def test_the_public_key_goes_only_to_identity_and_the_private_key_only_to_mail(out: Path) -> None:
    files = _files(out)
    public = files["identity/mail_secret_public_key.pem"]
    assert PRIVATE_MARKER not in public
    private_names = [name for name in files if name.startswith("mail/mail_secret_private_")]
    assert len(private_names) == 1
    private = files[private_names[0]]

    holders_of_public = {name for name, data in files.items() if public.strip() in data}
    assert holders_of_public == {"identity/mail_secret_public_key.pem"}
    holders_of_private = {name for name, data in files.items() if private.strip() in data}
    assert holders_of_private == {private_names[0], "_canonical/mail_secret_private_key.pem"}
    # No other consumer can read either half, and mail holds no public key file.
    assert not [name for name in files if name.startswith("mail/") and "public" in name]


def test_the_private_file_is_named_by_the_kid_the_key_ring_derives(out: Path) -> None:
    (private_path,) = (out / "mail").glob("mail_secret_private_*.pem")
    ring = load_private_keys([private_path])
    (kid,) = ring
    assert private_path.name == f"mail_secret_private_{kid}.pem"
    public = load_public_key((out / "identity" / "mail_secret_public_key.pem").read_bytes())
    assert kid_of(public) == kid


def test_what_identity_seals_with_the_public_key_the_mail_key_opens(out: Path) -> None:
    (private_path,) = (out / "mail").glob("mail_secret_private_*.pem")
    ring = load_private_keys([private_path])
    public = load_public_key((out / "identity" / "mail_secret_public_key.pem").read_bytes())
    destination = ("smtp", "mailpit-auth", 2525, "starttls", "e2e-mail")
    envelope = seal(public, "smtp_password", "correct horse", destination)
    assert open_secret(ring, "smtp_password", envelope, destination) == "correct horse"


def test_mail_trusts_the_dev_ca_and_mailpit_auth_holds_a_leaf_for_its_own_name(out: Path) -> None:
    ca = x509.load_pem_x509_certificate((out / "mail" / "ca.crt").read_bytes())
    assert (out / "e2e" / "ca.crt").read_bytes() == (out / "mail" / "ca.crt").read_bytes()
    leaf = x509.load_pem_x509_certificate((out / "mailpit-auth" / "tls.crt").read_bytes())
    leaf.verify_directly_issued_by(ca)
    san = leaf.extensions.get_extension_for_class(x509.SubjectAlternativeName).value
    assert san.get_values_for_type(x509.DNSName) == ["mailpit-auth"]
    assert san.get_values_for_type(x509.IPAddress) == []
    key = serialization.load_pem_private_key(
        (out / "mailpit-auth" / "tls.key").read_bytes(), password=None
    )
    assert key.public_key().public_numbers() == leaf.public_key().public_numbers()  # type: ignore[union-attr]


def test_the_catcher_login_file_and_the_e2e_password_agree_and_stay_separate(out: Path) -> None:
    password = (out / "e2e" / "mailpit_auth_password").read_text(encoding="utf-8")
    assert password
    assert (out / "mailpit-auth" / "smtp_auth").read_text(
        encoding="utf-8"
    ) == f"e2e-mail:{password}"
    for consumer in ("identity", "mail", "contracts", "validation", "audit", "traefik"):
        assert not list((out / consumer).glob("*mailpit*")), consumer
        assert not [
            path for path in (out / consumer).iterdir() if password.encode() in path.read_bytes()
        ], consumer


def test_a_second_run_changes_no_file(out: Path) -> None:
    before = _files(out)
    assert gen.main() == 0
    assert _files(out) == before


def test_the_mail_graph_secret_reaches_only_the_fake_graph_and_the_e2e_runner(out: Path) -> None:
    secret = (out / "fake-graph" / "mail_graph_client_secret").read_text(encoding="utf-8")
    assert secret
    assert (out / "e2e" / "mail_graph_client_secret").read_text(encoding="utf-8") == secret
    assert (out / "_canonical" / "mail_graph_client_secret").read_text(encoding="utf-8") == secret
    # It is not identity's directory secret, and no service holds it.
    assert (out / "identity" / "graph_client_secret").read_text(encoding="utf-8") != secret
    assert (out / "fake-graph" / "graph_client_secret").read_text(encoding="utf-8") != secret
    holders = {
        str(path.relative_to(out))
        for path in out.rglob("*")
        if path.is_file() and secret.encode() in path.read_bytes()
    }
    assert holders == {
        "fake-graph/mail_graph_client_secret",
        "e2e/mail_graph_client_secret",
        "_canonical/mail_graph_client_secret",
    }
