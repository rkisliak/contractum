"""Links from one contract to another, found in a parsed ODCS document (CONT-04, D-54).

ODCS has no native "this contract depends on that contract" field, so the platform recognises two
conventions at any depth of the document:

* ``relationships[].to`` (a string or a list of strings) or ``authoritativeDefinitions[].url``
  containing ``/api/v1/contracts/contracts/<uuid>``: the target is named by its platform id
  (``contract_uuid``);
* ``relationships[].to`` or ``authoritativeDefinitions[].url`` that is a file reference
  ``<odcs-id>.yaml#...`` (or ``.yml``): the target is named by its ODCS id (``odcs_id``).

The walk is iterative (an explicit stack, never recursion, so a deeply nested document cannot
exhaust the interpreter stack) and capped: a document with more distinct links than the cap raises
``TooManyLinks`` and is never answered with a shortened list (WR-04). The ingest gate refuses such a
document with 422 ``too-many-links``, so every gated document fits ``MAX_REFS``.
A glossary binding URL (``/api/v1/glossary/terms/<uuid>/versions/<major>``, see ``dc_odcs.terms``)
matches neither rule and is never a contract link.
Detection rules are data (``_UUID_URL``, ``_FILE_REF``): a team that links differently gets a new
rule here, nothing else changes.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Any, Literal

from dc_odcs.errors import TooManyLinks

MAX_REFS = 1000

# The longest version text contracts and validation exchange: a baseline's ``semver`` and a
# link's pinned version (CR-02, WR-01). It equals the 255-character limit of the ``semver``
# library (3.2.0 and later), which every version string is parsed with: a document ``version`` or
# a pinned version longer than this is not a valid version anywhere in the platform. Contracts
# drops a longer baseline ``semver`` (display only: validation then derives it from the baseline
# document). Both services import this one value, so their caps cannot drift apart.
MAX_VERSION_CHARS = 255

RefKind = Literal["contract_uuid", "odcs_id"]

_PLATFORM_PATH = "/api/v1/contracts/contracts/"
_UUID = r"[0-9A-Fa-f]{8}-[0-9A-Fa-f]{4}-[0-9A-Fa-f]{4}-[0-9A-Fa-f]{4}-[0-9A-Fa-f]{12}"
_UUID_URL = re.compile(re.escape(_PLATFORM_PATH) + "(" + _UUID + ")")
# ``:`` is allowed so that URN-style ODCS ids (``urn:dc:orders:...``) are recognised.
_FILE_REF = re.compile(r"^(?:https?://)?[A-Za-z0-9._:\-/]+\.ya?ml#")
_FILE_SUFFIX = re.compile(r"\.ya?ml$")


_Distinct = Literal["target", "raw"]


@dataclass(frozen=True)
class ContractRef:
    """One link: what it names (``kind``/``value``) and where it sits (``pointer``)."""

    kind: RefKind
    value: str
    pointer: str


def _escape(token: str) -> str:
    return token.replace("~", "~0").replace("/", "~1")


def _classify(value: str) -> tuple[RefKind, str] | None:
    found = _UUID_URL.search(value)
    if found is not None:
        return "contract_uuid", found.group(1).lower()
    if _FILE_REF.match(value) is not None:
        path = value.split("#", 1)[0]
        name = _FILE_SUFFIX.sub("", path.rsplit("/", 1)[-1])
        if name:
            return "odcs_id", name
    return None


def _relationship_targets(relationships: Any) -> list[tuple[str, str]]:
    out: list[tuple[str, str]] = []
    if not isinstance(relationships, list):
        return out
    for index, entry in enumerate(relationships):
        if not isinstance(entry, dict):
            continue
        target = entry.get("to")
        base = f"/relationships/{index}/to"
        if isinstance(target, str):
            out.append((base, target))
        elif isinstance(target, list):
            out.extend(
                (f"{base}/{i}", item) for i, item in enumerate(target) if isinstance(item, str)
            )
    return out


def _link_values(node: dict[str, Any]) -> list[tuple[str, str]]:
    """``(pointer relative to this mapping, value)`` for each link-bearing string in the mapping."""
    out = _relationship_targets(node.get("relationships"))
    definitions = node.get("authoritativeDefinitions")
    if isinstance(definitions, list):
        for index, entry in enumerate(definitions):
            if isinstance(entry, dict) and isinstance(entry.get("url"), str):
                out.append((f"/authoritativeDefinitions/{index}/url", entry["url"]))
    return out


def _containers(node: Any) -> list[tuple[Any, str]]:
    """The children of ``node`` that are mappings or lists, with their pointer step."""
    if isinstance(node, dict):
        return [
            (child, _escape(str(key)))
            for key, child in node.items()
            if isinstance(child, dict | list)
        ]
    if isinstance(node, list):
        return [
            (child, str(index))
            for index, child in enumerate(node)
            if isinstance(child, dict | list)
        ]
    return []


class _Refs:
    """The distinct links found so far, capped at ``max_refs``."""

    def __init__(self, max_refs: int, distinct: _Distinct) -> None:
        self._max_refs = max_refs
        self._distinct = distinct
        self._seen: set[object] = set()
        self.refs: list[ContractRef] = []

    def take(self, node: dict[str, Any], link: tuple[Any, ...]) -> None:
        """Add the new contract links of one mapping; ``link`` is its parent chain."""
        prefix: str | None = None
        for relative, value in _link_values(node):
            classified = _classify(value)
            if classified is None:
                continue
            identity: object = value if self._distinct == "raw" else classified
            if identity in self._seen:
                continue
            if prefix is None:
                prefix = _pointer(link)
            if len(self.refs) >= self._max_refs:
                raise TooManyLinks(kind="contract", limit=self._max_refs)
            self._seen.add(identity)
            self.refs.append(ContractRef(classified[0], classified[1], prefix + relative))


def extract_contract_refs(
    document: Any, *, max_refs: int = MAX_REFS, distinct: _Distinct = "target"
) -> list[ContractRef]:
    """The distinct contract links of ``document``, in document order; raises past ``max_refs``.

    Finding distinct link number ``max_refs + 1`` raises ``TooManyLinks(kind="contract")``: the
    list is complete or there is no list (WR-04). Exactly ``max_refs`` links return normally.

    With ``distinct="target"`` (the reference index and delete guard) duplicates by
    ``(kind, value)`` collapse and keep the first pointer. With ``distinct="raw"`` (link facts)
    only identical link strings collapse, so two links to one contract that pin different
    versions each get a fact (IN-04). Total: any shape of ``document`` is accepted and values that
    match no rule are ignored.
    """
    found = _Refs(max_refs, distinct)
    # Each stack item is (node, parent link, key): the pointer is only built for a match, by
    # following the parent chain, so a very deep document costs no quadratic string building.
    stack: list[tuple[Any, tuple[Any, ...] | None, str]] = [(document, None, "")]
    while stack:
        node, parent, key = stack.pop()
        link = (parent, key)
        if isinstance(node, dict):
            found.take(node, link)
        # reversed, so the first child is popped first (document order)
        stack.extend((child, link, step) for child, step in reversed(_containers(node)))
    return found.refs


def _pointer(link: tuple[Any, ...]) -> str:
    tokens: list[str] = []
    current: tuple[Any, ...] | None = link
    while current is not None and current[0] is not None:
        parent, key = current
        tokens.append(key)
        current = parent
    return "".join(f"/{token}" for token in reversed(tokens))


__all__ = ["MAX_REFS", "MAX_VERSION_CHARS", "ContractRef", "RefKind", "extract_contract_refs"]
