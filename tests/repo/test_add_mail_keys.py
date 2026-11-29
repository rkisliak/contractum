"""deploy/helm/contractum/scripts: key provisioning for the mail key pair.

A fake ``kubectl`` (and ``docker``) on PATH, backed by a JSON file, stands in for the cluster. The
real key generator runs (RSA-3072 with ``kid_of`` from dc-core), so the file name kid is checked
against the kid computed from the public key that landed in the identity Secret.
"""

from __future__ import annotations

import base64
import json
import os
import shutil
import subprocess
import sys
import textwrap
from pathlib import Path

import pytest
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import rsa
from dc_core.secret_box import kid_of

pytestmark = [
    pytest.mark.unit,
    pytest.mark.skipif(shutil.which("bash") is None, reason="bash is not installed"),
]

ROOT = Path(__file__).resolve().parents[2]
SCRIPTS = ROOT / "deploy" / "helm" / "contractum" / "scripts"
ADD_KEYS = SCRIPTS / "add-mail-keys.sh"
CREATE_SECRETS = SCRIPTS / "create-secrets.sh"
PUBLIC = "mail_secret_public_key.pem"
PRIVATE_PREFIX = "mail_secret_private_"

KUBECTL_SHIM = textwrap.dedent(
    '''\
    #!{python}
    """A tiny kubectl: just what the provisioning scripts call."""
    import base64, json, os, sys
    from pathlib import Path

    state_file = Path(os.environ["FAKE_KUBECTL_STATE"])
    state = json.loads(state_file.read_text())
    args = sys.argv[1:]
    state.setdefault("calls", []).append(" ".join(a for a in args if len(a) < 200))

    def save():
        state_file.write_text(json.dumps(state))

    # drop --context X and --namespace X
    clean, i = [], 0
    while i < len(args):
        if args[i] in ("--context", "--namespace"):
            i += 2
            continue
        clean.append(args[i])
        i += 1
    args = clean
    secrets = state["secrets"]

    def not_found(name):
        sys.stderr.write(f'Error from server (NotFound): secrets "{{name}}" not found\\n')
        sys.exit(1)

    def b64(data):
        return base64.b64encode(data).decode()

    def read_file_args(rest):
        data = {{}}
        for a in rest:
            if a.startswith("--from-file="):
                spec = a.split("=", 1)[1]
                if "=" in spec:
                    key, path = spec.split("=", 1)
                    data[key] = b64(Path(path).read_bytes())
                else:
                    for p in sorted(Path(spec).iterdir()):
                        data[p.name] = b64(p.read_bytes())
            elif a.startswith("--from-literal="):
                key, value = a.split("=", 1)[1].split("=", 1)
                data[key] = b64(value.encode())
            elif a.startswith("--cert="):
                data["tls.crt"] = b64(Path(a.split("=", 1)[1]).read_bytes())
            elif a.startswith("--key="):
                data["tls.key"] = b64(Path(a.split("=", 1)[1]).read_bytes())
        return data

    if args[:2] == ["config", "current-context"]:
        print("fake")
    elif args[:2] == ["get", "namespace"]:
        pass
    elif args[:2] == ["get", "secret"]:
        name = args[2]
        if name not in secrets:
            not_found(name)
        for key in secrets[name]:
            print(key)
    elif args[:3] == ["create", "secret", "generic"]:
        name = args[3]
        if os.environ.get("FAKE_KUBECTL_FAIL_CREATE") == name:
            sys.stderr.write("create refused\\n")
            sys.exit(1)
        if name in secrets:
            sys.stderr.write("AlreadyExists\\n")
            sys.exit(1)
        secrets[name] = read_file_args(args[4:])
        save()
    elif args[:3] == ["create", "secret", "tls"]:
        name = args[3]
        if name in secrets:
            sys.stderr.write("AlreadyExists\\n")
            sys.exit(1)
        secrets[name] = read_file_args(args[4:])
        save()
    elif args[0] == "patch":
        name = args[2]
        if os.environ.get("FAKE_KUBECTL_FAIL_PATCH") == "1" and "--type=merge" in args:
            sys.stderr.write("patch refused\\n")
            sys.exit(1)
        if name not in secrets:
            not_found(name)
        kind = next(a for a in args if a.startswith("--type=")).split("=", 1)[1]
        body = json.loads(args[args.index("-p") + 1])
        if kind == "merge":
            for key, value in body.get("data", {{}}).items():
                if value is None:
                    secrets[name].pop(key, None)
                else:
                    secrets[name][key] = value
        else:
            for op in body:
                key = op["path"].removeprefix("/data/")
                if op["op"] == "remove":
                    secrets[name].pop(key, None)
                else:
                    secrets[name][key] = op["value"]
        save()
    elif args[0] == "apply":
        manifest = json.loads(sys.stdin.read())
        name = manifest["metadata"]["name"]
        if os.environ.get("FAKE_KUBECTL_FAIL_APPLY") == "1":
            sys.stderr.write("apply refused\\n")
            sys.exit(1)
        secrets.setdefault(name, {{}}).update(manifest.get("data", {{}}))
        save()
    else:
        sys.stderr.write("fake kubectl: unsupported " + " ".join(args) + "\\n")
        sys.exit(2)
    '''
)

DOCKER_SHIM = textwrap.dedent(
    """\
    #!/usr/bin/env bash
    # Only what create-secrets.sh calls: volume create/rm, the generator run, and the tar copy.
    case "$1" in
      volume) exit 0 ;;
      run)
        for a in "$@"; do
          if [ "$a" = tar ]; then exec tar -C "$FAKE_DOCKER_OUT" -cf - .; fi
        done
        exit 0 ;;
    esac
    exit 0
    """
)

# The generator contract of add-mail-keys.sh: one line "kid public_b64 private_b64" on stdout.
KEYGEN_SCRIPT = textwrap.dedent(
    """\
    import base64
    from cryptography.hazmat.primitives import serialization
    from cryptography.hazmat.primitives.asymmetric import rsa
    from dc_core.secret_box import kid_of

    key = rsa.generate_private_key(public_exponent=65537, key_size=3072)
    pub = key.public_key()
    pem_pub = pub.public_bytes(
        serialization.Encoding.PEM, serialization.PublicFormat.SubjectPublicKeyInfo
    )
    pem_priv = key.private_bytes(
        serialization.Encoding.PEM,
        serialization.PrivateFormat.PKCS8,
        serialization.NoEncryption(),
    )
    b64 = lambda data: base64.b64encode(data).decode()
    print(kid_of(pub), b64(pem_pub), b64(pem_priv))
    """
)


class Cluster:
    def __init__(self, tmp_path: Path) -> None:
        self.bin = tmp_path / "bin"
        self.bin.mkdir()
        self.state_file = tmp_path / "state.json"
        self.state_file.write_text(json.dumps({"secrets": {}, "calls": []}))
        kubectl = self.bin / "kubectl"
        kubectl.write_text(KUBECTL_SHIM.format(python=sys.executable))
        kubectl.chmod(0o755)
        docker = self.bin / "docker"
        docker.write_text(DOCKER_SHIM)
        docker.chmod(0o755)
        keygen = tmp_path / "keygen.py"
        keygen.write_text(KEYGEN_SCRIPT)
        self.keygen = f"{sys.executable} {keygen}"
        self.docker_out = tmp_path / "docker-out"
        self.docker_out.mkdir()

    @property
    def secrets(self) -> dict[str, dict[str, str]]:
        data: dict[str, dict[str, str]] = json.loads(self.state_file.read_text())["secrets"]
        return data

    def put(self, name: str, **data: bytes) -> None:
        state = json.loads(self.state_file.read_text())
        state["secrets"][name] = {k: base64.b64encode(v).decode() for k, v in data.items()}
        self.state_file.write_text(json.dumps(state))

    def run(self, script: Path, **env: str) -> subprocess.CompletedProcess[str]:
        full = {
            "PATH": f"{self.bin}{os.pathsep}{os.environ['PATH']}",
            "HOME": os.environ.get("HOME", "/"),
            "FAKE_KUBECTL_STATE": str(self.state_file),
            "FAKE_DOCKER_OUT": str(self.docker_out),
            "NAMESPACE": "contractum",
            "KEYGEN": self.keygen,
            **env,
        }
        return subprocess.run(  # noqa: S603
            ["bash", str(script)],  # noqa: S607
            env=full,
            capture_output=True,
            text=True,
            check=False,
            timeout=120,
        )


@pytest.fixture
def cluster(tmp_path: Path) -> Cluster:
    return Cluster(tmp_path)


def _private_keys(secret: dict[str, str]) -> list[str]:
    return sorted(k for k in secret if k.startswith(PRIVATE_PREFIX) and k.endswith(".pem"))


def _assert_no_key_material(result: subprocess.CompletedProcess[str], cluster: Cluster) -> None:
    out = result.stdout + result.stderr
    assert "PRIVATE KEY" not in out
    assert "PUBLIC KEY" not in out
    for secret in cluster.secrets.values():
        for value in secret.values():
            assert len(value) < 40 or value[:40] not in out


def test_adds_one_matching_pair_and_a_second_run_changes_nothing(cluster: Cluster) -> None:
    cluster.put("dc-identity", db_password=b"x")
    first = cluster.run(ADD_KEYS)
    assert first.returncode == 0, first.stderr
    _assert_no_key_material(first, cluster)

    identity = cluster.secrets["dc-identity"]
    assert PUBLIC in identity
    assert identity["db_password"] == base64.b64encode(b"x").decode()  # untouched
    (private_name,) = _private_keys(cluster.secrets["dc-mail"])
    public = serialization.load_pem_public_key(base64.b64decode(identity[PUBLIC]))
    kid = private_name.removeprefix(PRIVATE_PREFIX).removesuffix(".pem")
    assert isinstance(public, rsa.RSAPublicKey)
    assert kid == kid_of(public)
    private = serialization.load_pem_private_key(
        base64.b64decode(cluster.secrets["dc-mail"][private_name]), password=None
    )
    assert isinstance(private, rsa.RSAPrivateKey)
    assert kid_of(private.public_key()) == kid

    before = json.dumps(cluster.secrets, sort_keys=True)
    second = cluster.run(ADD_KEYS)
    assert second.returncode == 0, second.stderr
    assert "kept" in second.stdout
    assert json.dumps(cluster.secrets, sort_keys=True) == before
    _assert_no_key_material(second, cluster)


def test_keeps_an_existing_mail_secret_and_its_smtp_password(cluster: Cluster) -> None:
    cluster.put("dc-identity", db_password=b"x")
    cluster.put("dc-mail", smtp_password=b"relay-password")
    result = cluster.run(ADD_KEYS)
    assert result.returncode == 0, result.stderr
    mail = cluster.secrets["dc-mail"]
    assert mail["smtp_password"] == base64.b64encode(b"relay-password").decode()
    assert len(_private_keys(mail)) == 1
    _assert_no_key_material(result, cluster)


def test_a_public_key_without_a_private_key_is_refused_and_nothing_is_written(
    cluster: Cluster,
) -> None:
    cluster.put("dc-identity", **{PUBLIC: b"public-half"})
    before = json.dumps(cluster.secrets, sort_keys=True)
    result = cluster.run(ADD_KEYS)
    assert result.returncode != 0
    assert "would not match" in result.stdout + result.stderr
    assert json.dumps(cluster.secrets, sort_keys=True) == before


def test_a_private_key_without_a_public_key_is_refused_and_nothing_is_written(
    cluster: Cluster,
) -> None:
    cluster.put("dc-identity", db_password=b"x")
    cluster.put("dc-mail", **{f"{PRIVATE_PREFIX}0123456789abcdef.pem": b"private-half"})
    before = json.dumps(cluster.secrets, sort_keys=True)
    result = cluster.run(ADD_KEYS)
    assert result.returncode != 0
    assert "would not match" in result.stdout + result.stderr
    assert json.dumps(cluster.secrets, sort_keys=True) == before
    _assert_no_key_material(result, cluster)


def test_a_missing_identity_secret_stops_before_generating_anything(cluster: Cluster) -> None:
    result = cluster.run(ADD_KEYS, KEYGEN="false")
    assert result.returncode != 0
    assert "dc-identity" in result.stdout + result.stderr
    assert cluster.secrets == {}


def test_a_failed_public_key_write_removes_the_private_key_again(cluster: Cluster) -> None:
    cluster.put("dc-identity", db_password=b"x")
    result = cluster.run(ADD_KEYS, FAKE_KUBECTL_FAIL_PATCH="1")
    assert result.returncode != 0
    assert PUBLIC not in cluster.secrets["dc-identity"]
    assert _private_keys(cluster.secrets.get("dc-mail", {})) == []
    _assert_no_key_material(result, cluster)


def test_a_failing_generator_writes_nothing(cluster: Cluster) -> None:
    cluster.put("dc-identity", db_password=b"x")
    result = cluster.run(ADD_KEYS, KEYGEN="false")
    assert result.returncode != 0
    assert PUBLIC not in cluster.secrets["dc-identity"]
    assert "dc-mail" not in cluster.secrets


def test_the_private_key_never_appears_on_a_command_line(cluster: Cluster) -> None:
    cluster.put("dc-identity", db_password=b"x")
    result = cluster.run(ADD_KEYS)
    assert result.returncode == 0, result.stderr
    calls = json.loads(cluster.state_file.read_text())["calls"]
    (private_name,) = _private_keys(cluster.secrets["dc-mail"])
    private_b64 = cluster.secrets["dc-mail"][private_name]
    assert all(private_b64[:40] not in call for call in calls)
    assert all("PRIVATE KEY" not in call for call in calls)


# --- create-secrets.sh -----------------------------------------------------------------------


def _prepare_generated_files(cluster: Cluster, *, with_mail_key: bool = True) -> None:
    out = cluster.docker_out
    for service in ("identity", "contracts", "validation", "audit", "postgres", "nats"):
        (out / service).mkdir()
        (out / service / "marker").write_text(service)
    (out / "identity" / PUBLIC).write_text("public-half")
    (out / "traefik").mkdir()
    (out / "traefik" / "tls.crt").write_text("cert")
    (out / "traefik" / "tls.key").write_text("key")
    if with_mail_key:
        (out / "mail").mkdir()
        (out / "mail" / f"{PRIVATE_PREFIX}0123456789abcdef.pem").write_text("private-half")


def test_create_secrets_builds_dc_mail_from_the_generated_private_key(cluster: Cluster) -> None:
    _prepare_generated_files(cluster)
    result = cluster.run(CREATE_SECRETS)
    assert result.returncode == 0, result.stderr
    assert "created secret/dc-mail" in result.stdout
    mail = cluster.secrets["dc-mail"]
    assert list(mail) == [f"{PRIVATE_PREFIX}0123456789abcdef.pem"]
    assert PUBLIC in cluster.secrets["dc-identity"]
    assert "private-half" not in result.stdout + result.stderr


def test_create_secrets_adds_the_smtp_password_to_dc_mail(cluster: Cluster) -> None:
    _prepare_generated_files(cluster)
    result = cluster.run(CREATE_SECRETS, SMTP_PASSWORD="relay-password")  # noqa: S106
    assert result.returncode == 0, result.stderr
    mail = cluster.secrets["dc-mail"]
    assert sorted(mail) == sorted([f"{PRIVATE_PREFIX}0123456789abcdef.pem", "smtp_password"])
    assert base64.b64decode(mail["smtp_password"]) == b"relay-password"
    assert "relay-password" not in result.stdout + result.stderr


def test_create_secrets_keeps_every_existing_secret_untouched(cluster: Cluster) -> None:
    _prepare_generated_files(cluster)
    cluster.put("dc-identity", db_password=b"old")
    cluster.put("dc-mail", smtp_password=b"old-password")
    before = json.dumps({k: cluster.secrets[k] for k in ("dc-identity", "dc-mail")}, sort_keys=True)
    result = cluster.run(CREATE_SECRETS, SMTP_PASSWORD="new-password")  # noqa: S106
    assert result.returncode == 0, result.stderr
    after = json.dumps({k: cluster.secrets[k] for k in ("dc-identity", "dc-mail")}, sort_keys=True)
    assert after == before
    assert "kept    secret/dc-identity" in result.stdout
    assert "kept    secret/dc-mail" in result.stdout
    assert "add-mail-keys.sh" in result.stdout


def test_create_secrets_never_adds_half_a_pair_to_an_older_release(cluster: Cluster) -> None:
    # An older release: dc-identity exists without the new public key and dc-mail is absent. The
    # generated private key must not go into dc-mail alone; the password still does.
    _prepare_generated_files(cluster)
    cluster.put("dc-identity", db_password=b"old")
    result = cluster.run(CREATE_SECRETS, SMTP_PASSWORD="relay-password")  # noqa: S106
    assert result.returncode == 0, result.stderr
    assert list(cluster.secrets["dc-mail"]) == ["smtp_password"]
    assert PUBLIC not in cluster.secrets["dc-identity"]
    assert "add-mail-keys.sh" in result.stdout


def test_create_secrets_creates_no_mail_secret_for_an_older_release_without_a_password(
    cluster: Cluster,
) -> None:
    _prepare_generated_files(cluster)
    cluster.put("dc-identity", db_password=b"old")
    result = cluster.run(CREATE_SECRETS)
    assert result.returncode == 0, result.stderr
    assert "dc-mail" not in cluster.secrets
    assert "add-mail-keys.sh" in result.stdout


def test_create_secrets_adds_the_private_key_to_a_hand_made_mail_secret(cluster: Cluster) -> None:
    # A new install where the operator made dc-mail first with only the relay password: the run
    # creates dc-identity with the public key and adds the matching private key to dc-mail.
    _prepare_generated_files(cluster)
    cluster.put("dc-mail", smtp_password=b"operator-password")
    result = cluster.run(CREATE_SECRETS)
    assert result.returncode == 0, result.stderr
    assert PUBLIC in cluster.secrets["dc-identity"]
    mail = cluster.secrets["dc-mail"]
    assert sorted(mail) == sorted([f"{PRIVATE_PREFIX}0123456789abcdef.pem", "smtp_password"])
    assert base64.b64decode(mail["smtp_password"]) == b"operator-password"
    assert base64.b64decode(mail[f"{PRIVATE_PREFIX}0123456789abcdef.pem"]) == b"private-half"
    assert "private-half" not in result.stdout + result.stderr


def test_create_secrets_stops_when_a_mail_private_key_has_no_identity_secret(
    cluster: Cluster,
) -> None:
    _prepare_generated_files(cluster)
    cluster.put("dc-mail", **{f"{PRIVATE_PREFIX}fedcba9876543210.pem": b"old-private"})
    before = json.dumps(cluster.secrets, sort_keys=True)
    result = cluster.run(CREATE_SECRETS)
    assert result.returncode == 1
    assert "Restore dc-identity from your backup" in result.stderr
    assert json.dumps(cluster.secrets, sort_keys=True) == before


def test_create_secrets_removes_the_added_key_when_the_identity_secret_fails(
    cluster: Cluster,
) -> None:
    _prepare_generated_files(cluster)
    cluster.put("dc-mail", smtp_password=b"operator-password")
    result = cluster.run(CREATE_SECRETS, FAKE_KUBECTL_FAIL_CREATE="dc-identity")
    assert result.returncode == 1
    assert "dc-identity" not in cluster.secrets
    assert list(cluster.secrets["dc-mail"]) == ["smtp_password"]


def test_create_secrets_points_to_add_mail_keys_when_no_key_pair_was_generated(
    cluster: Cluster,
) -> None:
    _prepare_generated_files(cluster, with_mail_key=False)
    result = cluster.run(CREATE_SECRETS)
    assert result.returncode == 0, result.stderr
    assert "dc-mail" not in cluster.secrets
    assert "add-mail-keys.sh" in result.stdout


def test_create_secrets_creates_dc_mail_for_the_password_alone_without_a_key(
    cluster: Cluster,
) -> None:
    _prepare_generated_files(cluster, with_mail_key=False)
    result = cluster.run(CREATE_SECRETS, SMTP_PASSWORD="relay-password")  # noqa: S106
    assert result.returncode == 0, result.stderr
    assert list(cluster.secrets["dc-mail"]) == ["smtp_password"]
    assert "add-mail-keys.sh" in result.stdout


def test_scripts_are_executable_and_parse() -> None:
    for script in (ADD_KEYS, CREATE_SECRETS):
        assert os.access(script, os.X_OK), script
        subprocess.run(["bash", "-n", str(script)], check=True)  # noqa: S603, S607
