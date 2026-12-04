"""outbox indexes for the glossary term history

A term page's History tab reads contracts' own outbox rows of one term (the outbox keeps every
row after the relay publishes it, and Data Stewards hold no audit query permission). Without an
index that read scans the whole outbox, which only grows. This adds two partial indexes:
``ix_outbox_glossary_term_history (aggregate_id, id)`` for the term's own events and a GIN index
on ``after -> 'term_ids'`` for the glossary import events that list the term. Additive only: the
downgrade drops both indexes and changes no data.

Revision ID: 0021_glossary_history_index
Revises: 0020_glossary
Create Date: 2026-12-01
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0021_glossary_history_index"
down_revision: str | None = "0020_glossary"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_index(
        "ix_outbox_glossary_term_history",
        "outbox",
        ["aggregate_id", "id"],
        postgresql_where=sa.text("aggregate_type = 'glossary_term'"),
    )
    op.create_index(
        "ix_outbox_glossary_import_term_ids",
        "outbox",
        [sa.text("(after -> 'term_ids')")],
        postgresql_using="gin",
        postgresql_where=sa.text("aggregate_type = 'glossary_import'"),
    )


def downgrade() -> None:
    op.drop_index("ix_outbox_glossary_import_term_ids", table_name="outbox")
    op.drop_index("ix_outbox_glossary_term_history", table_name="outbox")
