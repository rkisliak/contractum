"""glossary binding switch: the ``glossary_policy`` table (MAND-02, MAND-03)

One row per folder that set its mandatory-binding switch: the mode (``matching`` or ``every``),
the enforcement time of each level, the grace in days at the time of the write, a revision and the
audit columns. A folder with no row inherits from its ancestors; nothing exists before this
revision, so there is no data migration.

Revision ID: 0012_glossary_policy
Revises: 0011_seed_glossary_rule_set
Create Date: 2026-12-02
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from dc_core.migrations import audit_columns
from sqlalchemy.dialects import postgresql

revision: str = "0012_glossary_policy"
down_revision: str | None = "0011_seed_glossary_rule_set"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "glossary_policy",
        sa.Column("folder_id", postgresql.UUID(as_uuid=True), primary_key=True),
        sa.Column("mode", sa.Text, nullable=False),
        sa.Column("matching_enforce_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("every_enforce_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("grace_days", sa.Integer, nullable=False),
        sa.Column("revision", sa.Integer, nullable=False, server_default=sa.text("1")),
        *audit_columns(),
        sa.CheckConstraint("mode IN ('matching', 'every')", name="mode_known"),
        sa.CheckConstraint("grace_days >= 0", name="grace_days_not_negative"),
        sa.CheckConstraint(
            "(mode = 'every') = (every_enforce_at IS NOT NULL)", name="every_stamped"
        ),
    )


def downgrade() -> None:
    op.drop_table("glossary_policy")
