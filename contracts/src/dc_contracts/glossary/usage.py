"""The where-used index of glossary bindings (BIND-05, IMPC-01, D-R4).

``index_term_bindings`` writes one ``contract_term_binding`` row per binding of the version being
published, inside the publish transaction (step (g5) of ``versions.publish_draft``), with the
version each binding resolved to under the publish lock (``glossary.facts.recheck_term_facts``
ran just before). The rows are derived from the audited publish and never change afterwards.
"""

from __future__ import annotations

from typing import Any

from dc_odcs import string_at, term_fact_key
from sqlalchemy import insert
from sqlalchemy.ext.asyncio import AsyncSession

from dc_contracts.glossary.facts import TermFacts
from dc_contracts.models import Contract, ContractTermBinding, ContractVersion

# The longest column name copied into the index; a longer one is cut (display only).
MAX_COLUMN_NAME_CHARS = 512


def binding_rows(
    contract: Contract,
    version: ContractVersion,
    document: Any,
    facts: TermFacts,
    *,
    actor: str,
    backfilled: bool = False,
) -> list[dict[str, Any]]:
    """The index rows for ``facts.bindings`` (pure; the migration backfill uses it too)."""
    rows: list[dict[str, Any]] = []
    for binding in facts.bindings:
        fact = facts.facts.get(term_fact_key(binding.term_id, binding.major), {})
        version_text = fact.get("version")
        name = string_at(document, f"{binding.property_pointer}/name")
        rows.append(
            {
                "contract_id": contract.id,
                "version_id": version.id,
                "folder_id": contract.folder_id,
                "ancestor_ids": list(contract.ancestor_ids),
                "organization_id": contract.organization_id,
                "term_id": binding.term_id,
                "term_major": binding.major,
                "resolved_version": version_text if isinstance(version_text, str) else None,
                "pointer": binding.pointer,
                "property_pointer": binding.property_pointer,
                "column_name": None if name is None else name[:MAX_COLUMN_NAME_CHARS],
                "backfilled": backfilled,
                "created_by": actor,
                "updated_by": actor,
            }
        )
    return rows


async def index_term_bindings(
    session: AsyncSession,
    contract: Contract,
    version: ContractVersion,
    facts: TermFacts,
    *,
    actor: str,
) -> None:
    """Record one row per binding of ``version`` (one batched insert; nothing for no bindings)."""
    rows = binding_rows(contract, version, version.document, facts, actor=actor)
    if rows:
        await session.execute(insert(ContractTermBinding), rows)


__all__ = ["MAX_COLUMN_NAME_CHARS", "binding_rows", "index_term_bindings"]
