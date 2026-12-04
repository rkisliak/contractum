"""Glossary binding changes between two documents (Phase 22, BIND-04).

A column's glossary binding is part of what the column means, so a change of meaning is
classified like one: linking a column to a different term (``term-binding-changed``) or moving its
pin to another major of the same term (``term-pin-moved``) is breaking, dropping a binding
(``term-binding-removed``) is a warning and adding one (``term-binding-added``) is info.

Properties are paired by the walk's name-keyed path (schema object name, then property names down
nested ``properties`` and ``items``); a property only on one side gets no binding row, because the
walk's structural row already covers it. Bindings are read with
:func:`dc_odcs.terms.extract_term_bindings`, so only the term id and the major count: a different
host or a trailing slash is no change. Pure stdlib, iterative, no I/O. A row carries only the
canonical ``"<term id>/<major>"`` identifiers as values, never the author's URL.
"""

from __future__ import annotations

import sys
from collections.abc import Iterator, Mapping
from typing import Any, Final

from dc_odcs.diff.model import BINDING_ATTRIBUTE, Change, ChangeClass
from dc_odcs.diff.walk import join_path
from dc_odcs.terms import TermBinding, extract_term_bindings, term_fact_key

CHANGED: Final = "term-binding-changed"
PIN_MOVED: Final = "term-pin-moved"
REMOVED: Final = "term-binding-removed"
ADDED: Final = "term-binding-added"
BINDING_CODES: Final = (CHANGED, PIN_MOVED, REMOVED, ADDED)
_CLASS: Final[Mapping[str, ChangeClass]] = {
    CHANGED: "breaking",
    PIN_MOVED: "breaking",
    REMOVED: "warning",
    ADDED: "info",
}

# (term id, major) -> the first binding of that pair on one property
_Bound = dict[tuple[str, int], TermBinding]


def _keyed(items: Any) -> Iterator[tuple[int, str, dict[str, Any]]]:
    """``(index, key, item)`` for every named mapping, keyed like the walk pairs them.

    The key is the ``name``; a repeated name gets ``~2``, ``~3`` like ``normalise._prepare``. An
    item without a string name is skipped: the walk keys it by id or content, which the binding
    pass does not try to mirror (ODCS requires the name).
    """
    if not isinstance(items, list):
        return
    seen: dict[str, int] = {}
    for index, item in enumerate(items):
        if not isinstance(item, dict):
            continue
        name = item.get("name")
        if not isinstance(name, str) or not name:
            continue
        count = seen.get(name, 0) + 1
        seen[name] = count
        yield index, name if count == 1 else f"{name}~{count}", item


def _property_paths(document: Mapping[str, Any]) -> dict[str, str]:
    """Property pointer (as ``terms.iter_properties`` writes it) -> the walk's name-keyed path."""
    out: dict[str, str] = {}
    stack: list[tuple[str, str, dict[str, Any]]] = []
    for index, key, element in _keyed(document.get("schema")):
        base = join_path(join_path("schema", key), "properties")
        for position, name, prop in _keyed(element.get("properties")):
            stack.append((f"/schema/{index}/properties/{position}", join_path(base, name), prop))
    while stack:
        pointer, path, prop = stack.pop()
        out[pointer] = path
        nested = join_path(path, "properties")
        for position, name, child in _keyed(prop.get("properties")):
            stack.append((f"{pointer}/properties/{position}", join_path(nested, name), child))
        items = prop.get("items")
        if isinstance(items, dict):
            stack.append((f"{pointer}/items", join_path(path, "items"), items))
    return out


def _index(document: Mapping[str, Any]) -> tuple[set[str], dict[str, _Bound]]:
    """The paths of every named property and the bindings of each bound one, by path."""
    paths = _property_paths(document)
    bound: dict[str, _Bound] = {}
    # No binding cap here: ingest refuses a document past MAX_TERM_BINDINGS, and the walk already
    # visits the whole document, so reading every binding is linear in the same input.
    for binding in extract_term_bindings(dict(document), max_bindings=sys.maxsize):
        path = paths.get(binding.property_pointer)
        if path is not None:
            bound.setdefault(path, {}).setdefault((binding.term_id, binding.major), binding)
    return set(paths.values()), bound


def _row(code: str, path: str, old: TermBinding | None, new: TermBinding | None) -> Change:
    return Change(
        code,
        _CLASS[code],
        "property",
        path,
        old.pointer if old is not None else None,
        new.pointer if new is not None else None,
        BINDING_ATTRIBUTE,
        term_fact_key(old.term_id, old.major) if old is not None else None,
        term_fact_key(new.term_id, new.major) if new is not None else None,
    )


def _property_rows(path: str, old: _Bound, new: _Bound) -> list[Change]:
    """Pin moves first (same term), then rebinds, then leftover removals and additions."""
    gone = sorted(key for key in old if key not in new)
    came = sorted(key for key in new if key not in old)
    rows: list[Change] = []
    for term in sorted({t for t, _ in gone} & {t for t, _ in came}):
        left = [key for key in gone if key[0] == term]
        right = [key for key in came if key[0] == term]
        for before, after in zip(left, right, strict=False):
            rows.append(_row(PIN_MOVED, path, old[before], new[after]))
            gone.remove(before)
            came.remove(after)
    for before, after in zip(gone, came, strict=False):
        rows.append(_row(CHANGED, path, old[before], new[after]))
    paired = min(len(gone), len(came))
    rows.extend(_row(REMOVED, path, old[key], None) for key in gone[paired:])
    rows.extend(_row(ADDED, path, None, new[key]) for key in came[paired:])
    return rows


def binding_changes(before: Mapping[str, Any], after: Mapping[str, Any]) -> list[Change]:
    """Every binding change of a property present on both sides, in path order."""
    present_before, bound_before = _index(before)
    present_after, bound_after = _index(after)
    rows: list[Change] = []
    for path in sorted(present_before & present_after):
        old = bound_before.get(path, {})
        new = bound_after.get(path, {})
        if old.keys() != new.keys():
            rows.extend(_property_rows(path, old, new))
    return rows


__all__ = ["BINDING_CODES", "binding_changes"]
