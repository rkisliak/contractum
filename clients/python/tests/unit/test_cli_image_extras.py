"""The CLI image never carries a live database driver (D-01).

The image installs the SDK with a fixed set of extras. The database extras pull in drivers under
licences the image must not redistribute, and the image is for testing files, so none of them may
ever appear in the Dockerfile's install line.
"""

from __future__ import annotations

import re
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
DOCKERFILE = ROOT / "Dockerfile"
LIVE_EXTRAS = frozenset({"postgres", "databricks", "snowflake", "sqlserver", "live"})
REQUIRED_EXTRAS = frozenset({"delta", "sql"})
EXTRA = re.compile(r"--extra[=\s]+([A-Za-z0-9_.-]+)")


def image_extras(dockerfile: Path) -> set[str]:
    """Every extra named with ``--extra NAME`` (or ``--extra=NAME``) in the Dockerfile."""
    text = re.sub(r"\\\r?\n", " ", dockerfile.read_text(encoding="utf-8"))
    return set(EXTRA.findall(text))


def live_extras_in(dockerfile: Path) -> set[str]:
    return image_extras(dockerfile) & LIVE_EXTRAS


def test_cli_image_has_no_live_extra() -> None:
    assert live_extras_in(DOCKERFILE) == set()


def test_cli_image_keeps_the_file_extras() -> None:
    assert REQUIRED_EXTRAS <= image_extras(DOCKERFILE)


def test_guard_catches_a_live_extra(tmp_path: Path) -> None:
    original = DOCKERFILE.read_text(encoding="utf-8")
    assert "--extra sql" in original
    planted = tmp_path / "Dockerfile"
    planted.write_text(original.replace("--extra sql", "--extra sql --extra postgres"), "utf-8")
    assert live_extras_in(planted) == {"postgres"}


def test_guard_catches_every_spelling(tmp_path: Path) -> None:
    planted = tmp_path / "Dockerfile"
    planted.write_text(
        "RUN uv sync --locked \\\n    --extra delta --extra=live\\\n    --extra  sqlserver\n",
        "utf-8",
    )
    assert live_extras_in(planted) == {"live", "sqlserver"}
