"""Glossary bindings of a contract and what each bound column means.

A column is bound to a glossary term when one of its ``authoritativeDefinitions[].url`` strings
has the Contractum binding path ``/api/v1/glossary/terms/<uuid>/versions/<major>`` (an optional
``http(s)://host`` before it, at most one trailing slash after it, a major of 1 to 999999). The
entry's ``type`` is ignored. This module keeps its own copy of that rule (it never imports server
code); ``tests/fixtures/term_bindings.golden.json`` holds the server's corpus and the unit tests
check that both agree.

Meanings are read only through the configured Contractum API with GET requests: the host written
in a binding URL is ignored and never receives a request or a token. A term the caller cannot
read, a missing term and any failed lookup give ``available=False`` and never raise, so a meaning
never changes a test verdict.
"""

from __future__ import annotations

import re
from collections.abc import Iterator, Mapping, Sequence
from dataclasses import dataclass
from typing import Any
from uuid import UUID

import httpx

from contractum import _api
from contractum.errors import ContractumError
from contractum.models import ColumnMeaning

BINDING_PATH = "/api/v1/glossary/terms/"
MAX_BINDINGS = 1000
MAX_BINDING_URL_CHARS = 2048
_UUID = r"[0-9A-Fa-f]{8}-[0-9A-Fa-f]{4}-[0-9A-Fa-f]{4}-[0-9A-Fa-f]{4}-[0-9A-Fa-f]{12}"
_BINDING_URL = re.compile(
    r"(?:https?://[^/?#\s]+)?"
    + re.escape(BINDING_PATH)
    + "("
    + _UUID
    + r")/versions/([1-9][0-9]{0,5})/?"
)


@dataclass(frozen=True)
class Binding:
    """One binding: the property pointer, its column name, the term and the pinned major."""

    pointer: str
    column: str | None
    term_id: UUID
    major: int


def parse_binding_url(url: str) -> tuple[UUID, int] | None:
    """``(term id, major)`` when ``url`` is a glossary binding URL on any host, else None."""
    if len(url) > MAX_BINDING_URL_CHARS:
        return None
    found = _BINDING_URL.fullmatch(url)
    if found is None:
        return None
    return UUID(found.group(1)), int(found.group(2))


def _name(node: Mapping[str, Any]) -> str | None:
    value = node.get("name")
    return value if isinstance(value, str) and value else None


def _properties(document: Any) -> Iterator[tuple[str, Mapping[str, Any]]]:
    """``(pointer, property)`` for every schema property in document order, without recursion."""
    if not isinstance(document, Mapping):
        return
    schema = document.get("schema")
    if not isinstance(schema, list):
        return
    stack = _object_properties(schema)[::-1]
    while stack:
        pointer, prop = stack.pop()
        yield pointer, prop
        stack.extend(reversed(_child_properties(pointer, prop)))


def _object_properties(schema: list[Any]) -> list[tuple[str, Mapping[str, Any]]]:
    """``(pointer, property)`` for the direct properties of every schema object, in order."""
    found: list[tuple[str, Mapping[str, Any]]] = []
    for index, element in enumerate(schema):
        properties = element.get("properties") if isinstance(element, Mapping) else None
        if not isinstance(properties, list):
            continue
        found.extend(
            (f"/schema/{index}/properties/{position}", prop)
            for position, prop in enumerate(properties)
            if isinstance(prop, Mapping)
        )
    return found


def _child_properties(pointer: str, prop: Mapping[str, Any]) -> list[tuple[str, Mapping[str, Any]]]:
    """``(pointer, property)`` for the nested ``properties`` and ``items`` of ``prop``."""
    children: list[tuple[str, Mapping[str, Any]]] = []
    for key, value in prop.items():
        if key == "properties" and isinstance(value, list):
            children.extend(
                (f"{pointer}/properties/{i}", child)
                for i, child in enumerate(value)
                if isinstance(child, Mapping)
            )
        elif key == "items" and isinstance(value, Mapping):
            children.append((f"{pointer}/items", value))
    return children


def _binding_targets(prop: Mapping[str, Any]) -> Iterator[tuple[Any, Any]]:
    """The parsed binding URLs among the authoritative definitions of ``prop``."""
    definitions = prop.get("authoritativeDefinitions")
    if not isinstance(definitions, list):
        return
    for entry in definitions:
        url = entry.get("url") if isinstance(entry, Mapping) else None
        parsed = parse_binding_url(url) if isinstance(url, str) else None
        if parsed is not None:
            yield parsed[0], parsed[1]


def extract_bindings(document: Any) -> list[Binding]:
    """Every glossary binding of ``document`` in document order (at most ``MAX_BINDINGS``)."""
    found: list[Binding] = []
    for pointer, prop in _properties(document):
        for term_id, major in _binding_targets(prop):
            found.append(Binding(pointer, _name(prop), term_id, major))
            if len(found) >= MAX_BINDINGS:
                return found
    return found


def unavailable(binding: Binding, *, version: str | None = None) -> ColumnMeaning:
    """The meaning row of a binding whose term could not be read."""
    return ColumnMeaning(
        pointer=binding.pointer,
        column=binding.column,
        term_id=binding.term_id,
        major=binding.major,
        version=version,
        available=False,
    )


def _text(value: object) -> str | None:
    return value if isinstance(value, str) and value else None


def meanings_from_wire(data: Mapping[str, Any]) -> list[ColumnMeaning]:
    """The meaning rows of a ``.../meanings`` answer (or its cached copy) in document order.

    Text fields are only kept while ``available`` is true; a malformed row is skipped.
    """
    rows = data.get("bindings")
    out: list[ColumnMeaning] = []
    if not isinstance(rows, list):
        return out
    for row in rows:
        if not isinstance(row, Mapping):
            continue
        try:
            available = row.get("available") is True
            out.append(
                ColumnMeaning(
                    pointer=str(row["pointer"]),
                    column=_text(row.get("column")),
                    term_id=UUID(str(row["term_id"])),
                    major=int(row["major"]),
                    version=_text(row.get("version")),
                    state=_text(row.get("state")),
                    available=available,
                    name=_text(row.get("name")) if available else None,
                    meaning=_text(row.get("meaning")) if available else None,
                    classification=_text(row.get("classification")) if available else None,
                )
            )
        except (KeyError, TypeError, ValueError):
            continue
    return out


class MeaningResolver:
    """Resolves meanings through one configured transport and remembers every answer.

    ``transport`` is the ``httpx.Client`` of a ``contractum.Client`` (its base URL, TLS and token).
    A second call with the same arguments makes no request.
    """

    def __init__(self, transport: httpx.Client) -> None:
        self._transport = transport
        self._versions: dict[tuple[UUID, str], dict[str, Any] | None] = {}
        self._terms: dict[tuple[UUID, int], dict[str, Any] | None] = {}

    def version_answer(self, contract_id: UUID, ref: str) -> dict[str, Any] | None:
        """The raw ``.../versions/{ref}/meanings`` answer as a dict, or None when it failed."""
        key = (contract_id, ref)
        if key not in self._versions:
            try:
                answer = _api.get_version_meanings(self._transport, contract_id, ref)
                self._versions[key] = answer.to_dict()
            except (ContractumError, httpx.HTTPError):
                self._versions[key] = None
        return self._versions[key]

    def version(self, contract_id: UUID, ref: str, document: Any = None) -> list[ColumnMeaning]:
        """The meanings of one published version (one GET).

        When the call fails and ``document`` is given, its bindings come back unavailable.
        """
        answer = self.version_answer(contract_id, ref)
        if answer is not None:
            return meanings_from_wire(answer)
        return [unavailable(b) for b in extract_bindings(document)] if document else []

    def _term(self, term_id: UUID, major: int) -> dict[str, Any] | None:
        key = (term_id, major)
        if key not in self._terms:
            try:
                answer = _api.get_term_version(self._transport, term_id, str(major))
                self._terms[key] = answer.to_dict()
            except (ContractumError, httpx.HTTPError):
                self._terms[key] = None
        return self._terms[key]

    def document(self, document: Any) -> list[ColumnMeaning]:
        """The meanings of a local document: at most one GET per distinct ``(term, major)``."""
        out: list[ColumnMeaning] = []
        for binding in extract_bindings(document):
            term = self._term(binding.term_id, binding.major)
            if term is None:
                out.append(unavailable(binding))
                continue
            out.append(
                ColumnMeaning(
                    pointer=binding.pointer,
                    column=binding.column,
                    term_id=binding.term_id,
                    major=binding.major,
                    version=_text(term.get("version")),
                    state=_text(term.get("term_state")) or _text(term.get("state")),
                    available=True,
                    name=_text(term.get("name")),
                    meaning=_text(term.get("meaning")),
                    classification=_text(term.get("classification")),
                )
            )
        return out


def resolve_meanings(
    transport: httpx.Client, contract_id: UUID, ref: str, document: Any = None
) -> list[ColumnMeaning]:
    """The meanings of one published version in one GET to the configured API; never raises."""
    return MeaningResolver(transport).version(contract_id, ref, document)


def resolve_file_meanings(transport: httpx.Client, document: Any) -> list[ColumnMeaning]:
    """The meanings of a local document, one GET per distinct term major; never raises."""
    return MeaningResolver(transport).document(document)


def offline_meanings(
    document: Any, versions: Sequence[tuple[UUID, int, str]] = ()
) -> list[ColumnMeaning]:
    """Bindings of ``document`` with no meaning text, carrying the recorded term versions."""
    recorded = {(term_id, major): version for term_id, major, version in versions}
    return [
        unavailable(b, version=recorded.get((b.term_id, b.major)))
        for b in extract_bindings(document)
    ]
