"""Glossary persistence models (migration ``0020_glossary``).

``GlossaryTerm`` is the mutable head of a term; ``GlossaryTermVersion`` holds one version whose
content columns the database never lets change after insert (any state). Only the decision
columns move: ``state``, the final ``major``/``minor``, ``change_type``, the decider, the decision
reason and the two flags. An approved term or version is never deleted; only never-approved terms
are purged, inside a folder purge transaction.

Audit snapshots come from ``__audit_fields__`` only. Those lists never name the term's content:
``meaning``, ``examples``, ``synonyms``, ``allowed_values`` and ``decision_reason`` stay in the
version row (``tests/repo/test_audit_no_secrets.py`` pins it). Names are at most 200 characters
(a CHECK constraint), so a snapshot's ``name`` is bounded.
"""

from __future__ import annotations

import uuid
from datetime import date, datetime
from typing import ClassVar

import uuid_utils.compat as uuid_compat
from dc_core.uow import AuditColumnsMixin
from sqlalchemy import (
    CHAR,
    Boolean,
    CheckConstraint,
    Computed,
    Date,
    DateTime,
    ForeignKey,
    Index,
    Integer,
    Text,
    UniqueConstraint,
    func,
    text,
)
from sqlalchemy.dialects.postgresql import ARRAY, TSVECTOR
from sqlalchemy.dialects.postgresql import UUID as PG_UUID
from sqlalchemy.orm import Mapped, mapped_column

from dc_contracts.models import ContractsBase

# Index and constraint names the API maps an IntegrityError by; the backstops behind the term lock.
UNIQUE_VERSION_NUMBER_INDEX = "uq_glossary_term_version_number"
UNIQUE_PENDING_PROPOSAL_INDEX = "uq_glossary_term_version_pending"
UNIQUE_ABBREVIATION_CONSTRAINT = "uq_glossary_abbreviation_organization_id_abbr"
# The personal lists' indexes (migration 0022).
OVERDUE_INDEX = "ix_glossary_term_overdue"
PROPOSED_BY_INDEX = "ix_glossary_term_version_proposed_by"

TERM_STATES = ("proposed", "approved", "deprecated", "rejected", "withdrawn")
VERSION_STATES = ("proposed", "approved", "superseded", "rejected", "withdrawn")
LOGICAL_TYPES = (
    "string",
    "integer",
    "number",
    "boolean",
    "date",
    "timestamp",
    "time",
    "object",
    "array",
)
# Ordered from the lowest to the highest level: a move down the tuple is a downgrade.
CLASSIFICATIONS = ("public", "internal", "confidential", "restricted")
OWNER_TYPES = ("user", "local_group", "entra_group")
CHANGE_TYPES = ("new", "minor", "breaking")
KEY_KINDS = ("name", "synonym", "abbreviation")
MAX_TERM_NAME_CHARS = 200


def _sql_in(column: str, values: tuple[str, ...]) -> str:
    return f"{column} IN ({', '.join(repr(value) for value in values)})"


def _uuid_pk() -> Mapped[uuid.UUID]:
    return mapped_column(
        PG_UUID(as_uuid=True),
        primary_key=True,
        default=uuid_compat.uuid7,
        server_default=text("uuidv7()"),
    )


def _text_array() -> Mapped[list[str]]:
    return mapped_column(ARRAY(Text), nullable=False, server_default=text("'{}'::text[]"))


class GlossaryTerm(ContractsBase, AuditColumnsMixin):
    """The mutable head of a term: scope, state, review date and version pointers.

    ``current_version_id`` is the approved head (None until the first approval);
    ``latest_version_id`` is the newest version of any state, so lists can show a never-approved
    term's proposal. ``ancestor_ids`` is root-first and includes the folder itself, taken from
    identity's folder facts, never from the client.
    """

    __tablename__ = "glossary_term"
    __table_args__ = (
        CheckConstraint(_sql_in("state", TERM_STATES), name="state_known"),
        CheckConstraint(f"length(name) BETWEEN 1 AND {MAX_TERM_NAME_CHARS}", name="name_length"),
        CheckConstraint("initial ~ '^[A-Z#]$'", name="initial_known"),
        Index("ix_glossary_term_ancestor_ids", "ancestor_ids", postgresql_using="gin"),
        Index("ix_glossary_term_folder_id", "folder_id", "id"),
        Index("ix_glossary_term_name_key", "name_key", "id"),
        # The overdue list (migration 0022): approved terms by review date, then id.
        Index(
            OVERDUE_INDEX,
            "review_by",
            "id",
            postgresql_where=text("state = 'approved'"),
        ),
    )
    __audit_fields__: ClassVar[tuple[str, ...]] = (
        "id",
        "folder_id",
        "organization_id",
        "name",
        "state",
        "current_version_id",
        "latest_version_id",
        "review_by",
        "replaced_by_term_id",
    )

    id: Mapped[uuid.UUID] = _uuid_pk()
    folder_id: Mapped[uuid.UUID] = mapped_column(PG_UUID(as_uuid=True), nullable=False)
    ancestor_ids: Mapped[list[uuid.UUID]] = mapped_column(
        ARRAY(PG_UUID(as_uuid=True)), nullable=False
    )
    # None for a term at ROOT (ROOT has no organization).
    organization_id: Mapped[uuid.UUID | None] = mapped_column(PG_UUID(as_uuid=True), nullable=True)
    state: Mapped[str] = mapped_column(Text, nullable=False)
    current_version_id: Mapped[uuid.UUID | None] = mapped_column(
        PG_UUID(as_uuid=True),
        ForeignKey("glossary_term_version.id", ondelete="SET NULL", use_alter=True),
        nullable=True,
    )
    latest_version_id: Mapped[uuid.UUID | None] = mapped_column(
        PG_UUID(as_uuid=True),
        ForeignKey("glossary_term_version.id", ondelete="SET NULL", use_alter=True),
        nullable=True,
    )
    name: Mapped[str] = mapped_column(Text, nullable=False)
    # dc_odcs.terms.normalise_name of the name, without abbreviation expansion.
    name_key: Mapped[str] = mapped_column(Text, nullable=False)
    # dc_odcs.terms.name_initial: "A" to "Z" or "#".
    initial: Mapped[str] = mapped_column(CHAR(1), nullable=False)
    review_by: Mapped[date | None] = mapped_column(Date, nullable=True)
    last_confirmed_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    last_confirmed_by: Mapped[str | None] = mapped_column(Text, nullable=True)
    deprecated_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    deprecated_by: Mapped[str | None] = mapped_column(Text, nullable=True)
    replaced_by_term_id: Mapped[uuid.UUID | None] = mapped_column(
        PG_UUID(as_uuid=True), ForeignKey("glossary_term.id"), nullable=True
    )


class GlossaryTermVersion(ContractsBase, AuditColumnsMixin):
    """One version of a term. Its content never changes after insert (database trigger).

    ``major``/``minor`` are provisional while proposed and final once approved; only approved and
    superseded rows must be unique per number. ``computed_change`` is the server's floor for the
    approver's ``change_type``; ``reason_codes`` are static texts explaining it.
    """

    __tablename__ = "glossary_term_version"
    __table_args__ = (
        CheckConstraint(_sql_in("state", VERSION_STATES), name="state_known"),
        CheckConstraint(_sql_in("logical_type", LOGICAL_TYPES), name="logical_type_known"),
        CheckConstraint(_sql_in("classification", CLASSIFICATIONS), name="classification_known"),
        CheckConstraint(_sql_in("owner_type", OWNER_TYPES), name="owner_type_known"),
        CheckConstraint(_sql_in("change_type", CHANGE_TYPES), name="change_type_known"),
        CheckConstraint(_sql_in("computed_change", CHANGE_TYPES), name="computed_change_known"),
        CheckConstraint("major >= 1 AND minor >= 0", name="version_numbers"),
        CheckConstraint(f"length(name) BETWEEN 1 AND {MAX_TERM_NAME_CHARS}", name="name_length"),
        Index("ix_glossary_term_version_term_id", "term_id"),
        # A proposer's own proposals and decision notices (migration 0022), newest id first.
        Index(PROPOSED_BY_INDEX, "proposed_by", "id"),
        Index("ix_glossary_term_version_meaning_tsv", "meaning_tsv", postgresql_using="gin"),
        Index(
            UNIQUE_VERSION_NUMBER_INDEX,
            "term_id",
            "major",
            "minor",
            unique=True,
            postgresql_where=text("state IN ('approved', 'superseded')"),
        ),
        Index(
            UNIQUE_PENDING_PROPOSAL_INDEX,
            "term_id",
            unique=True,
            postgresql_where=text("state = 'proposed'"),
        ),
    )
    __audit_fields__: ClassVar[tuple[str, ...]] = (
        "id",
        "term_id",
        "base_version_id",
        "import_id",
        "name",
        "major",
        "minor",
        "state",
        "change_type",
        "computed_change",
        "logical_type",
        "format",
        "unit",
        "classification",
        "pii",
        "owner_type",
        "owner_id",
        "content_sha256",
        "self_approved",
        "classification_lowered",
    )

    id: Mapped[uuid.UUID] = _uuid_pk()
    term_id: Mapped[uuid.UUID] = mapped_column(
        PG_UUID(as_uuid=True), ForeignKey("glossary_term.id"), nullable=False
    )
    name: Mapped[str] = mapped_column(Text, nullable=False)
    meaning: Mapped[str] = mapped_column(Text, nullable=False)
    logical_type: Mapped[str] = mapped_column(Text, nullable=False)
    format: Mapped[str | None] = mapped_column(Text, nullable=True)
    unit: Mapped[str | None] = mapped_column(Text, nullable=True)
    classification: Mapped[str] = mapped_column(Text, nullable=False)
    pii: Mapped[bool] = mapped_column(Boolean, nullable=False)
    owner_type: Mapped[str] = mapped_column(Text, nullable=False)
    owner_id: Mapped[str] = mapped_column(Text, nullable=False)
    synonyms: Mapped[list[str]] = _text_array()
    examples: Mapped[list[str]] = _text_array()
    allowed_values: Mapped[list[str]] = _text_array()
    related_term_ids: Mapped[list[uuid.UUID]] = mapped_column(
        ARRAY(PG_UUID(as_uuid=True)), nullable=False, server_default=text("'{}'::uuid[]")
    )
    major: Mapped[int] = mapped_column(Integer, nullable=False)
    minor: Mapped[int] = mapped_column(Integer, nullable=False)
    state: Mapped[str] = mapped_column(Text, nullable=False)
    base_version_id: Mapped[uuid.UUID | None] = mapped_column(
        PG_UUID(as_uuid=True), ForeignKey("glossary_term_version.id"), nullable=True
    )
    content_sha256: Mapped[str] = mapped_column(Text, nullable=False)
    change_type: Mapped[str] = mapped_column(Text, nullable=False)
    computed_change: Mapped[str] = mapped_column(Text, nullable=False)
    reason_codes: Mapped[list[str]] = _text_array()
    proposed_by: Mapped[str] = mapped_column(Text, nullable=False)
    proposed_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )
    decided_by: Mapped[str | None] = mapped_column(Text, nullable=True)
    decided_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    decision_reason: Mapped[str | None] = mapped_column(Text, nullable=True)
    self_approved: Mapped[bool] = mapped_column(
        Boolean, nullable=False, server_default=text("false")
    )
    classification_lowered: Mapped[bool] = mapped_column(
        Boolean, nullable=False, server_default=text("false")
    )
    import_id: Mapped[uuid.UUID | None] = mapped_column(PG_UUID(as_uuid=True), nullable=True)
    # Generated by the database from the immutable meaning; never written by the application.
    meaning_tsv: Mapped[str] = mapped_column(
        TSVECTOR,
        Computed("to_tsvector('english'::regconfig, meaning)", persisted=True),
        nullable=False,
    )


class GlossaryTermKey(ContractsBase, AuditColumnsMixin):
    """One normalised search key of a term: its name, a synonym or an abbreviation variant.

    Rows are derived inside an already audited term write and rebuilt there, so they need no
    event of their own.
    """

    __tablename__ = "glossary_term_key"
    __audit_event_required__: ClassVar[bool] = False
    __audit_fields__: ClassVar[tuple[str, ...]] = ()
    __table_args__ = (
        CheckConstraint(_sql_in("kind", KEY_KINDS), name="kind_known"),
        Index(
            "ix_glossary_term_key_key_trgm",
            "key",
            postgresql_using="gin",
            postgresql_ops={"key": "gin_trgm_ops"},
        ),
        Index("ix_glossary_term_key_key", "key"),
        Index("ix_glossary_term_key_term_id", "term_id"),
    )

    id: Mapped[uuid.UUID] = _uuid_pk()
    term_id: Mapped[uuid.UUID] = mapped_column(
        PG_UUID(as_uuid=True), ForeignKey("glossary_term.id"), nullable=False
    )
    version_id: Mapped[uuid.UUID] = mapped_column(
        PG_UUID(as_uuid=True), ForeignKey("glossary_term_version.id"), nullable=False
    )
    # The term's Organization (None at ROOT), copied so search never joins the term.
    organization_id: Mapped[uuid.UUID | None] = mapped_column(PG_UUID(as_uuid=True), nullable=True)
    kind: Mapped[str] = mapped_column(Text, nullable=False)
    key: Mapped[str] = mapped_column(Text, nullable=False)
    display: Mapped[str] = mapped_column(Text, nullable=False)
    # When an approved version of the term first had this name or synonym key (migration 0025):
    # kept across approvals that keep the key, stamped for a new key, null while the head is a
    # proposal and on abbreviation rows. A mandatory-binding match warns until this plus the grace.
    approved_since: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)


class GlossaryAbbreviation(ContractsBase, AuditColumnsMixin):
    """One entry of an Organization's abbreviation list (lowercase letters and digits, 1-12)."""

    __tablename__ = "glossary_abbreviation"
    __table_args__ = (
        UniqueConstraint("organization_id", "abbr", name=UNIQUE_ABBREVIATION_CONSTRAINT),
        CheckConstraint("abbr ~ '^[a-z0-9]{1,12}$'", name="abbr_shape"),
        CheckConstraint("length(expansion) BETWEEN 1 AND 200", name="expansion_length"),
    )
    __audit_fields__: ClassVar[tuple[str, ...]] = ("id", "organization_id", "abbr", "expansion")

    id: Mapped[uuid.UUID] = _uuid_pk()
    organization_id: Mapped[uuid.UUID] = mapped_column(PG_UUID(as_uuid=True), nullable=False)
    abbr: Mapped[str] = mapped_column(Text, nullable=False)
    expansion: Mapped[str] = mapped_column(Text, nullable=False)


class GlossaryNoticeDismissal(ContractsBase, AuditColumnsMixin):
    """A user dismissed the in-app notice of one decided proposal: a preference, not an event."""

    __tablename__ = "glossary_notice_dismissal"
    __audit_event_required__: ClassVar[bool] = False
    __audit_fields__: ClassVar[tuple[str, ...]] = ()

    principal_id: Mapped[str] = mapped_column(Text, primary_key=True)
    version_id: Mapped[uuid.UUID] = mapped_column(
        PG_UUID(as_uuid=True), ForeignKey("glossary_term_version.id"), primary_key=True
    )
    dismissed_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )


# --- auto-detection (migration 0026) ------------------------------------------------------------

CANDIDATE_STATES = ("open", "dismissed", "promoted", "merged")
EVIDENCE_SOURCES = ("contract", "upload")
MAX_EVIDENCE_DESCRIPTION_CHARS = 1000


class GlossaryCandidate(ContractsBase, AuditColumnsMixin):
    """A candidate term in one partition (an Organization folder, or the ROOT folder).

    The detector creates it without an event (derived data, like the sunset scheduler); steward
    decisions are audited by their own routes. The snapshot never names the meaning texts.
    """

    __tablename__ = "glossary_candidate"
    __audit_event_required__: ClassVar[bool] = False
    __audit_fields__: ClassVar[tuple[str, ...]] = (
        "id",
        "partition_folder_id",
        "state",
        "merged_into_id",
        "term_id",
        "decided_by",
        "decided_at",
    )
    __table_args__ = (
        CheckConstraint(_sql_in("state", CANDIDATE_STATES), name="state_known"),
        CheckConstraint(
            "meaning_name IS NULL OR length(meaning_name) BETWEEN 1 AND 200",
            name="meaning_name_length",
        ),
        CheckConstraint(
            "meaning_definition IS NULL OR length(meaning_definition) BETWEEN 1 AND 2000",
            name="meaning_definition_length",
        ),
        CheckConstraint(
            "dismiss_reason IS NULL OR length(dismiss_reason) <= 1000",
            name="dismiss_reason_length",
        ),
        Index("ix_glossary_candidate_partition", "partition_folder_id", "state", "id"),
    )

    id: Mapped[uuid.UUID] = _uuid_pk()
    partition_folder_id: Mapped[uuid.UUID] = mapped_column(PG_UUID(as_uuid=True), nullable=False)
    state: Mapped[str] = mapped_column(Text, nullable=False, server_default=text("'open'"))
    merged_into_id: Mapped[uuid.UUID | None] = mapped_column(
        PG_UUID(as_uuid=True), ForeignKey("glossary_candidate.id"), nullable=True
    )
    term_id: Mapped[uuid.UUID | None] = mapped_column(
        PG_UUID(as_uuid=True), ForeignKey("glossary_term.id"), nullable=True
    )
    meaning_name: Mapped[str | None] = mapped_column(Text, nullable=True)
    meaning_definition: Mapped[str | None] = mapped_column(Text, nullable=True)
    meaning_logical_type: Mapped[str | None] = mapped_column(Text, nullable=True)
    dismiss_reason: Mapped[str | None] = mapped_column(Text, nullable=True)
    decided_by: Mapped[str | None] = mapped_column(Text, nullable=True)
    decided_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)


class GlossaryCandidateKey(ContractsBase):
    """Which candidate owns a (partition, key, type family); a rescan files under that owner."""

    __tablename__ = "glossary_candidate_key"
    # Derived data the detector rebuilds from published contracts: no event, nothing to snapshot.
    __audit_event_required__: ClassVar[bool] = False
    __audit_fields__: ClassVar[tuple[str, ...]] = ()
    __table_args__ = (
        UniqueConstraint(
            "partition_folder_id",
            "key",
            "type_family",
            name="uq_glossary_candidate_key_partition_folder_id_key_type_family",
        ),
        Index("ix_glossary_candidate_key_candidate_id", "candidate_id"),
    )

    id: Mapped[uuid.UUID] = _uuid_pk()
    partition_folder_id: Mapped[uuid.UUID] = mapped_column(PG_UUID(as_uuid=True), nullable=False)
    key: Mapped[str] = mapped_column(Text, nullable=False)
    type_family: Mapped[str] = mapped_column(Text, nullable=False)
    candidate_id: Mapped[uuid.UUID] = mapped_column(
        PG_UUID(as_uuid=True), ForeignKey("glossary_candidate.id"), nullable=False
    )


class GlossaryCandidateUpload(ContractsBase):
    """One uploaded candidate source (a column inventory): who, where, hash and row count."""

    __tablename__ = "glossary_candidate_upload"
    # The upload's event snapshot: metadata only, never a column name, type or comment.
    __audit_fields__: ClassVar[tuple[str, ...]] = (
        "id",
        "folder_id",
        "partition_folder_id",
        "uploaded_by",
        "content_sha256",
        "rows",
    )
    __table_args__ = (
        CheckConstraint("rows >= 0", name="rows_not_negative"),
        Index("ix_glossary_candidate_upload_folder_id", "folder_id"),
    )

    id: Mapped[uuid.UUID] = _uuid_pk()
    folder_id: Mapped[uuid.UUID] = mapped_column(PG_UUID(as_uuid=True), nullable=False)
    partition_folder_id: Mapped[uuid.UUID] = mapped_column(PG_UUID(as_uuid=True), nullable=False)
    uploaded_by: Mapped[str] = mapped_column(Text, nullable=False)
    content_sha256: Mapped[str] = mapped_column(Text, nullable=False)
    rows: Mapped[int] = mapped_column(Integer, nullable=False)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )


class GlossaryCandidateEvidence(ContractsBase):
    """One observed column: names, types and a bounded description, never a data value.

    Contract and version ids carry no foreign key: the detector and the folder purge prune these
    derived rows. ``folder_ancestor_ids`` is root-first and includes the folder (``scope_clause``).
    """

    __tablename__ = "glossary_candidate_evidence"
    # Derived data the detector rebuilds from published contracts: no event, nothing to snapshot.
    __audit_event_required__: ClassVar[bool] = False
    __audit_fields__: ClassVar[tuple[str, ...]] = ()
    __table_args__ = (
        CheckConstraint(_sql_in("source", EVIDENCE_SOURCES), name="source_known"),
        CheckConstraint(
            "(source = 'contract') = (contract_id IS NOT NULL AND version_id IS NOT NULL)"
            " AND (source = 'upload') = (upload_id IS NOT NULL)",
            name="source_ids",
        ),
        CheckConstraint(
            "description IS NULL OR length(description) <= 1000", name="description_length"
        ),
        Index("ix_glossary_candidate_evidence_key", "partition_folder_id", "key", "type_family"),
        Index("ix_glossary_candidate_evidence_contract_id", "contract_id"),
        Index("ix_glossary_candidate_evidence_upload_id", "upload_id"),
        Index(
            "ix_glossary_candidate_evidence_folder_ancestor_ids",
            "folder_ancestor_ids",
            postgresql_using="gin",
        ),
    )

    id: Mapped[uuid.UUID] = _uuid_pk()
    partition_folder_id: Mapped[uuid.UUID] = mapped_column(PG_UUID(as_uuid=True), nullable=False)
    key: Mapped[str] = mapped_column(Text, nullable=False)
    type_family: Mapped[str] = mapped_column(Text, nullable=False)
    source: Mapped[str] = mapped_column(Text, nullable=False)
    folder_id: Mapped[uuid.UUID] = mapped_column(PG_UUID(as_uuid=True), nullable=False)
    folder_ancestor_ids: Mapped[list[uuid.UUID]] = mapped_column(
        ARRAY(PG_UUID(as_uuid=True)), nullable=False
    )
    contract_id: Mapped[uuid.UUID | None] = mapped_column(PG_UUID(as_uuid=True), nullable=True)
    version_id: Mapped[uuid.UUID | None] = mapped_column(PG_UUID(as_uuid=True), nullable=True)
    upload_id: Mapped[uuid.UUID | None] = mapped_column(
        PG_UUID(as_uuid=True), ForeignKey("glossary_candidate_upload.id"), nullable=True
    )
    table_name: Mapped[str | None] = mapped_column(Text, nullable=True)
    pointer: Mapped[str | None] = mapped_column(Text, nullable=True)
    column_name: Mapped[str] = mapped_column(Text, nullable=False)
    logical_type: Mapped[str | None] = mapped_column(Text, nullable=True)
    physical_type: Mapped[str | None] = mapped_column(Text, nullable=True)
    description: Mapped[str | None] = mapped_column(Text, nullable=True)


class GlossaryDetectScan(ContractsBase):
    """The detector's watermark: the Latest version it last scanned, per contract."""

    __tablename__ = "glossary_detect_scan"
    # Derived data the detector rebuilds from published contracts: no event, nothing to snapshot.
    __audit_event_required__: ClassVar[bool] = False
    __audit_fields__: ClassVar[tuple[str, ...]] = ()

    contract_id: Mapped[uuid.UUID] = mapped_column(PG_UUID(as_uuid=True), primary_key=True)
    version_id: Mapped[uuid.UUID] = mapped_column(PG_UUID(as_uuid=True), nullable=False)
    scanned_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )


class GlossaryDetectPartition(ContractsBase):
    """A partition whose evidence changed since it was last clustered (``dirty``)."""

    __tablename__ = "glossary_detect_partition"
    # Derived data the detector rebuilds from published contracts: no event, nothing to snapshot.
    __audit_event_required__: ClassVar[bool] = False
    __audit_fields__: ClassVar[tuple[str, ...]] = ()

    partition_folder_id: Mapped[uuid.UUID] = mapped_column(PG_UUID(as_uuid=True), primary_key=True)
    dirty: Mapped[bool] = mapped_column(Boolean, nullable=False, server_default=text("true"))
    changed_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )
    clustered_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)


# Every glossary model. ``migrations/env.py`` imports this, so ``migrate check`` sees the tables.
GLOSSARY_MODELS: tuple[type[ContractsBase], ...] = (
    GlossaryTerm,
    GlossaryTermVersion,
    GlossaryTermKey,
    GlossaryAbbreviation,
    GlossaryNoticeDismissal,
    GlossaryCandidate,
    GlossaryCandidateKey,
    GlossaryCandidateUpload,
    GlossaryCandidateEvidence,
    GlossaryDetectScan,
    GlossaryDetectPartition,
)
