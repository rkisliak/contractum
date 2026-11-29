"""Where the profiles file lives and how it is read, shared by server and source profiles.

The server profiles (``config.py``) and the saved live-source profiles
(``sources/live/profiles.py``) live in the same TOML file. This module locates and reads it and
nothing else, so the source side can use it without importing the network layer that
``config.py`` brings in.
"""

from __future__ import annotations

import os
import re
import tomllib
from collections.abc import Mapping
from pathlib import Path
from typing import Any

import platformdirs

from contractum.errors import ConfigError

ENV_CONFIG = "CONTRACTUM_CONFIG"
MAX_CONFIG_BYTES = 64 * 1024
PROFILE_NAME = re.compile(r"[A-Za-z0-9_-]{1,64}")


def config_path(env: Mapping[str, str] | None = None) -> Path:
    """Return the profiles file path: ``CONTRACTUM_CONFIG`` or the user config directory."""
    environ = os.environ if env is None else env
    override = environ.get(ENV_CONFIG, "").strip()
    if override:
        return Path(override).expanduser()
    return Path(platformdirs.user_config_dir("contractum")) / "config.toml"


def read_profiles_file(target: Path) -> dict[str, Any]:
    """The parsed TOML of ``target``; a missing file is an empty document.

    Raises ``ConfigError`` for a file over 64 KiB, one that cannot be read as UTF-8, and invalid
    TOML.
    """
    try:
        if not target.exists():
            return {}
        if target.stat().st_size > MAX_CONFIG_BYTES:
            raise ConfigError(f"the profiles file {target} is larger than 64 KiB")
        text = target.read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError):
        raise ConfigError(f"the profiles file {target} could not be read") from None
    try:
        return tomllib.loads(text)
    except tomllib.TOMLDecodeError as exc:
        raise ConfigError(f"the profiles file {target} is not valid TOML: {exc}") from None


__all__ = ["ENV_CONFIG", "MAX_CONFIG_BYTES", "PROFILE_NAME", "config_path", "read_profiles_file"]
