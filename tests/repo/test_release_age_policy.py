"""The UI supply-chain wait (minimum package age) is the same in both guards.

``ui/pnpm-workspace.yaml`` (``minimumReleaseAge``, minutes) and ``ui/scripts/check-pin-age.mjs``
(``MIN_AGE_HOURS``) refuse package versions younger than the wait, against freshly hijacked
releases. During active development the wait is 2 hours, so fixes land the same day. The
Dependabot npm cooldown must not be shorter, or it would propose versions pnpm refuses.
"""

from __future__ import annotations

import re
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
UI = ROOT / "ui"
WAIT_MINUTES = 120


def current_wait_minutes() -> tuple[int, int]:
    yaml = (UI / "pnpm-workspace.yaml").read_text(encoding="utf-8")
    script = (UI / "scripts" / "check-pin-age.mjs").read_text(encoding="utf-8")
    minutes = re.search(r"^minimumReleaseAge:\s*(\d+)", yaml, re.MULTILINE)
    hours = re.search(r"^const MIN_AGE_HOURS = (\d+);", script, re.MULTILINE)
    assert minutes is not None
    assert hours is not None
    return int(minutes.group(1)), int(hours.group(1)) * 60


def test_both_guards_use_the_same_wait() -> None:
    pnpm_minutes, script_minutes = current_wait_minutes()
    assert pnpm_minutes == script_minutes == WAIT_MINUTES


def test_dependabot_npm_cooldown_is_not_shorter_than_the_wait() -> None:
    config = (ROOT / ".github" / "dependabot.yml").read_text(encoding="utf-8")
    npm = re.search(r'package-ecosystem: "npm".*?default-days:\s*(\d+)', config, re.DOTALL)
    assert npm is not None
    assert int(npm.group(1)) * 24 * 60 >= WAIT_MINUTES
