"""The search keys of a glossary term: its name, its synonyms and their abbreviation spellings.

Search compares the caller's query with these rows (``glossary_term_key``, a trigram index), so
"cust id" finds "Customer ID" without any lookup at query time. Each key is
``dc_odcs.terms.normalise_name`` of a name or synonym; the abbreviation rows are
``abbreviation_variants`` of those keys over the built-in list merged with the term's own
Organization list (D-19), so one Organization's list never reaches another Organization's terms.

The rows describe the term's head version (the approved one, else the newest proposal) and are
rebuilt inside the write that changes the head: ``propose_term`` for a new term and
``approve_proposal`` for every approval. They need no audit event of their own.
"""

from __future__ import annotations

import uuid
from collections.abc import Mapping

from dc_odcs.terms import BUILTIN_ABBREVIATIONS, abbreviation_variants, normalise_name
from sqlalchemy import delete, select
from sqlalchemy.ext.asyncio import AsyncSession

from dc_contracts.glossary.models import GlossaryTerm, GlossaryTermKey, GlossaryTermVersion

# A key is cut to this many characters. NFKC can expand one character of a name to 18, and the
# btree index on the key refuses an entry above about 2700 bytes; 256 characters (at most 1024
# bytes) keep every insert valid and still hold any real name.
MAX_KEY_CHARS = 256


def term_key(text: str) -> str:
    """The key of one name or synonym: ``normalise_name`` cut to :data:`MAX_KEY_CHARS`."""
    return normalise_name(text)[:MAX_KEY_CHARS].rstrip()


def build_term_keys(
    version: GlossaryTermVersion,
    organization_abbreviations: Mapping[str, str],
    *,
    organization_id: uuid.UUID | None,
) -> list[GlossaryTermKey]:
    """The key rows of one version: name, each synonym, then their abbreviation variants.

    ``organization_abbreviations`` (short form to word, already normalised) override the built-in
    entries with the same short form. A key that an earlier row already holds is not repeated,
    so a synonym equal to the name, or a variant equal to a synonym, keeps the earlier kind.
    """
    abbreviations = {**BUILTIN_ABBREVIATIONS, **organization_abbreviations}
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
    base_keys = [(kind, term_key(text), text) for kind, text in sources]
    for kind, key, display in base_keys:
        add(kind, key, display)
    for _, key, _ in base_keys:
        if not key:
            continue
        for variant in sorted(abbreviation_variants(key, abbreviations)):
            cut = variant[:MAX_KEY_CHARS].rstrip()
            add("abbreviation", cut, cut)
    return rows


async def rebuild_term_keys(
    session: AsyncSession,
    term: GlossaryTerm,
    organization_abbreviations: Mapping[str, str] | None = None,
) -> list[GlossaryTermKey]:
    """Replace the term's key rows with those of its head version, in the caller's transaction."""
    head_id = term.current_version_id or term.latest_version_id
    await session.execute(delete(GlossaryTermKey).where(GlossaryTermKey.term_id == term.id))
    if head_id is None:
        return []
    version = (
        await session.execute(select(GlossaryTermVersion).where(GlossaryTermVersion.id == head_id))
    ).scalar_one()
    rows = build_term_keys(
        version, organization_abbreviations or {}, organization_id=term.organization_id
    )
    session.add_all(rows)
    await session.flush()
    return rows
