"""The UI supply-chain wait (minimum package age) is 3 days in both guards.

``ui/pnpm-workspace.yaml`` (``minimumReleaseAge``, minutes) and ``ui/scripts/check-pin-age.mjs``
(``MIN_AGE_DAYS``) refuse package versions younger than the wait, against freshly hijacked
releases. The wait stays short so a security fix can land within days, and it equals the
Dependabot cooldown of every ecosystem in ``.github/dependabot.yml``.
"""

from __future__ import annotations

import re
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
UI = ROOT / "ui"
WAIT_DAYS = 3


def current_wait_days() -> tuple[float, int]:
    yaml = (UI / "pnpm-workspace.yaml").read_text(encoding="utf-8")
    script = (UI / "scripts" / "check-pin-age.mjs").read_text(encoding="utf-8")
    minutes = re.search(r"^minimumReleaseAge:\s*(\d+)", yaml, re.MULTILINE)
    days = re.search(r"^const MIN_AGE_DAYS = (\d+);", script, re.MULTILINE)
    assert minutes is not None and days is not None
    return int(minutes.group(1)) / (24 * 60), int(days.group(1))


def test_both_guards_use_the_same_wait() -> None:
    pnpm_days, script_days = current_wait_days()
    assert pnpm_days == script_days == WAIT_DAYS


def test_dependabot_cooldown_equals_the_wait() -> None:
    config = (ROOT / ".github" / "dependabot.yml").read_text(encoding="utf-8")
    cooldowns = {int(d) for d in re.findall(r"default-days:\s*(\d+)", config)}
    assert cooldowns == {WAIT_DAYS}
