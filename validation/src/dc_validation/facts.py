"""Reference facts for cel-2 rules: the ``refs`` binding of a run (D-153, VAL-04, VAL-05).

Rules cannot do I/O, so everything a contract references is resolved before evaluation into
string-keyed maps whose keys are the references as written and whose values are tri-state
(``found``, ``not_found``, ``unverifiable``); only ``not_found`` can fail a rule. Elements and
servers are answered by the document itself (``dc_odcs.element_refs``); contract links and
glossary term facts arrive in the run request (validation never calls contracts); people and teams
come from identity.

Term facts (BIND-02) are keyed on the wire by ``dc_odcs.term_fact_key`` (``"<uuid>/<major>"``).
``refs.terms`` is keyed by each binding URL exactly as the document writes it, on any host; a
binding without a sent fact is ``{"state": "unverifiable"}``, which never fails a rule.
"""

from __future__ import annotations

import logging
import time
import uuid
from collections.abc import Callable
from datetime import datetime
from typing import Annotated, Any, Literal

from dc_auth.authorizer import FolderFacts
from dc_auth.principal import Principal
from dc_core.problems import ProblemError
from dc_odcs import (
    MAX_MATCH_KEY_CHARS,
    MAX_REFS,
    MAX_VERSION_CHARS,
    TERM_FACT_KEY_PATTERN,
    TooManyLinks,
    extract_contract_refs,
    extract_term_bindings,
    reference_inputs,
    resolve_internal,
    string_at,
    term_fact_key,
    too_many_links,
)
from pydantic import BaseModel, ConfigDict, Field, StringConstraints

from dc_validation.ingest import rejection_to_problem
from dc_validation.report import (
    ValidationGlossaryBindingOut,
    ValidationGlossaryOut,
    ValidationLinkCountsOut,
    ValidationRefCountsOut,
    ValidationRefFactsSummaryOut,
    ValidationTermCountsOut,
)

_log = logging.getLogger(__name__)

LinkState = Literal["published", "unpublished_or_draft_only", "not_found"]

# The longest reference string and the most links a run request may carry facts for.
MAX_LINK_KEY_CHARS = 2048
MAX_LINK_FACTS = 200

_LinkKey = Annotated[str, StringConstraints(min_length=1, max_length=MAX_LINK_KEY_CHARS)]


class ValidationLinkFactIn(BaseModel):
    """What contracts found out about one link: its state and the version a link pins."""

    model_config = ConfigDict(extra="forbid")

    state: LinkState
    # The shared cap (WR-01): a pin is part of a link of at most MAX_LINK_KEY_CHARS, and a smaller
    # literal here made a link to a long CI version a 422 for the whole run (a permanent 503).
    pinned_version: str | None = Field(default=None, max_length=MAX_VERSION_CHARS)
    pinned_published: bool | None = None


class ValidationRefFactsIn(BaseModel):
    """Facts about the document's contract links, sent by contracts (D-153, D-125)."""

    model_config = ConfigDict(extra="forbid")

    contracts: dict[_LinkKey, ValidationLinkFactIn] = Field(
        default_factory=dict, max_length=MAX_LINK_FACTS
    )


# The glossary field limits (contracts ``glossary/fields.py``), restated: validation never imports
# contracts. A version is "M.m" with each part at most 2147483647 (23 characters).
_TERM_VERSION_MAX_CHARS = 23
_TERM_TYPE_MAX_CHARS = 32
_TERM_FORMAT_MAX_CHARS = 64
_TERM_UNIT_MAX_CHARS = 32
_TERM_MAX_ALLOWED_VALUES = 100
_TERM_ALLOWED_VALUE_MAX_CHARS = 200

TermFactState = Literal["approved", "superseded", "deprecated", "proposed", "not_found"]
_TermFactKey = Annotated[str, StringConstraints(pattern=TERM_FACT_KEY_PATTERN)]
_AllowedValue = Annotated[str, StringConstraints(max_length=_TERM_ALLOWED_VALUE_MAX_CHARS)]


class ValidationTermFactIn(BaseModel):
    """What contracts resolved one bound term major to: its state and the version's spec fields.

    Never the meaning, the examples or the synonyms. ``proposed`` and ``not_found`` carry no
    version and no spec fields.
    """

    model_config = ConfigDict(extra="forbid")

    state: TermFactState
    term_id: uuid.UUID | None = None
    major: int | None = Field(default=None, ge=1, le=999999)
    version: str | None = Field(default=None, max_length=_TERM_VERSION_MAX_CHARS)
    logical_type: str | None = Field(default=None, max_length=_TERM_TYPE_MAX_CHARS)
    format: str | None = Field(default=None, max_length=_TERM_FORMAT_MAX_CHARS)
    unit: str | None = Field(default=None, max_length=_TERM_UNIT_MAX_CHARS)
    classification: str | None = Field(default=None, max_length=_TERM_TYPE_MAX_CHARS)
    pii: bool | None = None
    allowed_values: list[_AllowedValue] | None = Field(
        default=None, max_length=_TERM_MAX_ALLOWED_VALUES
    )


# The ``term_facts`` member of the run request; at most ``MAX_TERM_BINDINGS`` entries.
TermFactsIn = dict[_TermFactKey, ValidationTermFactIn]


class ValidationTermKeyIn(BaseModel):
    """One matching key contracts found (MAND-01 to MAND-03): when an approved term first had it."""

    model_config = ConfigDict(extra="forbid")

    since: datetime


# A column key (``dc_odcs.match_key``), cut to ``MAX_MATCH_KEY_CHARS`` on both sides.
_TermMatchKey = Annotated[str, StringConstraints(min_length=1, max_length=MAX_MATCH_KEY_CHARS)]
# The ``term_keys`` member of the run request; at most ``MAX_TERM_BINDINGS`` entries.
TermKeysIn = dict[_TermMatchKey, ValidationTermKeyIn]


RefState = Literal["found", "not_found", "unverifiable"]
_UNVERIFIABLE: RefState = "unverifiable"
_CACHE_MAX_ENTRIES = 10_000


class PrincipalCache:
    """A small per-process TTL memory of identity's definite answers (D-153).

    Keyed by ``(asking principal id, kind, name)``, so one caller's answers are never served to
    another (identity's answer depends on who asks). Only ``found`` and ``not_found`` are kept: an
    ``unverifiable`` answer means identity could not tell, and an outage must not stick. A bounded
    dict (oldest out), not ``cachetools``: no package is added for it.
    """

    def __init__(
        self,
        ttl_s: float,
        *,
        max_entries: int = _CACHE_MAX_ENTRIES,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self._ttl = ttl_s
        self._max = max_entries
        self._clock = clock
        self._entries: dict[tuple[str, str, str], tuple[float, RefState]] = {}

    def get(self, key: tuple[str, str, str]) -> RefState | None:
        entry = self._entries.get(key)
        if entry is None:
            return None
        if entry[0] <= self._clock():
            del self._entries[key]
            return None
        return entry[1]

    def put(self, key: tuple[str, str, str], state: RefState) -> None:
        if state == _UNVERIFIABLE or self._ttl <= 0:
            return
        now = self._clock()
        if len(self._entries) >= self._max:
            for stale in [k for k, (expires, _) in self._entries.items() if expires <= now]:
                del self._entries[stale]
            while len(self._entries) >= self._max:
                del self._entries[next(iter(self._entries))]
        self._entries[key] = (now + self._ttl, state)


def _cache_of(app_state: Any) -> PrincipalCache:
    cache = getattr(app_state, "principal_cache", None)
    if not isinstance(cache, PrincipalCache):
        cache = PrincipalCache(app_state.settings.principal_cache_ttl_s)
        app_state.principal_cache = cache
    return cache


def _team_state(
    cache: Any, principal: Principal, facts: FolderFacts, team_name: str
) -> tuple[RefState, bool]:
    """The state known without asking identity, and whether identity must be asked."""
    if facts.kind == "team" and facts.slug.lower() == team_name.lower():
        return "found", False
    cached = cache.get((principal.id, "group", team_name))
    return cached or _UNVERIFIABLE, cached is None


def _cached_users(
    cache: Any, principal: Principal, users: tuple[str, ...], cap: int
) -> tuple[dict[str, RefState], list[str]]:
    """The user states known from the cache, and the names under the cap still to be asked."""
    states: dict[str, RefState] = {}
    ask: list[str] = []
    for position, name in enumerate(users):
        cached = None if position >= cap else cache.get((principal.id, "user", name))
        states[name] = cached or _UNVERIFIABLE
        if cached is None and position < cap:
            ask.append(name)
    return states, ask


async def resolve_people(
    app_state: Any,
    principal: Principal,
    facts: FolderFacts,
    users: tuple[str, ...],
    team_name: str | None,
    authorizer: Any | None,
) -> tuple[dict[str, RefState], dict[str, RefState]]:
    """``(principals, teams)`` maps for the member usernames and the team name (D-153).

    The owning Team folder's slug answers the team name locally (case-insensitive); everything
    else is asked of identity once per distinct name, through the cache. Names past the per-kind
    cap, and every name when identity cannot answer, stay ``unverifiable``.
    """
    cap: int = app_state.settings.max_refs_per_kind
    cache = _cache_of(app_state)
    principals, ask_users = _cached_users(cache, principal, users, cap)
    teams: dict[str, RefState] = {}
    ask_groups: list[str] = []
    if team_name is not None:
        teams[team_name], unknown = _team_state(cache, principal, facts, team_name)
        if unknown:
            ask_groups.append(team_name)
    if authorizer is None or not (ask_users or ask_groups):
        return principals, teams
    try:
        answer = await authorizer.resolve_principals(principal, ask_users, ask_groups)
    except ProblemError:
        _log.warning("principal_resolve_refused")
        return principals, teams
    for name in ask_users:
        state: RefState = answer.users.get(name, _UNVERIFIABLE)
        principals[name] = state
        cache.put((principal.id, "user", name), state)
    for name in ask_groups:
        state = answer.groups.get(name, _UNVERIFIABLE)
        teams[name] = state
        cache.put((principal.id, "group", name), state)
    return principals, teams


def summarise_refs(refs: dict[str, Any]) -> ValidationRefFactsSummaryOut:
    """Counts per kind and state of a ``refs`` binding; never a reference string (D-157)."""

    def counts(kind: str) -> ValidationRefCountsOut:
        values = list(refs.get(kind, {}).values())
        return ValidationRefCountsOut(
            found=values.count("found"),
            not_found=values.count("not_found"),
            unverifiable=values.count("unverifiable"),
        )

    states = [fact.get("state") for fact in refs.get("contracts", {}).values()]
    term_states = [fact.get("state") for fact in refs.get("terms", {}).values()]
    return ValidationRefFactsSummaryOut(
        elements=counts("elements"),
        servers=counts("servers"),
        principals=counts("principals"),
        teams=counts("teams"),
        contracts=ValidationLinkCountsOut(
            published=states.count("published"),
            unpublished_or_draft_only=states.count("unpublished_or_draft_only"),
            not_found=states.count("not_found"),
            unverifiable=states.count("unverifiable"),
        ),
        terms=ValidationTermCountsOut(
            approved=term_states.count("approved"),
            superseded=term_states.count("superseded"),
            deprecated=term_states.count("deprecated"),
            proposed=term_states.count("proposed"),
            not_found=term_states.count("not_found"),
            unverifiable=term_states.count("unverifiable"),
        ),
    )


def glossary_section(document: Any, refs: dict[str, Any]) -> ValidationGlossaryOut:
    """The report's ``glossary`` section: each binding, in document order, with what it resolved to.

    ``refs["terms"]`` (from ``term_facts``) holds the fact for every binding URL, so a binding with
    no fact cannot occur; it would read ``unverifiable``. Ids, majors, versions and states only.
    """
    terms: dict[str, Any] = refs.get("terms", {})
    rows: list[ValidationGlossaryBindingOut] = []
    for binding in extract_term_bindings(document):
        raw = string_at(document, binding.pointer)
        fact = terms.get(raw, {}) if raw is not None else {}
        version = fact.get("version")
        rows.append(
            ValidationGlossaryBindingOut(
                pointer=binding.pointer,
                term_id=binding.term_id,
                major=binding.major,
                version=version if isinstance(version, str) else None,
                state=fact.get("state", "unverifiable"),
            )
        )
    return ValidationGlossaryOut(bindings=rows)


def contract_facts(
    document: Any, ref_facts: ValidationRefFactsIn | None
) -> dict[str, dict[str, Any]]:
    """Every link string of the document is a key; no fact for it means ``unverifiable``.

    No link is dropped: the facts stop at ``MAX_LINK_FACTS`` (the request model), the keys never
    do, so a rule over ``refs.contracts`` sees every link and one without a fact fails closed. A
    document over the gate's ``MAX_REFS`` is 422 ``too-many-links``, never a shortened key set.
    """
    sent = {} if ref_facts is None else ref_facts.contracts
    try:
        # Every link string, not every target (IN-04): two links to one contract may pin two
        # versions.
        links = extract_contract_refs(document, max_refs=MAX_REFS, distinct="raw")
    except TooManyLinks as exc:
        raise rejection_to_problem(too_many_links(exc)) from exc
    out: dict[str, dict[str, Any]] = {}
    for link in links:
        raw = string_at(document, link.pointer)
        if raw is None or raw in out:
            continue
        fact = sent.get(raw)
        out[raw] = {"state": "unverifiable"} if fact is None else fact.model_dump(mode="json")
    for raw, fact in sent.items():
        out.setdefault(raw, fact.model_dump(mode="json"))
    return out


def term_facts(
    document: Any, sent: dict[str, ValidationTermFactIn] | None
) -> dict[str, dict[str, Any]]:
    """``refs.terms``: every binding URL of the document, mapped to the fact sent for its key.

    The key is the URL as written (any host); two URLs naming one ``(term, major)`` share the fact.
    A binding without a fact (none sent, a resolver outage, a save over the wire budget) is
    ``unverifiable``. A document over the binding cap is 422 ``too-many-links``.
    """
    facts = {} if sent is None else sent
    try:
        bindings = extract_term_bindings(document)
    except TooManyLinks as exc:
        raise rejection_to_problem(too_many_links(exc)) from exc
    out: dict[str, dict[str, Any]] = {}
    for binding in bindings:
        raw = string_at(document, binding.pointer)
        if raw is None or raw in out:
            continue
        fact = facts.get(term_fact_key(binding.term_id, binding.major))
        out[raw] = (
            {"state": "unverifiable"}
            if fact is None
            else fact.model_dump(mode="json", exclude_unset=True)
        )
    return out


async def build_refs(
    app_state: Any,
    principal: Principal,
    facts: FolderFacts,
    document: Any,
    ref_facts: ValidationRefFactsIn | None,
    *,
    authorizer: Any | None = None,
    sent_terms: dict[str, ValidationTermFactIn] | None = None,
) -> dict[str, Any]:
    """The ``refs`` binding: elements, servers, contracts, principals, teams and terms."""
    settings = app_state.settings
    cap = settings.max_refs_per_kind
    inputs = reference_inputs(document)
    internal = resolve_internal(document, inputs, max_refs=cap)
    principals, teams = await resolve_people(
        app_state, principal, facts, inputs.user_names, inputs.team_name, authorizer
    )
    return {
        "elements": internal["elements"],
        "servers": internal["servers"],
        "contracts": contract_facts(document, ref_facts),
        "principals": principals,
        "teams": teams,
        "terms": term_facts(document, sent_terms),
    }


__all__ = [
    "MAX_LINK_FACTS",
    "TermFactsIn",
    "TermKeysIn",
    "ValidationTermKeyIn",
    "PrincipalCache",
    "ValidationLinkFactIn",
    "ValidationRefFactsIn",
    "ValidationTermFactIn",
    "build_refs",
    "contract_facts",
    "glossary_section",
    "resolve_people",
    "summarise_refs",
    "term_facts",
]
