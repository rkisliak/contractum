"""mail_step_up: hashed nonces and grants for the Microsoft re-authentication

Phase 17 (admin-managed outgoing mail). An Entra admin has no password here, so a mail change that
needs confirmation is confirmed by a fresh Microsoft sign-in: identity hands out a single-use nonce
(``kind = 'nonce'``), checks the ID token that carries it and then hands out a single-use grant
(``kind = 'grant'``) that the save consumes. Both are stored only as a SHA-256 of the token, bound
to one principal and one purpose, and expire by themselves.

Revision ID: 0016_mail_step_up
Revises: 0015_mail_secrets
Create Date: 2026-11-28
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from dc_core.migrations import audit_columns
from sqlalchemy.dialects import postgresql

revision: str = "0016_mail_step_up"
down_revision: str | None = "0015_mail_secrets"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "mail_step_up",
        sa.Column(
            "id",
            postgresql.UUID(as_uuid=True),
            primary_key=True,
            server_default=sa.text("uuidv7()"),
        ),
        sa.Column("kind", sa.Text, nullable=False),
        sa.Column("token_sha256", postgresql.BYTEA, nullable=False),
        sa.Column("principal_id", sa.Text, nullable=False),
        sa.Column("purpose", sa.Text, nullable=False),
        sa.Column("expires_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("used_at", sa.DateTime(timezone=True), nullable=True),
        *audit_columns(),
        sa.CheckConstraint("kind IN ('nonce', 'grant')", name="kind_values"),
        sa.CheckConstraint("purpose = 'mail-settings'", name="purpose_values"),
        sa.CheckConstraint("octet_length(token_sha256) = 32", name="digest_length"),
        sa.UniqueConstraint("token_sha256", name="token_sha256_key"),
    )
    op.create_index("ix_mail_step_up_principal", "mail_step_up", ["principal_id", "kind"])
    op.create_index("ix_mail_step_up_expires_at", "mail_step_up", ["expires_at"])


def downgrade() -> None:
    op.drop_table("mail_step_up")
