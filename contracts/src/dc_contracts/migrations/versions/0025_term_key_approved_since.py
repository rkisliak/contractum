"""term key approval date: ``glossary_term_key.approved_since`` (MAND-03)

The mandatory-binding switch gives a match created by a newly approved name or synonym its own
grace, so a key needs the time an approved version of its term first carried it. Name and synonym
keys of approved terms are backfilled with the migration time (their real approval time is not
recorded per key, and a later date only lengthens their grace); proposal heads and abbreviation
rows stay null.

Revision ID: 0025_term_key_approved_since
Revises: 0024_term_notice_type
Create Date: 2026-12-02
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0025_term_key_approved_since"
down_revision: str | None = "0024_term_notice_type"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column(
        "glossary_term_key", sa.Column("approved_since", sa.DateTime(timezone=True), nullable=True)
    )
    op.execute(
        "UPDATE glossary_term_key AS k SET approved_since = now() FROM glossary_term AS t"
        " WHERE t.id = k.term_id AND t.state = 'approved'"
        " AND t.current_version_id IS NOT NULL AND k.version_id = t.current_version_id"
        " AND k.kind IN ('name', 'synonym')"
    )


def downgrade() -> None:
    op.drop_column("glossary_term_key", "approved_since")
