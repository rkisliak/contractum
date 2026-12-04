"""breaking term notice type: ``glossary.term.breaking_approved`` is a known event (IMPC-03)

The notice kinds are a CHECK constraint (``ck_card_notice_event_type_known``), so a new kind needs a
new revision (pattern of 0016). A breaking glossary term approval records one notice of this kind
per subscriber card pinned to a published version bound to the term's previous major. The
downgrade deletes the notices of the new kind (and their deliveries) before it restores the
previous constraint, because a row of the new kind would violate it.

Revision ID: 0024_term_notice_type
Revises: 0023_term_bindings
Create Date: 2026-12-02
"""

from collections.abc import Sequence

from alembic import op

revision: str = "0024_term_notice_type"
down_revision: str | None = "0023_term_bindings"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

_PREVIOUS_CHECK = (
    "ALTER TABLE card_notice ADD CONSTRAINT ck_card_notice_event_type_known CHECK ("
    "event_type IN ('contract.version.published', 'contract.version.breaking_published', "
    "'contract.latest.changed', 'contract.version.deprecated', "
    "'contract.version.sunset_approaching', 'contract.version.unpublish_blocked', "
    "'card.subscription.removed'))"
)
_NEW_CHECK = (
    "ALTER TABLE card_notice ADD CONSTRAINT ck_card_notice_event_type_known CHECK ("
    "event_type IN ('contract.version.published', 'contract.version.breaking_published', "
    "'contract.latest.changed', 'contract.version.deprecated', "
    "'contract.version.sunset_approaching', 'contract.version.unpublish_blocked', "
    "'card.subscription.removed', 'glossary.term.breaking_approved'))"
)
_DROP_CHECK = "ALTER TABLE card_notice DROP CONSTRAINT ck_card_notice_event_type_known"


def upgrade() -> None:
    op.execute(_DROP_CHECK)
    op.execute(_NEW_CHECK)


def downgrade() -> None:
    op.execute(
        "DELETE FROM card_notice_delivery WHERE notice_id IN "
        "(SELECT id FROM card_notice WHERE event_type = 'glossary.term.breaking_approved')"
    )
    op.execute("DELETE FROM card_notice WHERE event_type = 'glossary.term.breaking_approved'")
    op.execute(_DROP_CHECK)
    op.execute(_PREVIOUS_CHECK)
