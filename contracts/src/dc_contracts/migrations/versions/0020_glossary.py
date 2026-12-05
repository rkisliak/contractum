"""glossary: terms, immutable term versions, search keys, abbreviations and notice dismissals

The business glossary lives in the contracts database:

* ``glossary_term`` is the mutable head of a term: its folder scope, its state and pointers to the
  current approved version and to the newest version (so a never-approved term still shows its
  proposal).
* ``glossary_term_version`` holds one immutable version: the content columns never change after
  insert, in any state. Only the decision columns (state, final number, change type, decider,
  reason and the two flags) move. One approved-or-superseded row per (term, major, minor) and one
  pending proposal per term are partial unique indexes. ``meaning_tsv`` is a generated column.
* ``glossary_term_key`` holds the normalised name, synonym and abbreviation keys that search,
  uniqueness checks and matches read, with a trigram index (``pg_trgm``).
* ``glossary_abbreviation`` is the per-Organization abbreviation list.
* ``glossary_notice_dismissal`` remembers which decision notice a user dismissed.

``pg_trgm`` is a trusted extension, so the database owner creates it here without a superuser;
the bundled init scripts also create it. An approved term or version is never deleted. A version
or a term row can only be deleted when the transaction set ``dc.folder_purge`` to ``on``
(``set_config(..., true)`` is transaction-local) and the term has no approved or superseded
version: only never-approved terms are purgeable leftovers of a folder delete. The downgrade
drops everything except the extension, which other objects may use.

Revision ID: 0020_glossary
Revises: 0019_contract_folder_id_index
Create Date: 2026-12-01
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from dc_core.migrations import audit_columns
from sqlalchemy.dialects import postgresql

_TERM_ID = "glossary_term.id"
_TERM_VERSION_ID = "glossary_term_version.id"

revision: str = "0020_glossary"
down_revision: str | None = "0019_contract_folder_id_index"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

_UUID = postgresql.UUID(as_uuid=True)

# Every column a version is proposed with. A BEFORE UPDATE OF trigger refuses any of them in the
# SET list, whatever the state.
_CONTENT_COLUMNS = (
    "term_id, name, meaning, logical_type, format, unit, classification, pii, owner_type, "
    "owner_id, synonyms, examples, allowed_values, related_term_ids, base_version_id, "
    "content_sha256, computed_change, reason_codes, proposed_by, proposed_at, import_id"
)

_VERSION_REJECT_CHANGE = """
CREATE FUNCTION glossary_term_version_reject_change() RETURNS trigger
LANGUAGE plpgsql AS $$
BEGIN
    RAISE EXCEPTION 'glossary term version content is immutable'
        USING ERRCODE = 'raise_exception';
END;
$$
"""

_VERSION_REJECT_DELETE = """
CREATE FUNCTION glossary_term_version_reject_delete() RETURNS trigger
LANGUAGE plpgsql AS $$
BEGIN
    IF current_setting('dc.folder_purge', true) = 'on'
       AND OLD.state NOT IN ('approved', 'superseded')
       AND NOT EXISTS (
           SELECT 1 FROM glossary_term_version v
           WHERE v.term_id = OLD.term_id AND v.state IN ('approved', 'superseded')
       )
    THEN
        RETURN OLD;
    END IF;
    RAISE EXCEPTION 'glossary term versions cannot be deleted'
        USING ERRCODE = 'raise_exception';
END;
$$
"""

_TERM_REJECT_DELETE = """
CREATE FUNCTION glossary_term_reject_delete() RETURNS trigger
LANGUAGE plpgsql AS $$
BEGIN
    IF current_setting('dc.folder_purge', true) = 'on'
       AND OLD.state NOT IN ('approved', 'deprecated')
       AND NOT EXISTS (
           SELECT 1 FROM glossary_term_version v
           WHERE v.term_id = OLD.id AND v.state IN ('approved', 'superseded')
       )
    THEN
        RETURN OLD;
    END IF;
    RAISE EXCEPTION 'glossary terms cannot be deleted'
        USING ERRCODE = 'raise_exception';
END;
$$
"""


def _uuid_pk() -> sa.Column[object]:
    return sa.Column("id", _UUID, primary_key=True, server_default=sa.text("uuidv7()"))


def _text_array(name: str) -> sa.Column[object]:
    return sa.Column(
        name, postgresql.ARRAY(sa.Text), nullable=False, server_default=sa.text("'{}'::text[]")
    )


def upgrade() -> None:
    op.execute("CREATE EXTENSION IF NOT EXISTS pg_trgm")

    op.create_table(
        "glossary_term",
        _uuid_pk(),
        sa.Column("folder_id", _UUID, nullable=False),
        sa.Column("ancestor_ids", postgresql.ARRAY(_UUID), nullable=False),
        sa.Column("organization_id", _UUID, nullable=True),
        sa.Column("state", sa.Text, nullable=False),
        sa.Column("current_version_id", _UUID, nullable=True),
        sa.Column("latest_version_id", _UUID, nullable=True),
        sa.Column("name", sa.Text, nullable=False),
        sa.Column("name_key", sa.Text, nullable=False),
        sa.Column("initial", sa.CHAR(1), nullable=False),
        sa.Column("review_by", sa.Date, nullable=True),
        sa.Column("last_confirmed_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("last_confirmed_by", sa.Text, nullable=True),
        sa.Column("deprecated_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("deprecated_by", sa.Text, nullable=True),
        sa.Column("replaced_by_term_id", _UUID, nullable=True),
        *audit_columns(),
        sa.ForeignKeyConstraint(["replaced_by_term_id"], [_TERM_ID]),
        sa.CheckConstraint(
            "state IN ('proposed', 'approved', 'deprecated', 'rejected', 'withdrawn')",
            name="state_known",
        ),
        sa.CheckConstraint("length(name) BETWEEN 1 AND 200", name="name_length"),
        sa.CheckConstraint("initial ~ '^[A-Z#]$'", name="initial_known"),
    )
    op.create_index(
        "ix_glossary_term_ancestor_ids", "glossary_term", ["ancestor_ids"], postgresql_using="gin"
    )
    op.create_index("ix_glossary_term_folder_id", "glossary_term", ["folder_id", "id"])
    op.create_index("ix_glossary_term_name_key", "glossary_term", ["name_key", "id"])

    op.create_table(
        "glossary_term_version",
        _uuid_pk(),
        sa.Column("term_id", _UUID, nullable=False),
        sa.Column("name", sa.Text, nullable=False),
        sa.Column("meaning", sa.Text, nullable=False),
        sa.Column("logical_type", sa.Text, nullable=False),
        sa.Column("format", sa.Text, nullable=True),
        sa.Column("unit", sa.Text, nullable=True),
        sa.Column("classification", sa.Text, nullable=False),
        sa.Column("pii", sa.Boolean, nullable=False),
        sa.Column("owner_type", sa.Text, nullable=False),
        sa.Column("owner_id", sa.Text, nullable=False),
        _text_array("synonyms"),
        _text_array("examples"),
        _text_array("allowed_values"),
        sa.Column(
            "related_term_ids",
            postgresql.ARRAY(_UUID),
            nullable=False,
            server_default=sa.text("'{}'::uuid[]"),
        ),
        sa.Column("major", sa.Integer, nullable=False),
        sa.Column("minor", sa.Integer, nullable=False),
        sa.Column("state", sa.Text, nullable=False),
        sa.Column("base_version_id", _UUID, nullable=True),
        sa.Column("content_sha256", sa.Text, nullable=False),
        sa.Column("change_type", sa.Text, nullable=False),
        sa.Column("computed_change", sa.Text, nullable=False),
        _text_array("reason_codes"),
        sa.Column("proposed_by", sa.Text, nullable=False),
        sa.Column(
            "proposed_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False
        ),
        sa.Column("decided_by", sa.Text, nullable=True),
        sa.Column("decided_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("decision_reason", sa.Text, nullable=True),
        sa.Column("self_approved", sa.Boolean, nullable=False, server_default=sa.false()),
        sa.Column("classification_lowered", sa.Boolean, nullable=False, server_default=sa.false()),
        sa.Column("import_id", _UUID, nullable=True),
        sa.Column(
            "meaning_tsv",
            postgresql.TSVECTOR,
            sa.Computed("to_tsvector('english'::regconfig, meaning)", persisted=True),
            nullable=False,
        ),
        *audit_columns(),
        sa.ForeignKeyConstraint(["term_id"], [_TERM_ID]),
        sa.ForeignKeyConstraint(["base_version_id"], [_TERM_VERSION_ID]),
        sa.CheckConstraint(
            "state IN ('proposed', 'approved', 'superseded', 'rejected', 'withdrawn')",
            name="state_known",
        ),
        sa.CheckConstraint(
            "logical_type IN ('string', 'integer', 'number', 'boolean', 'date', 'timestamp', "
            "'time', 'object', 'array')",
            name="logical_type_known",
        ),
        sa.CheckConstraint(
            "classification IN ('public', 'internal', 'confidential', 'restricted')",
            name="classification_known",
        ),
        sa.CheckConstraint(
            "owner_type IN ('user', 'local_group', 'entra_group')", name="owner_type_known"
        ),
        sa.CheckConstraint("change_type IN ('new', 'minor', 'breaking')", name="change_type_known"),
        sa.CheckConstraint(
            "computed_change IN ('new', 'minor', 'breaking')", name="computed_change_known"
        ),
        sa.CheckConstraint("major >= 1 AND minor >= 0", name="version_numbers"),
        sa.CheckConstraint("length(name) BETWEEN 1 AND 200", name="name_length"),
    )
    op.create_index("ix_glossary_term_version_term_id", "glossary_term_version", ["term_id"])
    op.create_index(
        "ix_glossary_term_version_meaning_tsv",
        "glossary_term_version",
        ["meaning_tsv"],
        postgresql_using="gin",
    )
    op.create_index(
        "uq_glossary_term_version_number",
        "glossary_term_version",
        ["term_id", "major", "minor"],
        unique=True,
        postgresql_where=sa.text("state IN ('approved', 'superseded')"),
    )
    op.create_index(
        "uq_glossary_term_version_pending",
        "glossary_term_version",
        ["term_id"],
        unique=True,
        postgresql_where=sa.text("state = 'proposed'"),
    )
    # The term and its versions point at each other, so the head's pointers are added last. A
    # purge deletes the versions first; the pointers then fall back to NULL.
    op.create_foreign_key(
        "fk_glossary_term_current_version_id_glossary_term_version",
        "glossary_term",
        "glossary_term_version",
        ["current_version_id"],
        ["id"],
        ondelete="SET NULL",
    )
    op.create_foreign_key(
        "fk_glossary_term_latest_version_id_glossary_term_version",
        "glossary_term",
        "glossary_term_version",
        ["latest_version_id"],
        ["id"],
        ondelete="SET NULL",
    )

    op.create_table(
        "glossary_term_key",
        _uuid_pk(),
        sa.Column("term_id", _UUID, nullable=False),
        sa.Column("version_id", _UUID, nullable=False),
        sa.Column("organization_id", _UUID, nullable=True),
        sa.Column("kind", sa.Text, nullable=False),
        sa.Column("key", sa.Text, nullable=False),
        sa.Column("display", sa.Text, nullable=False),
        *audit_columns(),
        sa.ForeignKeyConstraint(["term_id"], [_TERM_ID]),
        sa.ForeignKeyConstraint(["version_id"], [_TERM_VERSION_ID]),
        sa.CheckConstraint("kind IN ('name', 'synonym', 'abbreviation')", name="kind_known"),
    )
    op.create_index(
        "ix_glossary_term_key_key_trgm",
        "glossary_term_key",
        ["key"],
        postgresql_using="gin",
        postgresql_ops={"key": "gin_trgm_ops"},
    )
    op.create_index("ix_glossary_term_key_key", "glossary_term_key", ["key"])
    op.create_index("ix_glossary_term_key_term_id", "glossary_term_key", ["term_id"])

    op.create_table(
        "glossary_abbreviation",
        _uuid_pk(),
        sa.Column("organization_id", _UUID, nullable=False),
        sa.Column("abbr", sa.Text, nullable=False),
        sa.Column("expansion", sa.Text, nullable=False),
        *audit_columns(),
        sa.UniqueConstraint(
            "organization_id", "abbr", name="uq_glossary_abbreviation_organization_id_abbr"
        ),
        sa.CheckConstraint("abbr ~ '^[a-z0-9]{1,12}$'", name="abbr_shape"),
        sa.CheckConstraint("length(expansion) BETWEEN 1 AND 200", name="expansion_length"),
    )

    op.create_table(
        "glossary_notice_dismissal",
        sa.Column("principal_id", sa.Text, nullable=False),
        sa.Column("version_id", _UUID, nullable=False),
        sa.Column(
            "dismissed_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False
        ),
        *audit_columns(),
        sa.PrimaryKeyConstraint("principal_id", "version_id"),
        sa.ForeignKeyConstraint(["version_id"], [_TERM_VERSION_ID]),
    )

    op.execute(_VERSION_REJECT_CHANGE)
    op.execute(
        f"""
        CREATE TRIGGER trg_glossary_term_version_immutable
        BEFORE UPDATE OF {_CONTENT_COLUMNS} ON glossary_term_version
        FOR EACH ROW EXECUTE FUNCTION glossary_term_version_reject_change()
        """
    )
    op.execute(_VERSION_REJECT_DELETE)
    op.execute(
        """
        CREATE TRIGGER trg_glossary_term_version_no_delete
        BEFORE DELETE ON glossary_term_version
        FOR EACH ROW EXECUTE FUNCTION glossary_term_version_reject_delete()
        """
    )
    op.execute(_TERM_REJECT_DELETE)
    op.execute(
        """
        CREATE TRIGGER trg_glossary_term_no_delete
        BEFORE DELETE ON glossary_term
        FOR EACH ROW EXECUTE FUNCTION glossary_term_reject_delete()
        """
    )


def downgrade() -> None:
    op.execute("DROP TRIGGER IF EXISTS trg_glossary_term_no_delete ON glossary_term")
    op.execute("DROP FUNCTION IF EXISTS glossary_term_reject_delete()")
    op.execute(
        "DROP TRIGGER IF EXISTS trg_glossary_term_version_no_delete ON glossary_term_version"
    )
    op.execute("DROP FUNCTION IF EXISTS glossary_term_version_reject_delete()")
    op.execute(
        "DROP TRIGGER IF EXISTS trg_glossary_term_version_immutable ON glossary_term_version"
    )
    op.execute("DROP FUNCTION IF EXISTS glossary_term_version_reject_change()")
    op.drop_table("glossary_notice_dismissal")
    op.drop_table("glossary_abbreviation")
    op.drop_table("glossary_term_key")
    op.drop_constraint(
        "fk_glossary_term_latest_version_id_glossary_term_version", "glossary_term", "foreignkey"
    )
    op.drop_constraint(
        "fk_glossary_term_current_version_id_glossary_term_version", "glossary_term", "foreignkey"
    )
    op.drop_table("glossary_term_version")
    op.drop_table("glossary_term")
