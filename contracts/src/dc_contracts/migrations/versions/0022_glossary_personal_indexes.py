"""indexes for the personal glossary lists

The overdue list reads approved terms by review date, and a proposer's own proposals and decision
notices read versions by proposer. Without indexes both scan their whole table on every request
(the Home page asks for the notices on each visit). This adds the partial index
``ix_glossary_term_overdue (review_by, id) WHERE state = 'approved'`` and
``ix_glossary_term_version_proposed_by (proposed_by, id)``. Additive only: the downgrade drops
both indexes and changes no data.

Revision ID: 0022_glossary_personal_indexes
Revises: 0021_glossary_history_index
Create Date: 2026-12-01
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0022_glossary_personal_indexes"
down_revision: str | None = "0021_glossary_history_index"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_index(
        "ix_glossary_term_overdue",
        "glossary_term",
        ["review_by", "id"],
        postgresql_where=sa.text("state = 'approved'"),
    )
    op.create_index(
        "ix_glossary_term_version_proposed_by",
        "glossary_term_version",
        ["proposed_by", "id"],
    )


def downgrade() -> None:
    op.drop_index("ix_glossary_term_version_proposed_by", table_name="glossary_term_version")
    op.drop_index("ix_glossary_term_overdue", table_name="glossary_term")
