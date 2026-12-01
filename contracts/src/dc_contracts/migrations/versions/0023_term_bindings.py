"""contract_term_binding: the where-used index of glossary bindings, with a backfill

Every published contract version gets one row per column binding (BIND-05, IMPC-01), written in the
publish transaction from now on. The table carries the contract's folder, its ancestors (GIN, for
scope trimming) and its Organization, the bound term id and major, the version the binding resolved
to (null when it resolved to nothing), the pointers and the column name. Indexes:
``(term_id, term_major, contract_id, version_id)`` for Where used and ``(version_id)`` for a
version's own bindings.

The backfill indexes every non-draft version whose document mentions ``/api/v1/glossary/terms/``.
It parses the bindings with ``dc_odcs.extract_term_bindings`` and resolves them now, with the same
rule as ``dc_contracts.glossary.facts`` restated here (a migration never imports service code that
may change later): approved and current major, superseded older major, deprecated, otherwise no
version, all in the contract folder's chain. Backfilled rows have ``backfilled = true`` and the
system actor ``system:contracts-migration-0023``. The downgrade drops the table.

Revision ID: 0023_term_bindings
Revises: 0022_glossary_personal_indexes
Create Date: 2026-12-02
"""

import sys
import uuid
from collections.abc import Sequence
from typing import Any

import sqlalchemy as sa
from alembic import op
from dc_core.migrations import audit_columns
from dc_odcs import extract_term_bindings, string_at
from sqlalchemy.dialects import postgresql

revision: str = "0023_term_bindings"
down_revision: str | None = "0022_glossary_personal_indexes"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

ACTOR = "system:contracts-migration-0023"
_MAX_COLUMN_NAME_CHARS = 512

# The newest released (approved or superseded) minor of the bound major, for a term in the chain.
_RESOLVE = sa.text(
    """
    SELECT t.state AS term_state, cur.major AS current_major, rel.minor AS minor
    FROM glossary_term t
    LEFT JOIN glossary_term_version cur ON cur.id = t.current_version_id
    LEFT JOIN LATERAL (
        SELECT v.minor FROM glossary_term_version v
        WHERE v.term_id = t.id AND v.major = :major AND v.state IN ('approved', 'superseded')
        ORDER BY v.minor DESC LIMIT 1
    ) rel ON true
    WHERE t.id = :term_id AND t.folder_id = ANY(:chain)
    """
).bindparams(sa.bindparam("chain", type_=postgresql.ARRAY(postgresql.UUID(as_uuid=True))))


def _resolved_version(row: Any, major: int) -> str | None:
    if row is None or row.minor is None:
        return None
    if row.term_state == "deprecated":
        return f"{major}.{row.minor}"
    if row.term_state != "approved" or row.current_major is None or major > row.current_major:
        return None
    return f"{major}.{row.minor}"


def upgrade() -> None:
    op.create_table(
        "contract_term_binding",
        sa.Column(
            "id",
            postgresql.UUID(as_uuid=True),
            primary_key=True,
            server_default=sa.text("uuidv7()"),
        ),
        sa.Column("contract_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("version_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("folder_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("ancestor_ids", postgresql.ARRAY(postgresql.UUID(as_uuid=True)), nullable=False),
        sa.Column("organization_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("term_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("term_major", sa.Integer, nullable=False),
        sa.Column("resolved_version", sa.Text, nullable=True),
        sa.Column("pointer", sa.Text, nullable=False),
        sa.Column("property_pointer", sa.Text, nullable=False),
        sa.Column("column_name", sa.Text, nullable=True),
        sa.Column("backfilled", sa.Boolean, nullable=False, server_default=sa.text("false")),
        *audit_columns(),
        sa.ForeignKeyConstraint(["contract_id"], ["contract.id"]),
        sa.ForeignKeyConstraint(["version_id"], ["contract_version.id"]),
        sa.CheckConstraint("term_major >= 1", name="term_major_positive"),
    )
    op.create_index(
        "ix_contract_term_binding_term",
        "contract_term_binding",
        ["term_id", "term_major", "contract_id", "version_id"],
    )
    op.create_index("ix_contract_term_binding_version_id", "contract_term_binding", ["version_id"])
    op.create_index(
        "ix_contract_term_binding_ancestor_ids",
        "contract_term_binding",
        ["ancestor_ids"],
        postgresql_using="gin",
    )
    _backfill(op.get_bind())


def _backfill(conn: sa.Connection) -> None:
    versions = conn.execute(
        sa.text(
            """
            SELECT v.id AS version_id, v.document, c.id AS contract_id, c.folder_id,
                   c.ancestor_ids, c.organization_id
            FROM contract_version v JOIN contract c ON c.id = v.contract_id
            WHERE v.state <> 'draft'
              AND v.document::text LIKE '%/api/v1/glossary/terms/%'
            ORDER BY v.id
            """
        )
    ).all()
    table = sa.table(
        "contract_term_binding",
        *(
            sa.column(name)
            for name in (
                "contract_id",
                "version_id",
                "folder_id",
                "ancestor_ids",
                "organization_id",
                "term_id",
                "term_major",
                "resolved_version",
                "pointer",
                "property_pointer",
                "column_name",
                "backfilled",
                "created_by",
                "updated_by",
            )
        ),
    )
    for version in versions:
        # A version published before the binding cap existed is indexed completely.
        bindings = extract_term_bindings(version.document, max_bindings=sys.maxsize)
        if not bindings:
            continue
        chain = list(version.ancestor_ids)
        if version.folder_id not in chain:
            chain.append(version.folder_id)
        resolved: dict[tuple[str, int], str | None] = {}
        rows = []
        for binding in bindings:
            key = (binding.term_id, binding.major)
            if key not in resolved:
                row = conn.execute(
                    _RESOLVE,
                    {"term_id": uuid.UUID(binding.term_id), "major": binding.major, "chain": chain},
                ).first()
                resolved[key] = _resolved_version(row, binding.major)
            name = string_at(version.document, f"{binding.property_pointer}/name")
            rows.append(
                {
                    "contract_id": version.contract_id,
                    "version_id": version.version_id,
                    "folder_id": version.folder_id,
                    "ancestor_ids": list(version.ancestor_ids),
                    "organization_id": version.organization_id,
                    "term_id": uuid.UUID(binding.term_id),
                    "term_major": binding.major,
                    "resolved_version": resolved[key],
                    "pointer": binding.pointer,
                    "property_pointer": binding.property_pointer,
                    "column_name": None if name is None else name[:_MAX_COLUMN_NAME_CHARS],
                    "backfilled": True,
                    "created_by": ACTOR,
                    "updated_by": ACTOR,
                }
            )
        conn.execute(sa.insert(table), rows)


def downgrade() -> None:
    op.drop_index("ix_contract_term_binding_ancestor_ids", table_name="contract_term_binding")
    op.drop_index("ix_contract_term_binding_version_id", table_name="contract_term_binding")
    op.drop_index("ix_contract_term_binding_term", table_name="contract_term_binding")
    op.drop_table("contract_term_binding")
