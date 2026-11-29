"""platform_secret and mail_status: sealed mail secrets and the last mail results

Phase 17 (admin-managed outgoing mail). ``platform_secret`` holds one sealed envelope per secret
(``{v, kid, ct}``: RSA-OAEP ciphertext made with the mail service's public key, so identity can
never open it); only its generation may reach an audit event. ``mail_status`` is a single row with
the outcome codes and times of the last test email and the last send, never a message or a server
reply.

Revision ID: 0015_mail_secrets
Revises: 0014_settings_seed
Create Date: 2026-11-28
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from dc_core.migrations import audit_columns
from sqlalchemy.dialects.postgresql import JSONB

revision: str = "0015_mail_secrets"
down_revision: str | None = "0014_settings_seed"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

_OUTCOME = "'^[a-z][a-z-]{0,39}$'"


def upgrade() -> None:
    op.create_table(
        "platform_secret",
        sa.Column("section", sa.Text, nullable=False),
        sa.Column("name", sa.Text, nullable=False),
        sa.Column("envelope", JSONB, nullable=False),
        sa.Column("generation", sa.Integer, nullable=False),
        *audit_columns(),
        sa.PrimaryKeyConstraint("section", "name"),
        sa.CheckConstraint("name IN ('smtp_password', 'graph_client_secret')", name="name_values"),
        sa.CheckConstraint("generation >= 1", name="generation_positive"),
    )
    op.create_table(
        "mail_status",
        sa.Column("id", sa.SmallInteger, nullable=False),
        sa.Column("last_test_outcome", sa.Text, nullable=True),
        sa.Column("last_test_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("last_test_by", sa.Text, nullable=True),
        sa.Column("last_send_outcome", sa.Text, nullable=True),
        sa.Column("last_send_at", sa.DateTime(timezone=True), nullable=True),
        *audit_columns(),
        sa.PrimaryKeyConstraint("id"),
        sa.CheckConstraint("id = 1", name="single_row"),
        sa.CheckConstraint(
            f"last_test_outcome IS NULL OR last_test_outcome ~ {_OUTCOME}",
            name="test_outcome_shape",
        ),
        sa.CheckConstraint(
            f"last_send_outcome IS NULL OR last_send_outcome ~ {_OUTCOME}",
            name="send_outcome_shape",
        ),
    )


def downgrade() -> None:
    op.drop_table("mail_status")
    op.drop_table("platform_secret")
