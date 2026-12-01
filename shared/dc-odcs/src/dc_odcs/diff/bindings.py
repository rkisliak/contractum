"""Glossary binding changes between two documents (Phase 22, BIND-04): skeleton, not wired yet."""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any, Final

from dc_odcs.diff.model import Change

BINDING_CODES: Final = (
    "term-binding-changed",
    "term-pin-moved",
    "term-binding-removed",
    "term-binding-added",
)


def binding_changes(before: Mapping[str, Any], after: Mapping[str, Any]) -> list[Change]:
    """Not implemented yet."""
    return []


__all__ = ["BINDING_CODES", "binding_changes"]
