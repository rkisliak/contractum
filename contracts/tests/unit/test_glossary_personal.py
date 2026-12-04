"""The personal lists' strict cursors and their SQL clauses, without a database."""

from __future__ import annotations

import base64
import uuid
from collections.abc import Callable
from datetime import UTC, date, datetime

import pytest
from dc_auth.authorizer import FolderScope
from dc_contracts.glossary import personal
from dc_contracts.glossary.visibility import TermScopes
from dc_core.problems import ProblemError
from sqlalchemy.dialects import postgresql

pytestmark = pytest.mark.unit

TERM = uuid.UUID("019aaaaa-aaaa-7aaa-8aaa-aaaaaaaaaaaa")
EMPTY = FolderScope(all=False)
EVERYTHING = FolderScope(all=True)


def _b64(text: str) -> str:
    return base64.urlsafe_b64encode(text.encode()).decode().rstrip("=")


def _refused(decode: Callable[[str], object], raw: str) -> None:
    with pytest.raises(ProblemError) as refused:
        decode(raw)
    assert refused.value.status == 422
    assert refused.value.extensions["errors"][0]["pointer"] == "/query/cursor"


def test_the_overdue_cursor_round_trips_and_refuses_every_other_spelling() -> None:
    day = date(2032, 2, 29)
    cursor = personal.encode_overdue_cursor(day, TERM)
    assert personal.decode_overdue_cursor(cursor) == (day, TERM)
    for raw in (
        cursor + "=",
        "%%%",
        "x" * 129,
        _b64(f"o:2032-02-30:{TERM}"),
        _b64(f"o:20320229:{TERM}"),
        _b64(f"o:2032-02-29:{str(TERM).upper()}"),
        _b64(f"o:2032-02-29{TERM}"),
        _b64(f"m:{TERM}"),
    ):
        _refused(personal.decode_overdue_cursor, raw)


def test_the_my_proposals_cursor_round_trips_and_refuses_every_other_spelling() -> None:
    cursor = personal.encode_mine_cursor(TERM)
    assert personal.decode_mine_cursor(cursor) == TERM
    for raw in (cursor[:-1], _b64(f"m:{str(TERM).upper()}"), _b64(f"m:{TERM}x"), _b64(f"v:{TERM}")):
        _refused(personal.decode_mine_cursor, raw)


def test_the_notice_cursor_round_trips_and_refuses_every_other_spelling() -> None:
    moment = datetime(2032, 2, 29, 10, 15, 30, 123456, tzinfo=UTC)
    cursor = personal.encode_notice_cursor(moment, TERM)
    assert personal.decode_notice_cursor(cursor) == (moment, TERM)
    micros = base64.urlsafe_b64decode(cursor + "==").decode().split(":")[1]
    for raw in (
        _b64(f"d:0{micros}:{TERM}"),
        _b64(f"d:-{micros}:{TERM}"),
        _b64(f"d:{'9' * 19}:{TERM}"),
        _b64(f"d:{micros}:{str(TERM).upper()}"),
        _b64(f"p:{micros}:{TERM}"),
    ):
        _refused(personal.decode_notice_cursor, raw)


def _scopes(read_approved: FolderScope) -> TermScopes:
    return TermScopes(read_approved=read_approved, ancestors=frozenset(), read=EMPTY)


def test_the_overdue_clause_needs_visibility_and_an_owner_or_approve_scope() -> None:
    today = date(2032, 2, 29)
    # Nothing visible, or nothing the caller answers for: no query at all.
    assert (
        personal.overdue_clause(
            today=today, grantees={("user", "local:a")}, approve=EVERYTHING, scopes=_scopes(EMPTY)
        )
        is None
    )
    assert (
        personal.overdue_clause(
            today=today, grantees=set(), approve=EMPTY, scopes=_scopes(EVERYTHING)
        )
        is None
    )
    clause = personal.overdue_clause(
        today=today, grantees={("user", "local:a")}, approve=EMPTY, scopes=_scopes(EVERYTHING)
    )
    assert clause is not None
    sql = str(clause.compile(dialect=postgresql.dialect(), compile_kwargs={"literal_binds": True}))
    assert "glossary_term.state = 'approved'" in sql
    assert "glossary_term.review_by < '2032-02-29'" in sql
    assert "(glossary_term_version.owner_type, glossary_term_version.owner_id) IN" in sql
    assert "'local:a'" in sql


def test_notices_are_the_callers_recent_decisions_by_someone_else() -> None:
    clause = personal.notices_clause("local:me")
    sql = str(clause.compile(dialect=postgresql.dialect(), compile_kwargs={"literal_binds": True}))
    assert "glossary_term_version.proposed_by = 'local:me'" in sql
    assert "glossary_term_version.decided_by != 'local:me'" in sql
    assert "glossary_notice_dismissal.principal_id = 'local:me'" in sql
    assert "NOT (EXISTS" in sql
    assert personal.NOTICE_DAYS == 30
