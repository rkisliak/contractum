"""Glossary list and search: filters, typo-tolerant matching, A-Z letters and keyset pages.

One statement for the page and one for the letters, both trimmed by ``visible_terms_clause``
(the visibility rule as SQL), with every value a bound parameter. A caller who can see no term
gets an empty page without any query. There is no total or count anywhere: ``letters`` (the first
letters among the caller's visible terms under the same filters, at most 27) is the only summary,
and it is computed with the same clause, so it says nothing the caller could not list.

Each row stands for its term's head version: the approved one, else the newest proposal.

Matching, for a non-empty query ``q`` (stripped):

* 1 or 2 characters: names that start with ``q``, case-insensitive, ``%`` and ``_`` literal.
* 3 or more: ``normalise_name(q)`` against the term's key rows (``glossary_term_key``: name,
  synonyms and their abbreviation spellings) by trigram word similarity at 0.4, set for the read
  transaction only (the default 0.6 misses short typos such as "custimer"), or ``q`` against the
  head version's meaning (``websearch_to_tsquery('english', q)``). The best key row says which
  synonym or abbreviation matched.

Order and cursors. An empty ``q`` orders by ``(name key, id)`` with an ``n:`` cursor; a non-empty
``q`` by ``(rank bucket descending, name key, id)`` with an ``r:`` cursor, where the bucket is the
score times 1000, rounded. Both cursors carry every sort value of the page's last row, so the
next page never reads that row, and both are strict: one position has exactly one cursor, and a
cursor of the other order is a 422. Rows inserted between two pages never make a page repeat or
skip a row.
"""

from __future__ import annotations

import base64
import binascii
import re
import uuid
from collections.abc import Collection
from dataclasses import dataclass
from datetime import date
from typing import Any

from dc_odcs.terms import normalise_name
from sqlalchemy import (
    ColumnElement,
    Float,
    Integer,
    Select,
    and_,
    case,
    cast,
    func,
    literal,
    null,
    or_,
    select,
    tuple_,
)
from sqlalchemy.dialects.postgresql import REGCONFIG, distinct_on
from sqlalchemy.ext.asyncio import AsyncSession

from dc_contracts.glossary.models import (
    TERM_STATES,
    GlossaryTerm,
    GlossaryTermKey,
    GlossaryTermVersion,
)
from dc_contracts.glossary.service import field_error
from dc_contracts.glossary.visibility import TermScopes, visible_terms_clause
from dc_contracts.search import like_escape

MAX_Q_LENGTH = 200
MAX_LIMIT = 100
DEFAULT_LIMIT = 50
# Queries shorter than this match names by prefix; trigrams need three characters.
MIN_FUZZY_CHARS = 3
# The name sort key is cut to this many characters so a cursor stays short and decodable.
NAME_KEY_CHARS = 128
MAX_CURSOR_CHARS = 1024
MEANING_PREVIEW_CHARS = 200
# A-Z, then "#" for every other first character.
MAX_LETTERS = 27
SIMILARITY_THRESHOLD = "0.4"
_TRGM_SETTING = "pg_trgm.word_similarity_threshold"
_TS_CONFIG = "english"
# A meaning match counts half as much as a key match of the same strength, and at most 0.5.
_MEANING_WEIGHT = 0.5
# The largest bucket a score can give (key 1.0 plus meaning 0.5, times 1000), with headroom.
MAX_RANK_BUCKET = 999_999
_NAME_PREFIX = "n:"
_RANK_PREFIX = "r:"
_UUID_CHARS = 36
_BUCKET = re.compile(r"^(0|[1-9][0-9]{0,5})$")

STATE_FILTERS = (*TERM_STATES, "any")
_KIND_ORDER = {"name": 0, "synonym": 1, "abbreviation": 2}


@dataclass(frozen=True)
class TermFilters:
    """The list filters; every one narrows the result (AND)."""

    q: str | None = None
    letter: str | None = None
    state: str = "approved"
    classification: str | None = None
    pii: bool | None = None
    folder_id: uuid.UUID | None = None
    owner_type: str | None = None
    owner_id: str | None = None
    limit: int = DEFAULT_LIMIT
    cursor: str | None = None

    @property
    def query(self) -> str:
        return (self.q or "").strip()

    @property
    def states(self) -> Collection[str]:
        return TERM_STATES if self.state == "any" else (self.state,)


@dataclass(frozen=True)
class TermHit:
    """One list row: the term, its head version's summary fields and the key that matched."""

    term: GlossaryTerm
    logical_type: str
    format: str | None
    classification: str
    pii: bool
    meaning_preview: str
    matched_kind: str | None
    matched_value: str | None


@dataclass(frozen=True)
class TermPage:
    items: list[TermHit]
    next_cursor: str | None
    letters: list[str]


# ---- cursors --------------------------------------------------------------------------------


def _invalid_cursor() -> Exception:
    return field_error("/query/cursor", "cursor is not valid")


def _b64(text: str) -> str:
    return base64.urlsafe_b64encode(text.encode()).decode("ascii").rstrip("=")


def _unb64(raw: str) -> str:
    if len(raw) > MAX_CURSOR_CHARS:
        raise ValueError("cursor too long")
    padded = raw + "=" * (-len(raw) % 4)
    return base64.b64decode(padded.encode("ascii"), altchars=b"-_", validate=True).decode(
        "utf-8", errors="strict"
    )


def _split_id_key(text: str) -> tuple[uuid.UUID, str]:
    """``<uuid>:<key>`` -> (id, key), with the key bounded and free of NUL."""
    if text[_UUID_CHARS : _UUID_CHARS + 1] != ":":
        raise ValueError("no id")
    term_id = uuid.UUID(text[:_UUID_CHARS])
    key = text[_UUID_CHARS + 1 :]
    if len(key) > NAME_KEY_CHARS or "\x00" in key:
        raise ValueError("key out of bounds")
    return term_id, key


def encode_name_cursor(key: str, term_id: uuid.UUID) -> str:
    """The name-order cursor: base64url (no padding) of ``n:<uuid>:<key>``."""
    return _b64(f"{_NAME_PREFIX}{term_id}:{key}")


def decode_name_cursor(raw: str) -> tuple[str, uuid.UUID]:
    """Inverse of :func:`encode_name_cursor`: ``(key, id)``. Anything else is a 422."""
    try:
        text = _unb64(raw)
        if not text.startswith(_NAME_PREFIX):
            raise ValueError("not a name cursor")
        term_id, key = _split_id_key(text[len(_NAME_PREFIX) :])
        if encode_name_cursor(key, term_id) != raw:
            raise ValueError("not the canonical cursor")
    except ValueError, binascii.Error, UnicodeError:
        raise _invalid_cursor() from None
    return key, term_id


def encode_rank_cursor(bucket: int, key: str, term_id: uuid.UUID) -> str:
    """The relevance-order cursor: base64url (no padding) of ``r:<bucket>:<uuid>:<key>``."""
    return _b64(f"{_RANK_PREFIX}{bucket}:{term_id}:{key}")


def decode_rank_cursor(raw: str) -> tuple[int, str, uuid.UUID]:
    """Inverse of :func:`encode_rank_cursor`: ``(bucket, key, id)``. Anything else is a 422."""
    try:
        text = _unb64(raw)
        if not text.startswith(_RANK_PREFIX):
            raise ValueError("not a rank cursor")
        bucket_text, sep, rest = text[len(_RANK_PREFIX) :].partition(":")
        if not sep or _BUCKET.fullmatch(bucket_text) is None:
            raise ValueError("bad bucket")
        bucket = int(bucket_text)
        term_id, key = _split_id_key(rest)
        if encode_rank_cursor(bucket, key, term_id) != raw:
            raise ValueError("not the canonical cursor")
    except ValueError, binascii.Error, UnicodeError:
        raise _invalid_cursor() from None
    return bucket, key, term_id


# ---- query ----------------------------------------------------------------------------------


def _head_version_id() -> ColumnElement[uuid.UUID]:
    return func.coalesce(GlossaryTerm.current_version_id, GlossaryTerm.latest_version_id)


def _sort_key() -> ColumnElement[str]:
    return func.left(GlossaryTerm.name_key, NAME_KEY_CHARS)


@dataclass(frozen=True)
class _Match:
    """The match part of a statement for a non-empty query."""

    where: ColumnElement[bool]
    bucket: ColumnElement[int]
    kind: ColumnElement[Any]
    display: ColumnElement[Any]
    key_hits: Any = None  # the outer-joined subquery of best key rows, or None


def _prefix_match(q: str) -> _Match:
    pattern = f"{like_escape(q)}%"
    return _Match(
        where=GlossaryTerm.name.ilike(pattern, escape="\\"),
        bucket=cast(literal(1000), Integer),
        kind=null(),
        display=null(),
    )


def _fuzzy_match(q: str) -> _Match:
    q_key = normalise_name(q)
    tsquery = func.websearch_to_tsquery(cast(literal(_TS_CONFIG), REGCONFIG), literal(q))
    meaning_hit = GlossaryTermVersion.meaning_tsv.op("@@", is_comparison=True)(tsquery)
    meaning_score = case(
        (
            meaning_hit,
            func.least(cast(func.ts_rank_cd(GlossaryTermVersion.meaning_tsv, tsquery), Float), 1.0),
        ),
        else_=0.0,
    )
    if not q_key:  # punctuation only: nothing to compare with the keys
        return _Match(
            where=meaning_hit,
            bucket=cast(func.round(meaning_score * _MEANING_WEIGHT * 1000), Integer),
            kind=null(),
            display=null(),
        )
    similarity = func.word_similarity(literal(q_key), GlossaryTermKey.key)
    kind_order = case(
        *((GlossaryTermKey.kind == kind, rank) for kind, rank in _KIND_ORDER.items()),
        else_=len(_KIND_ORDER),
    )
    # The best key row per term: highest similarity, then name before synonym before abbreviation.
    key_hits = (
        select(
            GlossaryTermKey.term_id.label("term_id"),
            GlossaryTermKey.kind.label("kind"),
            GlossaryTermKey.display.label("display"),
            cast(similarity, Float).label("similarity"),
        )
        .where(literal(q_key).op("<%", is_comparison=True)(GlossaryTermKey.key))
        .ext(distinct_on(GlossaryTermKey.term_id))
        .order_by(GlossaryTermKey.term_id, similarity.desc(), kind_order, GlossaryTermKey.key)
        .subquery("key_hits")
    )
    score = func.coalesce(key_hits.c.similarity, 0.0) + meaning_score * _MEANING_WEIGHT
    return _Match(
        where=or_(key_hits.c.term_id.is_not(None), meaning_hit),
        bucket=cast(func.round(score * 1000), Integer),
        kind=key_hits.c.kind,
        display=key_hits.c.display,
        key_hits=key_hits,
    )


def _filtered(
    stmt: Select[Any], filters: TermFilters, visible: ColumnElement[bool], match: _Match | None
) -> Select[Any]:
    """Join the head version (and the key hits), then apply visibility and every non-letter
    filter. The letter and the cursor are added by the caller."""
    stmt = stmt.select_from(GlossaryTerm).join(
        GlossaryTermVersion, GlossaryTermVersion.id == _head_version_id()
    )
    if match is not None and match.key_hits is not None:
        stmt = stmt.outerjoin(match.key_hits, match.key_hits.c.term_id == GlossaryTerm.id)
    stmt = stmt.where(visible)
    if match is not None:
        stmt = stmt.where(match.where)
    if filters.classification is not None:
        stmt = stmt.where(GlossaryTermVersion.classification == filters.classification)
    if filters.pii is not None:
        stmt = stmt.where(GlossaryTermVersion.pii.is_(filters.pii))
    if filters.folder_id is not None:
        stmt = stmt.where(GlossaryTerm.folder_id == filters.folder_id)
    if filters.owner_type is not None and filters.owner_id is not None:
        stmt = stmt.where(
            GlossaryTermVersion.owner_type == filters.owner_type,
            GlossaryTermVersion.owner_id == filters.owner_id,
        )
    return stmt


def _after_cursor(
    match: _Match | None, cursor: tuple[int | None, str, uuid.UUID]
) -> ColumnElement[bool]:
    """Rows strictly after the cursor's position in the statement's order."""
    bucket, key, term_id = cursor
    after_name = tuple_(_sort_key(), GlossaryTerm.id) > tuple_(literal(key), literal(term_id))
    if match is None or bucket is None:
        return after_name
    return or_(match.bucket < bucket, and_(match.bucket == bucket, after_name))


def _decode(filters: TermFilters) -> tuple[int | None, str, uuid.UUID] | None:
    if filters.cursor is None:
        return None
    if filters.query:
        return decode_rank_cursor(filters.cursor)
    key, term_id = decode_name_cursor(filters.cursor)
    return None, key, term_id


async def search_terms(session: AsyncSession, scopes: TermScopes, filters: TermFilters) -> TermPage:
    """One page of the terms the caller may see, with the letters of the whole filtered set."""
    cursor = _decode(filters)  # a bad cursor is a 422 before anything else
    visible = visible_terms_clause(scopes, filters.states)
    if visible is None:  # nothing visible: an empty page without a query
        return TermPage(items=[], next_cursor=None, letters=[])
    q = filters.query
    match: _Match | None = None
    if q:
        if len(q) < MIN_FUZZY_CHARS:
            match = _prefix_match(q)
        else:
            # Transaction-local (third argument true): it ends with this read.
            threshold = func.set_config(_TRGM_SETTING, SIMILARITY_THRESHOLD, True)
            await session.execute(select(threshold))
            match = _fuzzy_match(q)

    bucket = match.bucket if match is not None else cast(null(), Integer)
    stmt = _filtered(
        select(
            GlossaryTerm,
            GlossaryTermVersion.logical_type,
            GlossaryTermVersion.format,
            GlossaryTermVersion.classification,
            GlossaryTermVersion.pii,
            func.left(GlossaryTermVersion.meaning, MEANING_PREVIEW_CHARS).label("preview"),
            _sort_key().label("sort_key"),
            bucket.label("bucket"),
            (match.kind if match is not None else null()).label("matched_kind"),
            (match.display if match is not None else null()).label("matched_value"),
        ),
        filters,
        visible,
        match,
    )
    if filters.letter is not None:
        stmt = stmt.where(GlossaryTerm.initial == filters.letter)
    if cursor is not None:
        stmt = stmt.where(_after_cursor(match, cursor))
    if match is not None:
        stmt = stmt.order_by(match.bucket.desc(), _sort_key(), GlossaryTerm.id)
    else:
        stmt = stmt.order_by(_sort_key(), GlossaryTerm.id)
    # limit + 1: the extra row only says "there is a next page"; it is never returned.
    rows = (await session.execute(stmt.limit(filters.limit + 1))).all()
    page = rows[: filters.limit]

    letters_stmt = (
        _filtered(select(GlossaryTerm.initial).distinct(), filters, visible, match)
        .order_by(GlossaryTerm.initial)
        .limit(MAX_LETTERS)
    )
    letters = list((await session.execute(letters_stmt)).scalars().all())

    next_cursor = None
    if len(rows) > filters.limit:
        last = page[-1]
        next_cursor = (
            encode_rank_cursor(last.bucket, last.sort_key, last.GlossaryTerm.id)
            if match is not None
            else encode_name_cursor(last.sort_key, last.GlossaryTerm.id)
        )
    items = [
        TermHit(
            term=row.GlossaryTerm,
            logical_type=row.logical_type,
            format=row.format,
            classification=row.classification,
            pii=row.pii,
            meaning_preview=row.preview,
            matched_kind=row.matched_kind,
            matched_value=row.matched_value,
        )
        for row in page
    ]
    return TermPage(items=items, next_cursor=next_cursor, letters=letters)


def is_overdue(review_by: date | None, today: date) -> bool:
    """A term is overdue for review when its review date lies before today (UTC)."""
    return review_by is not None and review_by < today


__all__ = [
    "DEFAULT_LIMIT",
    "MAX_LETTERS",
    "MAX_LIMIT",
    "MAX_Q_LENGTH",
    "STATE_FILTERS",
    "TermFilters",
    "TermHit",
    "TermPage",
    "decode_name_cursor",
    "decode_rank_cursor",
    "encode_name_cursor",
    "encode_rank_cursor",
    "is_overdue",
    "search_terms",
]
