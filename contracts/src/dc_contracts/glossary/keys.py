"""The search keys of a glossary term: its name, its synonyms and their abbreviation spellings.

Search compares the caller's query with these rows (``glossary_term_key``, a trigram index), so
"cust id" finds "Customer ID" without any lookup at query time. Each key is
``dc_odcs.terms.normalise_name`` of a name or synonym; the abbreviation rows are
``abbreviation_variants`` of those keys over the built-in list merged with the term's own
Organization list (D-19), so one Organization's list never reaches another Organization's terms.

The rows describe the term's head version (the approved one, else the newest proposal) and are
rebuilt inside the write that changes the head: ``propose_term`` for a new term and
``approve_proposal`` for every approval. A change to an Organization's list rebuilds the
abbreviation rows of that Organization's terms in the same transaction
(``rebuild_organization_keys``), so a new short form finds the terms at once. The rows need no
audit event of their own.
"""

from __future__ import annotations

import uuid
from collections.abc import Iterable, Mapping
from datetime import datetime

from dc_odcs.terms import (
    BUILTIN_ABBREVIATIONS,
    MAX_MATCH_KEY_CHARS,
    abbreviation_variants,
    normalise_name,
)
from sqlalchemy import ColumnElement, delete, func, select
from sqlalchemy.ext.asyncio import AsyncSession

from dc_contracts.glossary.models import GlossaryTerm, GlossaryTermKey, GlossaryTermVersion

# A key is cut to this many characters. NFKC can expand one character of a name to 18, and the
# btree index on the key refuses an entry above about 2700 bytes; 256 characters (at most 1024
# bytes) keep every insert valid and still hold any real name. The column keys of the mandatory
# switch (``dc_odcs.column_match_keys``) are cut the same way, so both sides compare equal.
MAX_KEY_CHARS = MAX_MATCH_KEY_CHARS
# The kinds that come from the version itself, and the kind derived from them.
BASE_KINDS = ("name", "synonym")
ABBREVIATION_KIND = "abbreviation"


def term_key(text: str) -> str:
    """The key of one name or synonym: ``normalise_name`` cut to :data:`MAX_KEY_CHARS`."""
    return normalise_name(text)[:MAX_KEY_CHARS].rstrip()


def merged_abbreviations(organization_abbreviations: Mapping[str, str]) -> dict[str, str]:
    """The built-in list merged with an Organization list (short form to word, both normalised).

    Organization entries win over a built-in entry with the same short form (the add route
    refuses one, so this only matters for rows written before that rule).
    """
    return {**BUILTIN_ABBREVIATIONS, **organization_abbreviations}


def abbreviation_keys(base_keys: Iterable[str], abbreviations: Mapping[str, str]) -> list[str]:
    """The abbreviation keys of a term: every variant of its name and synonym keys, once each.

    ``base_keys`` are the term's name and synonym keys; a variant equal to one of them, or to an
    earlier variant, is left out, so a key keeps the first kind that produced it.
    """
    bases = [key for key in base_keys if key]
    seen = set(bases)
    keys: list[str] = []
    for key in bases:
        for variant in sorted(abbreviation_variants(key, abbreviations)):
            cut = variant[:MAX_KEY_CHARS].rstrip()
            if cut and cut not in seen:
                seen.add(cut)
                keys.append(cut)
    return keys


def build_term_keys(
    version: GlossaryTermVersion,
    organization_abbreviations: Mapping[str, str],
    *,
    organization_id: uuid.UUID | None,
) -> list[GlossaryTermKey]:
    """The key rows of one version: name, each synonym, then their abbreviation variants.

    ``organization_abbreviations`` is the term's own Organization list (short form to word,
    already normalised; empty at ROOT), merged with the built-in list by
    :func:`merged_abbreviations`. A key that an earlier row already holds is not repeated, so a
    synonym equal to the name, or a variant equal to a synonym, keeps the earlier kind.
    """
    rows: list[GlossaryTermKey] = []
    seen: set[str] = set()

    def add(kind: str, key: str, display: str) -> None:
        if key and key not in seen:
            seen.add(key)
            rows.append(
                GlossaryTermKey(
                    term_id=version.term_id,
                    version_id=version.id,
                    organization_id=organization_id,
                    kind=kind,
                    key=key,
                    display=display,
                )
            )

    sources = [("name", version.name), *(("synonym", s) for s in version.synonyms)]
    for kind, text in sources:
        add(kind, term_key(text), text)
    abbreviations = merged_abbreviations(organization_abbreviations)
    for key in abbreviation_keys([row.key for row in rows], abbreviations):
        add("abbreviation", key, key)
    return rows


async def rebuild_term_keys(
    session: AsyncSession,
    term: GlossaryTerm,
    organization_abbreviations: Mapping[str, str],
) -> list[GlossaryTermKey]:
    """Replace the term's key rows with those of its head version, in the caller's transaction.

    ``organization_abbreviations`` is the list of the term's own Organization
    (``abbreviations.organization_abbreviations``), read under the term's lock or the
    Organization list's shared lock, so a concurrent list change cannot be missed.

    ``approved_since`` (MAND-03): while the head is an approved version, a name or synonym key
    keeps the date an earlier approved version already gave it and a new key gets the
    transaction's ``now()``; while the head is a proposal, and on abbreviation rows, it is null.
    """
    head_id = term.current_version_id or term.latest_version_id
    previous: dict[str, datetime] = {}
    if term.current_version_id is not None:
        previous = {
            row.key: row.approved_since
            for row in (
                await session.execute(
                    select(GlossaryTermKey.key, GlossaryTermKey.approved_since).where(
                        GlossaryTermKey.term_id == term.id,
                        GlossaryTermKey.kind.in_(BASE_KINDS),
                        GlossaryTermKey.approved_since.is_not(None),
                    )
                )
            ).all()
        }
    await session.execute(delete(GlossaryTermKey).where(GlossaryTermKey.term_id == term.id))
    if head_id is None:
        return []
    version = (
        await session.execute(select(GlossaryTermVersion).where(GlossaryTermVersion.id == head_id))
    ).scalar_one()
    rows = build_term_keys(
        version, organization_abbreviations, organization_id=term.organization_id
    )
    if term.current_version_id is not None:
        now = (await session.execute(select(func.now()))).scalar_one()
        for row in rows:
            if row.kind in BASE_KINDS:
                row.approved_since = previous.get(row.key, now)
    session.add_all(rows)
    await session.flush()
    return rows


def organization_terms(organization_id: uuid.UUID) -> ColumnElement[bool]:
    """``glossary_term`` rows of one Organization.

    The containment test on ``ancestor_ids`` uses its GIN index; the equality on
    ``organization_id`` keeps the meaning exact.
    """
    return GlossaryTerm.ancestor_ids.contains([organization_id]) & (
        GlossaryTerm.organization_id == organization_id
    )


async def rebuild_organization_keys(
    session: AsyncSession,
    organization_id: uuid.UUID,
    organization_abbreviations: Mapping[str, str],
) -> int:
    """Rewrite the abbreviation rows of every term of one Organization, set-based.

    One read of the Organization's name and synonym keys, one delete of its abbreviation rows and
    one batched insert of the new ones; name and synonym rows stay as they are, and no other
    Organization's row is touched. The caller holds the Organization list's lock and the terms'
    share locks (``abbreviations.lock_organization_list``). Returns the number of rows written.
    """
    terms = select(GlossaryTerm.id).where(organization_terms(organization_id))
    base_rows = (
        await session.execute(
            select(GlossaryTermKey.term_id, GlossaryTermKey.version_id, GlossaryTermKey.key)
            .where(
                GlossaryTermKey.term_id.in_(terms),
                GlossaryTermKey.kind.in_(BASE_KINDS),
            )
            .order_by(GlossaryTermKey.term_id, GlossaryTermKey.id)
        )
    ).all()
    await session.execute(
        delete(GlossaryTermKey).where(
            GlossaryTermKey.term_id.in_(terms), GlossaryTermKey.kind == ABBREVIATION_KIND
        )
    )
    by_term: dict[uuid.UUID, tuple[uuid.UUID, list[str]]] = {}
    for row in base_rows:
        by_term.setdefault(row.term_id, (row.version_id, []))[1].append(row.key)
    abbreviations = merged_abbreviations(organization_abbreviations)
    rows = [
        GlossaryTermKey(
            term_id=term_id,
            version_id=version_id,
            organization_id=organization_id,
            kind=ABBREVIATION_KIND,
            key=key,
            display=key,
        )
        for term_id, (version_id, keys) in by_term.items()
        for key in abbreviation_keys(keys, abbreviations)
    ]
    session.add_all(rows)
    await session.flush()
    return len(rows)
