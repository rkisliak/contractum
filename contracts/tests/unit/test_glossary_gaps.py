"""Glossary edge paths that need no database: guards, empty inputs and error mappings.

Each test drives one branch of a glossary module through its own function, with the few
collaborators it touches replaced by small fakes. Nothing here weakens a database-backed test.
"""

from __future__ import annotations

import asyncio
import json
import uuid
from datetime import date
from types import SimpleNamespace
from typing import Any

import pytest
from dc_auth.authorizer import AuthorizerUnavailable, FolderScope
from dc_auth.authz_wire import PrincipalRef
from dc_auth.principal import Principal
from dc_contracts.glossary import clustering, service
from dc_contracts.glossary.clustering import Observation, cluster
from dc_contracts.glossary.detector import (
    MAX_COLUMNS_PER_DOCUMENT,
    CandidateDetector,
    extract_columns,
)
from dc_contracts.glossary.facts import (
    TermFacts,
    _state_of,
    draft_term_resolver,
    recheck_term_facts,
)
from dc_contracts.glossary.history import _inline
from dc_contracts.glossary.impact_preview import new_matches
from dc_contracts.glossary.importer import (
    FIELD_PROBLEMS,
    JSON_MEDIA_TYPE,
    NUL_VALUE,
    ImportCaps,
    RowError,
    _check_record,
    _resolve_owners,
    parse_import,
)
from dc_contracts.glossary.keys import abbreviation_keys, rebuild_term_keys
from dc_contracts.glossary.matcher import chain_conflicts, similar_terms
from dc_contracts.glossary.models import UNIQUE_PENDING_PROPOSAL_INDEX
from dc_contracts.glossary.term_matches import (
    BindingRef,
    KeyHit,
    MatchedTerm,
    group_matches,
    resolve_binding_specs,
)
from dc_contracts.glossary.uploads import NOT_TEXT, _clean
from dc_contracts.glossary.usage import _minor_of, _updates_for
from dc_contracts.glossary.visibility import TermScopes, load_term_scopes
from dc_contracts.settings import ContractsSettings
from dc_core.problems import ProblemError
from sqlalchemy.exc import IntegrityError
from structlog.testing import capture_logs

pytestmark = pytest.mark.unit

PRINCIPAL = Principal(
    id="fake:steward",
    type="user",
    display="steward",
    issuer="https://issuer.test",
    subject="steward",
    via="jwt",
    scopes=frozenset({"api"}),
)
NOBODY = TermScopes(
    read_approved=FolderScope(all=False),
    ancestors=frozenset(),
    read=FolderScope(all=False),
)


class _Result:
    def __init__(self, rows: list[Any]) -> None:
        self._rows = rows

    def scalar_one_or_none(self) -> Any:
        return self._rows[0] if self._rows else None

    def scalars(self) -> list[Any]:
        return self._rows


class _Session:
    """A session whose every statement answers the same canned rows."""

    def __init__(self, rows: list[Any] | None = None) -> None:
        self.rows = rows or []

    async def execute(self, _statement: Any) -> _Result:
        return _Result(self.rows)


def _problem(exc: pytest.ExceptionInfo[ProblemError]) -> tuple[int, str]:
    return exc.value.status, exc.value.slug


# ---- clustering-free pure helpers ------------------------------------------------------------


def test_a_term_state_that_is_not_published_is_not_found_for_a_released_minor() -> None:
    assert _state_of("rejected", 1, 1, 0) == "not_found"
    assert _state_of("withdrawn", None, 1, 0) == "not_found"
    # An approved term with no current major (its head was never released) has nothing to pin.
    assert _state_of("approved", None, 1, 0) == "not_found"
    assert _state_of("approved", 2, 1, 0) == "superseded"


def test_a_constant_with_a_quote_is_refused_in_the_sql_text() -> None:
    with pytest.raises(ValueError, match="quote"):
        _inline("it's")


def test_a_version_with_no_matching_column_is_left_out_of_the_new_matches() -> None:
    hit, miss = uuid.uuid4(), uuid.uuid4()

    def document(column: str) -> dict[str, Any]:
        return {
            "schema": [{"name": "t", "properties": [{"name": column, "logicalType": "string"}]}]
        }

    found = new_matches(
        {hit: document("customer_id"), miss: document("other")}, frozenset({"customer id"})
    )
    assert list(found) == [hit]
    assert [column.key for column in found[hit]] == ["customer id"]


def test_a_repeated_base_key_adds_its_abbreviation_spelling_once() -> None:
    keys = abbreviation_keys(["cust id", "cust id"], {"cust": "customer"})
    assert keys == ["customer id"]


def test_an_abbreviation_that_cuts_to_an_existing_key_is_left_out() -> None:
    # The variant of "cust id" is "customer id", which the term already holds as a base key.
    assert abbreviation_keys(["cust id", "customer id"], {"cust": "customer"}) == []


def test_a_second_hit_that_ranks_lower_does_not_replace_the_first() -> None:
    def hit(state: str) -> KeyHit:
        return KeyHit(
            key="customer id",
            name_key="customer id",
            term=MatchedTerm(
                term_id=uuid.UUID(int=1),
                name="Customer ID",
                state=state,
                major=1,
                matched_on="name",
                meaning_preview="m",
                logical_type="string",
                classification="internal",
            ),
        )

    [match] = group_matches(
        ["customer_id"], {"customer id": ["customer_id"]}, [hit("approved"), hit("proposed")]
    )
    assert [term.state for term in match.terms] == ["approved"]


def test_the_usage_minor_of_a_version_text_needs_the_pinned_major_and_digits() -> None:
    assert _minor_of(None, 1) is None
    assert _minor_of("2.3", 1) is None
    assert _minor_of("1.x", 1) is None
    assert _minor_of("1.4", 1) == 4


def test_an_extra_cell_value_that_is_not_text_is_refused() -> None:
    assert _clean(7) == (None, NOT_TEXT)
    assert _clean(None) == (None, None)


def test_a_nul_in_an_optional_import_field_refuses_the_row_with_one_error() -> None:
    record = {
        "name": "Customer ID",
        "meaning": "What a customer keeps.",
        "logical_type": "string",
        "classification": "internal",
        "pii": False,
        "owner": "stewards",
        "format": "a\x00b",
    }
    parsed, errors = _check_record(4, record)
    assert parsed is None
    assert errors == [RowError(4, "format", NUL_VALUE)]


def test_a_document_with_more_columns_than_the_cap_is_read_up_to_the_cap() -> None:
    properties = [
        {"name": f"c{i}", "logicalType": "string"} for i in range(MAX_COLUMNS_PER_DOCUMENT + 3)
    ]
    columns = extract_columns({"schema": [{"name": "t", "properties": properties}]})
    assert len(columns) == MAX_COLUMNS_PER_DOCUMENT


# ---- empty inputs answer without a query -----------------------------------------------------


async def test_no_keys_or_no_visible_state_means_no_conflict_and_no_query() -> None:
    assert await chain_conflicts(None, uuid.uuid4(), [], []) == []  # type: ignore[arg-type]
    assert await similar_terms(None, NOBODY, "Customer ID", uuid.uuid4(), []) == []  # type: ignore[arg-type]


async def test_a_caller_who_sees_no_term_gets_unknown_binding_specs() -> None:
    ref = BindingRef(uuid.uuid4(), 1)
    [spec] = await resolve_binding_specs(None, NOBODY, [uuid.uuid4()], [ref])  # type: ignore[arg-type]
    assert spec.status == "not_available"
    assert spec.term_id == ref.term_id


async def test_updates_for_no_contract_is_empty() -> None:
    async def scopes() -> TermScopes:
        return NOBODY

    assert await _updates_for(None, [], scopes) == []  # type: ignore[arg-type]


async def test_a_related_list_with_no_ids_has_no_visible_terms() -> None:
    assert await service.visible_related_terms(None, [], NOBODY) == []  # type: ignore[arg-type]


# ---- identity answers ------------------------------------------------------------------------


class _Directory:
    def __init__(self, error: Exception | None = None) -> None:
        self.error = error

    async def known_principals(self, _principal: Principal, _refs: Any) -> frozenset[PrincipalRef]:
        assert self.error is not None
        raise self.error

    async def lookup_principals(
        self, _principal: Principal, _names: Any
    ) -> dict[str, PrincipalRef]:
        assert self.error is not None
        raise self.error


async def test_an_owner_other_than_the_caller_needs_a_directory_that_answers() -> None:
    owner = PrincipalRef(type="user", id="fake:someone")
    no_directory = object()
    with pytest.raises(ProblemError) as missing:
        await service.check_owner(no_directory, PRINCIPAL, owner)
    assert _problem(missing) == (503, "service-unavailable")
    unavailable = _Directory(AuthorizerUnavailable())
    with pytest.raises(ProblemError) as down:
        await service.check_owner(unavailable, PRINCIPAL, owner)
    assert _problem(down) == (503, "service-unavailable")


async def test_the_import_owner_lookup_needs_names_and_a_directory_that_answers() -> None:
    parsed = SimpleNamespace(data=SimpleNamespace(owner="stewards"))
    assert await _resolve_owners(object(), PRINCIPAL, []) == {}
    unavailable = _Directory(AuthorizerUnavailable())
    with pytest.raises(ProblemError) as down:
        await _resolve_owners(unavailable, PRINCIPAL, [parsed])  # type: ignore[list-item]
    assert _problem(down) == (503, "service-unavailable")


async def test_term_scopes_are_a_503_when_the_authorizer_cannot_answer_scopes() -> None:
    request = SimpleNamespace(
        app=SimpleNamespace(state=SimpleNamespace(authorizer_factory=lambda _request: object())),
        state=SimpleNamespace(principal=PRINCIPAL),
    )
    with pytest.raises(ProblemError) as refused:
        await load_term_scopes(request)  # type: ignore[arg-type]
    assert _problem(refused) == (503, "service-unavailable")


# ---- service guards --------------------------------------------------------------------------


class _Orig:
    def __init__(self, constraint: str | None) -> None:
        self.diag = SimpleNamespace(constraint_name=constraint)


class _FlushSession:
    def __init__(self, constraint: str | None) -> None:
        self.constraint = constraint

    async def flush(self) -> None:
        raise IntegrityError("INSERT", {}, _Orig(self.constraint))  # type: ignore[arg-type]


async def test_a_flushed_proposal_maps_the_pending_index_and_reraises_other_errors() -> None:
    pending_session = _FlushSession(UNIQUE_PENDING_PROPOSAL_INDEX)
    with pytest.raises(ProblemError) as pending:
        await service._flush_proposal(pending_session)  # type: ignore[arg-type]
    assert _problem(pending) == (409, "term-has-pending-proposal")
    other_session = _FlushSession("some_other_constraint")
    with pytest.raises(IntegrityError):
        await service._flush_proposal(other_session)  # type: ignore[arg-type]


async def test_an_unknown_term_or_proposal_is_the_one_404() -> None:
    unknown = uuid.uuid4()
    empty: Any = _Session()
    content: Any = None
    for call in (
        service.locked_term(empty, unknown),
        service.precheck_change(empty, unknown, content),
        service.locked_proposal(empty, unknown),
    ):
        with pytest.raises(ProblemError) as missing:
            await call
        assert _problem(missing) == (404, "not-found")
    with pytest.raises(ProblemError) as gone:
        await service.deprecate_term(
            SimpleNamespace(session=empty),  # type: ignore[arg-type]
            unknown,
            actor_id="fake:steward",
            replaced_by=None,
            is_visible=lambda _term: True,
        )
    assert _problem(gone) == (404, "not-found")


async def test_confirming_a_term_that_is_not_approved_is_a_409() -> None:
    term = SimpleNamespace(state="proposed", current_version_id=None)
    uow = SimpleNamespace(session=_Session([term]))
    term_id = uuid.uuid4()
    with pytest.raises(ProblemError) as refused:
        await service.confirm_review(
            uow,  # type: ignore[arg-type]
            term_id,
            actor_id="fake:steward",
            review_by=None,
            today=date(2026, 1, 1),
        )
    assert _problem(refused) == (409, "term-not-approved")


async def test_related_terms_the_proposer_already_sees_are_not_added_back(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    related = uuid.uuid4()
    head = SimpleNamespace(related_term_ids=[related])

    async def load_version(_session: Any, _version_id: Any) -> Any:
        return head

    monkeypatch.setattr(service, "load_version", load_version)
    term = SimpleNamespace(current_version_id=uuid.uuid4(), latest_version_id=None)
    content: Any = SimpleNamespace(related_term_ids=())
    kept = await service.keep_hidden_related(
        _Session([SimpleNamespace(id=related)]),  # type: ignore[arg-type]
        term,  # type: ignore[arg-type]
        content,
        lambda _term: True,
    )
    assert kept is content


# ---- the detector loop and its errors --------------------------------------------------------


class _Boom(Exception):
    pass


async def test_a_pass_that_is_cancelled_ends_the_loop_and_releases_the_lock(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    worker = CandidateDetector(
        None,  # type: ignore[arg-type]
        ContractsSettings(database_url="postgresql+psycopg://x:x@127.0.0.1:1/x"),
    )
    lock = object()
    closed: list[Any] = []

    async def try_lock() -> Any:
        return lock

    async def close_lock(conn: Any) -> None:
        closed.append(conn)

    async def pass_once() -> tuple[int, int]:
        raise asyncio.CancelledError

    monkeypatch.setattr(worker, "_try_lock", try_lock)
    monkeypatch.setattr(worker, "_close_lock", close_lock)
    monkeypatch.setattr(worker, "pass_once", pass_once)
    with pytest.raises(asyncio.CancelledError):
        await worker.run()
    assert closed == [lock]


async def test_a_failing_pass_is_logged_by_class_and_the_loop_sleeps_on(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    worker = CandidateDetector(
        None,  # type: ignore[arg-type]
        ContractsSettings(database_url="postgresql+psycopg://x:x@127.0.0.1:1/x"),
    )
    sleeps: list[float] = []

    async def try_lock() -> Any:
        return object()

    async def close_lock(_conn: Any) -> None:
        return None

    async def pass_once() -> tuple[int, int]:
        raise _Boom

    async def sleep(interval: float) -> None:
        sleeps.append(interval)
        raise asyncio.CancelledError

    monkeypatch.setattr(worker, "_try_lock", try_lock)
    monkeypatch.setattr(worker, "_close_lock", close_lock)
    monkeypatch.setattr(worker, "pass_once", pass_once)
    monkeypatch.setattr(worker, "_sleep", sleep)
    with capture_logs() as logs, pytest.raises(asyncio.CancelledError):
        await worker.run()
    assert [e["error"] for e in logs if e["event"] == "glossary_detect_failed"] == ["_Boom"]
    assert len(sleeps) == 1


async def test_a_term_with_no_version_has_no_key_rows() -> None:
    term = SimpleNamespace(id=uuid.uuid4(), current_version_id=None, latest_version_id=None)
    assert await rebuild_term_keys(_Session(), term, {}) == []  # type: ignore[arg-type]


async def test_recheck_without_a_document_or_bound_terms_has_nothing_to_compare() -> None:
    assert await recheck_term_facts(None, TermFacts(facts={}), []) is True  # type: ignore[arg-type]


async def test_a_draft_that_is_gone_resolves_to_no_facts() -> None:
    resolve = draft_term_resolver(uuid.uuid4(), uuid.uuid4(), [uuid.uuid4()])
    facts = await resolve(_Session())  # type: ignore[arg-type]
    assert facts.facts == {}


def test_the_pair_budget_stops_the_fuzzy_links_without_a_callback(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    compared: list[tuple[str, str]] = []

    def linked(first: str, second: str, *_: object) -> bool:
        compared.append((first, second))
        return False

    monkeypatch.setattr(clustering, "_linked", linked)
    monkeypatch.setattr(clustering, "MAX_COMPARED_PAIRS", 5)
    observations = [
        Observation(
            key=f"orders word{i}",
            spelling=f"orders_word{i}",
            type_family="string",
            sources=frozenset({"s"}),
        )
        for i in range(10)
    ]

    result = cluster(observations, {})

    assert len(compared) == 5
    assert sum(len(item.members) for item in result) == 10


def test_a_row_whose_name_is_not_text_is_a_name_error_and_joins_no_duplicate_check() -> None:
    document = [
        {
            "name": 5,
            "meaning": "What it means.",
            "logical_type": "string",
            "classification": "internal",
            "pii": False,
            "owner": "stewards",
        }
    ]
    parsed = parse_import(json.dumps(document).encode(), JSON_MEDIA_TYPE, ImportCaps(max_rows=10))
    assert [(e.row, e.field, e.problem) for e in parsed.errors] == [
        (1, "name", FIELD_PROBLEMS["name"])
    ]
    assert parsed.rows == ()
