"""glossary candidates: the tables of the candidate detector (DETC-01, DETC-04)

Columns that share a normalised name across published contracts of one Organization become
candidate terms. Six tables:

- ``glossary_candidate``: one candidate in a partition (the Organization folder, or the ROOT folder
  for contracts directly at ROOT), its state (open, dismissed, promoted, merged), the meaning a
  steward fixed and the decision columns.
- ``glossary_candidate_key``: which candidate owns a (partition, key, type family). Unique, so a
  later scan files new evidence under the candidate that already owns the key.
- ``glossary_candidate_evidence``: one observed column (a contract property or an uploaded
  column), with its folder and the folder's ancestors (GIN, for scope trimming). Contract and
  version ids carry no foreign key: the detector and the folder purge prune these derived rows.
- ``glossary_candidate_upload``: one uploaded candidate source (a column inventory file).
- ``glossary_detect_scan``: the detector's watermark, the Latest version scanned per contract.
- ``glossary_detect_partition``: which partitions need clustering again.

No data is backfilled: the detector fills the tables on its first passes. The downgrade drops all
six tables.

Revision ID: 0026_glossary_candidates
Revises: 0025_term_key_approved_since
Create Date: 2026-12-02
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from dc_core.migrations import audit_columns
from sqlalchemy.dialects import postgresql

revision: str = "0026_glossary_candidates"
down_revision: str | None = "0025_term_key_approved_since"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

_UUID = postgresql.UUID(as_uuid=True)


def _id() -> sa.Column[object]:
    return sa.Column("id", _UUID, primary_key=True, server_default=sa.text("uuidv7()"))


def upgrade() -> None:
    op.create_table(
        "glossary_candidate",
        _id(),
        sa.Column("partition_folder_id", _UUID, nullable=False),
        sa.Column("state", sa.Text, nullable=False, server_default=sa.text("'open'")),
        sa.Column("merged_into_id", _UUID, nullable=True),
        sa.Column("term_id", _UUID, nullable=True),
        sa.Column("meaning_name", sa.Text, nullable=True),
        sa.Column("meaning_definition", sa.Text, nullable=True),
        sa.Column("meaning_logical_type", sa.Text, nullable=True),
        sa.Column("dismiss_reason", sa.Text, nullable=True),
        sa.Column("decided_by", sa.Text, nullable=True),
        sa.Column("decided_at", sa.DateTime(timezone=True), nullable=True),
        *audit_columns(),
        sa.CheckConstraint(
            "state IN ('open', 'dismissed', 'promoted', 'merged')", name="state_known"
        ),
        sa.CheckConstraint(
            "meaning_name IS NULL OR length(meaning_name) BETWEEN 1 AND 200",
            name="meaning_name_length",
        ),
        sa.CheckConstraint(
            "meaning_definition IS NULL OR length(meaning_definition) BETWEEN 1 AND 2000",
            name="meaning_definition_length",
        ),
        sa.CheckConstraint(
            "dismiss_reason IS NULL OR length(dismiss_reason) <= 1000",
            name="dismiss_reason_length",
        ),
        sa.ForeignKeyConstraint(["merged_into_id"], ["glossary_candidate.id"]),
        sa.ForeignKeyConstraint(["term_id"], ["glossary_term.id"]),
    )
    op.create_index(
        "ix_glossary_candidate_partition",
        "glossary_candidate",
        ["partition_folder_id", "state", "id"],
    )
    op.create_table(
        "glossary_candidate_upload",
        _id(),
        sa.Column("folder_id", _UUID, nullable=False),
        sa.Column("partition_folder_id", _UUID, nullable=False),
        sa.Column("uploaded_by", sa.Text, nullable=False),
        sa.Column("content_sha256", sa.Text, nullable=False),
        sa.Column("rows", sa.Integer, nullable=False),
        sa.Column(
            "created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False
        ),
        sa.CheckConstraint("rows >= 0", name="rows_not_negative"),
    )
    op.create_index(
        "ix_glossary_candidate_upload_folder_id", "glossary_candidate_upload", ["folder_id"]
    )
    op.create_table(
        "glossary_candidate_key",
        _id(),
        sa.Column("partition_folder_id", _UUID, nullable=False),
        sa.Column("key", sa.Text, nullable=False),
        sa.Column("type_family", sa.Text, nullable=False),
        sa.Column("candidate_id", _UUID, nullable=False),
        sa.ForeignKeyConstraint(["candidate_id"], ["glossary_candidate.id"]),
        sa.UniqueConstraint(
            "partition_folder_id",
            "key",
            "type_family",
            name="uq_glossary_candidate_key_partition_folder_id_key_type_family",
        ),
    )
    op.create_index(
        "ix_glossary_candidate_key_candidate_id", "glossary_candidate_key", ["candidate_id"]
    )
    op.create_table(
        "glossary_candidate_evidence",
        _id(),
        sa.Column("partition_folder_id", _UUID, nullable=False),
        sa.Column("key", sa.Text, nullable=False),
        sa.Column("type_family", sa.Text, nullable=False),
        sa.Column("source", sa.Text, nullable=False),
        sa.Column("folder_id", _UUID, nullable=False),
        sa.Column("folder_ancestor_ids", postgresql.ARRAY(_UUID), nullable=False),
        sa.Column("contract_id", _UUID, nullable=True),
        sa.Column("version_id", _UUID, nullable=True),
        sa.Column("upload_id", _UUID, nullable=True),
        sa.Column("table_name", sa.Text, nullable=True),
        sa.Column("pointer", sa.Text, nullable=True),
        sa.Column("column_name", sa.Text, nullable=False),
        sa.Column("logical_type", sa.Text, nullable=True),
        sa.Column("physical_type", sa.Text, nullable=True),
        sa.Column("description", sa.Text, nullable=True),
        sa.CheckConstraint("source IN ('contract', 'upload')", name="source_known"),
        sa.CheckConstraint(
            "(source = 'contract') = (contract_id IS NOT NULL AND version_id IS NOT NULL)"
            " AND (source = 'upload') = (upload_id IS NOT NULL)",
            name="source_ids",
        ),
        sa.CheckConstraint(
            "description IS NULL OR length(description) <= 1000", name="description_length"
        ),
        sa.ForeignKeyConstraint(["upload_id"], ["glossary_candidate_upload.id"]),
    )
    op.create_index(
        "ix_glossary_candidate_evidence_key",
        "glossary_candidate_evidence",
        ["partition_folder_id", "key", "type_family"],
    )
    op.create_index(
        "ix_glossary_candidate_evidence_contract_id", "glossary_candidate_evidence", ["contract_id"]
    )
    op.create_index(
        "ix_glossary_candidate_evidence_upload_id", "glossary_candidate_evidence", ["upload_id"]
    )
    op.create_index(
        "ix_glossary_candidate_evidence_folder_ancestor_ids",
        "glossary_candidate_evidence",
        ["folder_ancestor_ids"],
        postgresql_using="gin",
    )
    op.create_table(
        "glossary_detect_scan",
        sa.Column("contract_id", _UUID, primary_key=True),
        sa.Column("version_id", _UUID, nullable=False),
        sa.Column(
            "scanned_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False
        ),
    )
    op.create_table(
        "glossary_detect_partition",
        sa.Column("partition_folder_id", _UUID, primary_key=True),
        sa.Column("dirty", sa.Boolean, nullable=False, server_default=sa.text("true")),
        sa.Column(
            "changed_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False
        ),
        sa.Column("clustered_at", sa.DateTime(timezone=True), nullable=True),
    )


def downgrade() -> None:
    op.drop_table("glossary_detect_partition")
    op.drop_table("glossary_detect_scan")
    op.drop_table("glossary_candidate_evidence")
    op.drop_table("glossary_candidate_key")
    op.drop_table("glossary_candidate_upload")
    op.drop_table("glossary_candidate")
