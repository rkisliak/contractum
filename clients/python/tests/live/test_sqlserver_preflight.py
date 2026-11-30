"""The SQL Server driver-library preflight in a clean ``python:3.14-slim-trixie`` container.

The wheel is built from this checkout into ``dist/preflight`` (ignored by git, inside the
repository so Docker can mount it) and installed with the ``sqlserver`` extra at the locked
versions. Without the system libraries the bundled ODBC driver needs, ``contractum source test``
exits 2 with ``PREFLIGHT_HINT``; after ``apt-get install`` of the three packages the same command
gets as far as the network and fails to connect instead.
"""

from __future__ import annotations

import shutil
import subprocess
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest
from live.conftest import require_docker

from contractum.sources.live.sqlserver import PREFLIGHT_HINT

PROJECT = Path(__file__).resolve().parents[2]
IMAGE = "python:3.14-slim-trixie"
PACKAGES = "libltdl7 libkrb5-3 libgssapi-krb5-2"
# Port 1 on the container's own loopback: nothing listens, so a working driver fails to connect.
SOURCE = "sqlserver://reader@127.0.0.1:1/shop"


@pytest.fixture(scope="module")
def wheel_dir() -> Iterator[Path]:
    """The built wheel and the locked versions of the sqlserver extra, in ``dist/preflight``."""
    require_docker()
    uv = shutil.which("uv")
    if uv is None:
        pytest.skip("uv is not installed")
    out = PROJECT / "dist" / "preflight"
    shutil.rmtree(out, ignore_errors=True)
    out.mkdir(parents=True)
    try:
        subprocess.run(
            [uv, "build", "--wheel", "--out-dir", str(out)], cwd=PROJECT, check=True,
            capture_output=True,
        )  # fmt: skip
        subprocess.run(
            [uv, "export", "--frozen", "--extra", "sqlserver", "--no-emit-project", "--no-hashes",
             "--no-dev", "--output-file", str(out / "constraints.txt")],
            cwd=PROJECT, check=True, capture_output=True,
        )  # fmt: skip
        yield out
    finally:
        shutil.rmtree(out, ignore_errors=True)


@pytest.fixture(scope="module")
def slim(wheel_dir: Path) -> Iterator[Any]:
    """A running clean slim container with the wheel installed (sqlserver extra, locked pins)."""
    from testcontainers.core.container import DockerContainer

    (wheel,) = wheel_dir.glob("contractum-*.whl")
    container = (
        DockerContainer(IMAGE)
        .with_volume_mapping(str(wheel_dir), "/wheels", "ro")
        .with_env("CONTRACTUM_SOURCE_PASSWORD", "not-a-real-password")
        .with_env("CONTRACTUM_KEYRING", "0")
        .with_command("sleep infinity")
    )
    with container:
        install = (
            "pip install --quiet --disable-pip-version-check --root-user-action=ignore "
            f"-c /wheels/constraints.txt '/wheels/{wheel.name}[sqlserver]'"
        )
        code, output = container.exec(["sh", "-c", install])
        assert code == 0, output.decode("utf-8", "replace")
        yield container


def _source_test(container: Any) -> tuple[int, str]:
    code, output = container.exec(["contractum", "source", "test", SOURCE])
    return code, output.decode("utf-8", "replace")


def test_missing_libraries_stop_with_the_install_hint_then_installing_them_fixes_it(
    slim: Any,
) -> None:
    code, output = _source_test(slim)

    assert code == 2, output
    assert "the SQL Server driver cannot load its system libraries" in output
    assert f"hint: {PREFLIGHT_HINT}" in output

    install = f"apt-get update -qq && apt-get install -y -qq {PACKAGES} > /dev/null"
    done, log = slim.exec(["sh", "-c", install])
    assert done == 0, log.decode("utf-8", "replace")

    code, output = _source_test(slim)

    assert code == 2, output
    assert "connect: failed (cannot connect to SQL Server" in output
    assert "cannot load its system libraries" not in output
    assert PREFLIGHT_HINT not in output
