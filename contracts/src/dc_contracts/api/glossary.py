"""Business glossary routes: ``/api/v1/glossary`` (the second public prefix contracts owns).

Writes check their permission at a folder: ``glossary:propose`` at the path folder or at the
term's folder (change proposals, proposing a rejected or withdrawn term again, and the no-write
change check), ``glossary:approve`` (interactive only) at the proposal's folder to approve or
reject, ``glossary:propose`` there to withdraw one's own proposal, and ``glossary:deprecate`` at
the term's folder, so a caller who may not read the folder gets the same 404 as for an unknown
id. No route deletes a term. Single reads by id pass the principal-level ``glossary:list`` gate and
then the visibility rule of ``dc_contracts.glossary.visibility``: a hidden term answers the 404 of
an unknown one, recorded as a refusal by identity.

``GET /terms`` lists and searches the terms the caller may see (``dc_contracts.glossary.search``):
trimmed in SQL by the same visibility rule, in keyset pages, with no total or count.

``GET /terms/{term_id}/versions`` and ``GET /terms/{term_id}/history`` feed the term page's tabs
(``dc_contracts.glossary.history``). The versions list follows the visibility rule and adds the
unreleased versions only where the caller may read proposals. The history reads contracts' own
outbox rows through an allow-list and needs ``glossary:read`` at the term's folder; anyone else
gets the 404, recorded as a refusal.

``GET /review-queue`` lists the pending proposals the caller may decide, oldest first, and
``GET /review-queue/summary`` counts them, capped at 100 (``dc_contracts.glossary.queue``): both
are trimmed in SQL by the caller's ``glossary:approve`` scope, with the caller's own proposals only
inside the ``glossary:approve-own`` scope. A caller without approve rights gets an empty page and
``{"pending": 0}``, never a 403. The summary is the only count the glossary answers.

``GET /proposals/{version_id}`` is the review page's data: the proposal, the version it changes,
the server's verdict, the flags, the visible near-duplicates, the decision once made, and what the
caller may do with it (computed from ``Decision.permissions`` at the term's folder, never from a
role name). It needs ``glossary:read`` at the term's folder; anyone else gets the 404 of an
unknown id, recorded by identity as a refusal.

``GET /overdue``, ``GET /my-proposals`` and ``GET /notices`` are the caller's own lists
(``dc_contracts.glossary.personal``): the approved terms past their review date that the caller
owns (as the user or through a group) or stewards (``glossary:approve`` at the folder), every
proposal the caller made, and the decisions others made on them in the last 30 days that the
caller has not dismissed. ``POST /terms/{term_id}/confirm`` sets a new review date without a new
version, for the owner or a holder of ``glossary:approve`` at the term's folder.
``POST /notices/{version_id}/dismiss`` hides one notice for the caller. Both writes pass the
principal-level ``glossary:write`` gate, which a read-only token does not hold.

``GET /abbreviations`` lists the built-in abbreviations and the lists of the Organizations whose
terms the caller reads (``dc_contracts.glossary.abbreviations``). ``POST`` and ``DELETE`` under
``/organizations/{organization_id}/abbreviations`` change one Organization's list; they need
``glossary:curate`` at that folder, which must be an Organization (else the 404 of an unknown
folder), and each rebuilds the Organization's search keys in the same transaction.

``/terms/{term_id}/versions/{ref}`` is the stable address a contract keeps. ``ref`` is ``<major>``
(the newest approved minor of that major) or ``<major>.<minor>``; anything else is the 404.
"""

from __future__ import annotations

import asyncio
import uuid
from collections.abc import Iterable, Mapping
from datetime import date, datetime
from typing import Annotated, Literal

from dc_auth.authorizer import AuthorizerUnavailable, FolderFacts, GranteeAuthorizer, Outcome
from dc_auth.authz_wire import PrincipalRef
from dc_auth.deps import (
    UnitOfWorkDep,
    authenticate,
    current_decision,
    recorded_refusal,
    require,
)
from dc_auth.principal import Principal
from dc_core.app import read_session
from dc_core.body import read_body_capped
from dc_core.policy import PolicyRouter
from dc_core.problems import ProblemError
from dc_odcs.terms import MAX_TERM_BINDINGS, MAX_TERM_MAJOR
from fastapi import Depends, Path, Query, Request, Response
from pydantic import (
    AfterValidator,
    BaseModel,
    BeforeValidator,
    ConfigDict,
    Field,
    StrictBool,
    StrictInt,
    StringConstraints,
    model_validator,
)
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from dc_contracts.glossary import history, personal, queue
from dc_contracts.glossary.abbreviations import (
    ABBR_MAX_CHARS,
    ABBR_PATTERN,
    EXPANSION_INPUT_MAX_CHARS,
    EXPANSION_SAME_AS_ABBR,
    AbbreviationRow,
    AbbreviationSource,
    add_abbreviation,
    list_abbreviations,
    normalise_expansion,
    remove_abbreviation,
)
from dc_contracts.glossary.abbreviations import DEFAULT_LIMIT as ABBREVIATION_DEFAULT_LIMIT
from dc_contracts.glossary.abbreviations import MAX_LIMIT as ABBREVIATION_MAX_LIMIT
from dc_contracts.glossary.abbreviations import MAX_Q_LENGTH as ABBREVIATION_MAX_Q_LENGTH
from dc_contracts.glossary.compat import ChangeType
from dc_contracts.glossary.fields import (
    MAX_ALLOWED_VALUES,
    MAX_EXAMPLES,
    MAX_RELATED_TERMS,
    MAX_SYNONYMS,
    TERM_NAME_MAX_CHARS,
    AllowedValue,
    Example,
    FormatText,
    GlossaryClassification,
    GlossaryLogicalType,
    Meaning,
    TermName,
    UnitText,
)
from dc_contracts.glossary.importer import (
    MEDIA_TYPES,
    ImportCaps,
    ImportPlan,
    ImportResult,
    apply_import,
    media_type_of,
    parse_import,
    plan_import,
)
from dc_contracts.glossary.matcher import NearDuplicate, NearDuplicateReason, similar_terms
from dc_contracts.glossary.models import GlossaryTerm, GlossaryTermVersion
from dc_contracts.glossary.search import (
    DEFAULT_LIMIT,
    MAX_LIMIT,
    MAX_Q_LENGTH,
    TermFilters,
    TermHit,
    is_overdue,
    search_terms,
)
from dc_contracts.glossary.service import (
    RELEASED_VERSION_STATES,
    NameTakenError,
    TermContent,
    approve_proposal,
    check_owner,
    check_related_terms,
    confirm_review,
    deprecate_term,
    first_visible,
    keep_hidden_related,
    load_version,
    name_taken,
    not_found,
    plan_change,
    precheck_change,
    propose_change,
    propose_term,
    refuse_visible_name_conflict,
    reject_proposal,
    resolve_version_ref,
    stable_url,
    term_not_approved,
    utc_today,
    visible_related_terms,
    withdraw_proposal,
)
from dc_contracts.glossary.term_matches import (
    MAX_MATCH_COLUMN_CHARS,
    MAX_MATCH_COLUMNS,
    BindingRef,
    BindingSpec,
    BindingStatus,
    ColumnMatch,
    MatchKind,
    column_matches,
    resolve_binding_specs,
)
from dc_contracts.glossary.visibility import (
    READ,
    READ_APPROVED,
    TermScopes,
    can_read_proposals,
    decisive_permission,
    is_term_visible,
    load_term_scopes,
    unavailable,
)
from dc_contracts.settings import ContractsSettings

router = PolicyRouter(prefix="/api/v1/glossary", tags=["glossary"])

OWNER_ID_MAX_CHARS = 200
REJECT_REASON_MAX_CHARS = 1000
# "<major>.<minor>" with two 9-digit numbers is 19 characters; longer refs are never valid.
VERSION_REF_MAX_CHARS = 19

# The literal equals dc_contracts.glossary.models OWNER_TYPES (contracts/tests/unit/
# test_glossary_dto.py pins it, with the content literals of dc_contracts.glossary.fields).
GlossaryOwnerType = Literal["user", "local_group", "entra_group"]
# The term states (dc_contracts.glossary.models TERM_STATES) plus "any".
GlossaryStateFilter = Literal["proposed", "approved", "deprecated", "rejected", "withdrawn", "any"]
GlossaryMatchKind = Literal["synonym", "abbreviation"]

OwnerId = Annotated[str, StringConstraints(min_length=1, max_length=OWNER_ID_MAX_CHARS)]
VersionRef = Annotated[str, Path(min_length=1, max_length=VERSION_REF_MAX_CHARS)]


def _iso_text_only(value: object) -> object:
    """A date arrives as ``YYYY-MM-DD`` text only, never as a number of seconds."""
    if not isinstance(value, str):
        raise ValueError("must be a date in the form YYYY-MM-DD")
    return value


IsoDate = Annotated[date, BeforeValidator(_iso_text_only)]


def _no_control_characters(value: str) -> str:
    """A reason is plain text: line breaks are kept, other control characters are refused."""
    if any(ord(char) < 32 and char != "\n" or ord(char) == 127 for char in value):
        raise ValueError("must not contain control characters other than line breaks")
    return value


RejectReason = Annotated[
    str,
    StringConstraints(strip_whitespace=True, min_length=1, max_length=REJECT_REASON_MAX_CHARS),
    AfterValidator(_no_control_characters),
]


class GlossaryOwnerIn(BaseModel):
    """The person or group who answers questions about the term, as a typed principal id."""

    model_config = ConfigDict(extra="forbid")

    type: GlossaryOwnerType
    id: OwnerId


class GlossaryTermProposalIn(BaseModel):
    """A new term. Every core field is required: name, meaning, logical type, classification,
    PII and owner. Text is stored as plain text, exactly as checked here. ``related_term_ids``
    (at most 20) must each be another approved term you can see."""

    model_config = ConfigDict(extra="forbid")

    name: TermName
    meaning: Meaning
    synonyms: list[TermName] = Field(default_factory=list, max_length=MAX_SYNONYMS)
    examples: list[Example] = Field(default_factory=list, max_length=MAX_EXAMPLES)
    logical_type: GlossaryLogicalType
    format: FormatText | None = None
    allowed_values: list[AllowedValue] = Field(default_factory=list, max_length=MAX_ALLOWED_VALUES)
    unit: UnitText | None = None
    classification: GlossaryClassification
    pii: StrictBool
    owner: GlossaryOwnerIn
    related_term_ids: list[uuid.UUID] = Field(default_factory=list, max_length=MAX_RELATED_TERMS)

    @model_validator(mode="after")
    def _no_duplicates(self) -> GlossaryTermProposalIn:
        repeating: tuple[tuple[str, list[str] | list[uuid.UUID]], ...] = (
            ("synonyms", self.synonyms),
            ("allowed_values", self.allowed_values),
            ("related_term_ids", self.related_term_ids),
        )
        for name, values in repeating:
            if len(set(values)) != len(values):
                raise ValueError(f"{name} must not repeat a value")
        return self


class GlossaryTermChangeIn(GlossaryTermProposalIn):
    """The full content of a changed term, with the same fields and limits as a new term. The
    term's folder never changes."""


class GlossaryApproveIn(BaseModel):
    """Optional approval choices. ``review_by`` defaults to 12 months after today (UTC).
    ``change_type`` defaults to the server's verdict for a change proposal; it may raise a minor
    change to breaking, never lower a breaking one. A new term takes none."""

    model_config = ConfigDict(extra="forbid")

    review_by: IsoDate | None = None
    change_type: ChangeType | None = None


class GlossaryConfirmIn(BaseModel):
    """Optional new review date (``YYYY-MM-DD``, today or later). Defaults to 12 months after
    today (UTC)."""

    model_config = ConfigDict(extra="forbid")

    review_by: IsoDate | None = None


class GlossaryRejectIn(BaseModel):
    """Why the proposal is rejected (1 to 1000 characters). The proposer sees it on the version;
    the audit event never carries it."""

    model_config = ConfigDict(extra="forbid")

    reason: RejectReason


class GlossaryDeprecateIn(BaseModel):
    """Optional successor: another approved term you can see, shown to readers of the deprecated
    term."""

    model_config = ConfigDict(extra="forbid")

    replaced_by_term_id: uuid.UUID | None = None


class GlossaryChangeCheckOut(BaseModel):
    """What a change proposal with this content would be. Nothing is written."""

    change: ChangeType
    reason_codes: list[str]
    classification_lowered: bool
    provisional_version: str


class GlossaryOwnerOut(BaseModel):
    type: str
    id: str


class GlossaryTermVersionOut(BaseModel):
    """One term version. ``stable_url`` is set for released (approved or superseded) versions."""

    id: uuid.UUID
    term_id: uuid.UUID
    term_state: str
    version: str
    major: int
    minor: int
    state: str
    name: str
    meaning: str
    synonyms: list[str]
    examples: list[str]
    logical_type: str
    format: str | None
    allowed_values: list[str]
    unit: str | None
    classification: str
    pii: bool
    owner: GlossaryOwnerOut
    related_term_ids: list[uuid.UUID]
    change_type: str
    computed_change: str
    reason_codes: list[str]
    content_sha256: str
    proposed_by: str
    proposed_at: datetime
    decided_by: str | None
    decided_at: datetime | None
    self_approved: bool
    classification_lowered: bool
    stable_url: str | None


class GlossaryRelatedTermOut(BaseModel):
    """A related term you can see, with its state (it may have been deprecated since)."""

    id: uuid.UUID
    name: str
    state: str


class GlossaryPendingProposalOut(BaseModel):
    """The change waiting for a decision: which version, who proposed it and when."""

    version_id: uuid.UUID
    version: str
    proposed_by: str
    proposed_at: datetime


class GlossaryTermOut(BaseModel):
    """A term: its approved head (``current_version``, null until the first approval) and, for
    callers who may read proposals in its folder, its pending ``proposal`` and the
    ``pending_proposal`` summary (null for everyone else). ``related`` lists the related terms of
    the approved version (of the newest version while the term was never approved) that you can
    see; a related term you cannot see is left out."""

    id: uuid.UUID
    folder_id: uuid.UUID
    organization_id: uuid.UUID | None
    name: str
    state: str
    review_by: date | None
    stable_url: str | None
    current_version: GlossaryTermVersionOut | None
    proposal: GlossaryTermVersionOut | None
    # Always sent; the defaults only keep earlier generated clients compiling.
    pending_proposal: GlossaryPendingProposalOut | None = None
    related: list[GlossaryRelatedTermOut] = Field(default_factory=list)
    # Who last confirmed the term still valid, and when (null until someone does).
    last_confirmed_at: datetime | None = None
    last_confirmed_by: str | None = None
    created_by: str
    created_at: datetime
    updated_by: str
    updated_at: datetime


class GlossaryTermMatchOut(BaseModel):
    """Which synonym or abbreviation spelling of the term matched the search."""

    kind: GlossaryMatchKind
    value: str


class GlossaryTermListItemOut(BaseModel):
    """One term in a list: the head version's summary (approved, else the newest proposal).
    ``organization_id`` is the Organization the term's folder belongs to, null for a company-wide
    term at ROOT, as on the term itself; a reader who cannot see the term's folder still knows a
    company-wide term by it."""

    id: uuid.UUID
    name: str
    meaning_preview: str
    logical_type: str
    format: str | None
    classification: str
    pii: bool
    state: str
    review_by: date | None
    overdue: bool
    folder_id: uuid.UUID
    organization_id: uuid.UUID | None
    matched: GlossaryTermMatchOut | None


class GlossarySimilarItemOut(BaseModel):
    """A term you may see that resembles the name. ``reason``: ``same_name`` (the same name),
    ``synonym_of`` (the name is one of its synonyms) or ``similar_to`` (a near spelling).
    ``blocking`` is true for an exact match with an approved term: approval would refuse the name.
    """

    id: uuid.UUID
    name: str
    folder_id: uuid.UUID
    state: str
    reason: NearDuplicateReason
    blocking: bool


class GlossarySimilarOut(BaseModel):
    """At most 5 terms, exact matches first, then the most similar. There is no count."""

    items: list[GlossarySimilarItemOut]


def _no_control_characters_at_all(value: str) -> str:
    """A column name is one line of plain text: every control character is refused."""
    if any(ord(char) < 32 or ord(char) == 127 for char in value):
        raise ValueError("must not contain control characters")
    return value


ColumnName = Annotated[
    str,
    StringConstraints(min_length=1, max_length=MAX_MATCH_COLUMN_CHARS),
    AfterValidator(_no_control_characters_at_all),
]


class GlossaryBindingRefIn(BaseModel):
    """One column binding of the contract: the term id and the major its URL pins."""

    model_config = ConfigDict(extra="forbid")

    term_id: uuid.UUID
    major: Annotated[StrictInt, Field(ge=1, le=MAX_TERM_MAJOR)]


class GlossaryTermMatchesIn(BaseModel):
    """The contract's folder, the column names the editor wants hints for and the column
    bindings whose pinned spec it wants."""

    model_config = ConfigDict(extra="forbid")

    folder_id: uuid.UUID
    columns: list[ColumnName] = Field(default_factory=list, max_length=MAX_MATCH_COLUMNS)
    bindings: list[GlossaryBindingRefIn] = Field(default_factory=list, max_length=MAX_TERM_BINDINGS)


class GlossaryMatchedTermOut(BaseModel):
    """A term a column looks like: its head version's summary (approved, else the proposal) and
    which key matched (``name``, ``synonym`` or ``abbreviation``)."""

    id: uuid.UUID
    name: str
    state: str
    major: int
    matched_on: MatchKind
    meaning_preview: str
    logical_type: str
    classification: str


class GlossaryColumnMatchOut(BaseModel):
    """The terms one column name looks like, best first. ``more`` is true when there were more
    than the ones listed."""

    column: str
    terms: list[GlossaryMatchedTermOut]
    more: bool


class GlossaryBindingSpecOut(BaseModel):
    """What one binding resolves to. ``resolved``: the pinned spec (the newest approved minor of
    the major, or the proposal of a never-approved term you may read proposals of), with the
    term's ``state``. ``outside_chain``: a term you may see outside the contract's folder and the
    folders above it, with its name only. ``not_available``: an unknown term, a term you may not
    see and a major that was never approved, alike, with no other field."""

    term_id: uuid.UUID
    major: int
    status: BindingStatus
    state: str | None
    version: str | None
    name: str | None
    meaning: str | None
    logical_type: str | None
    format: str | None
    classification: str | None
    allowed_values: list[str] | None
    unit: str | None


class GlossaryTermMatchesOut(BaseModel):
    """``columns``: only the columns with at least one match, in the order they were sent.
    ``bindings``: one answer per distinct binding, in the order sent. There is no count."""

    columns: list[GlossaryColumnMatchOut]
    bindings: list[GlossaryBindingSpecOut]


class GlossaryTermListOut(BaseModel):
    """A page of terms. ``letters`` are the first letters ("A" to "Z", "#") among every term you
    may see under the same filters, the letter filter aside. There is no total or count."""

    items: list[GlossaryTermListItemOut]
    next_cursor: str | None
    letters: list[str]


class GlossaryTermVersionListItemOut(GlossaryTermVersionOut):
    """One version in a term's version list. ``decision_reason`` is the rejection reason of a
    rejected version (listed only for callers who may read proposals in the term's folder)."""

    decision_reason: str | None


class GlossaryTermVersionListOut(BaseModel):
    """A page of a term's versions, newest first. There is no total or count."""

    items: list[GlossaryTermVersionListItemOut]
    next_cursor: str | None


class GlossaryHistoryActorOut(BaseModel):
    """Who made the change: a principal type and id."""

    type: str
    id: str


class GlossaryTermHistoryItemOut(BaseModel):
    """One change of a term, from contracts' own audit outbox. Only these fields are shown;
    meaning, examples, synonyms, allowed values and reasons never are. A field the event does
    not carry is null (or empty)."""

    id: uuid.UUID
    occurred_at: datetime
    action: str
    actor: GlossaryHistoryActorOut
    version: str | None
    version_state: str | None
    term_state: str | None
    change_type: str | None
    classification: str | None
    pii: bool | None
    self_approved: bool | None
    classification_lowered: bool | None
    changed_fields: list[str]
    replaced_by_term_id: uuid.UUID | None
    review_by: date | None


class GlossaryTermHistoryOut(BaseModel):
    """A page of a term's changes, newest first. There is no total or count."""

    items: list[GlossaryTermHistoryItemOut]
    next_cursor: str | None


class GlossaryProposalFlagsOut(BaseModel):
    """``own``: you made the proposal. ``classification_lowered``: it lowers the classification
    level or turns PII from yes to no, so only a Global admin may approve it."""

    own: bool
    classification_lowered: bool


class GlossaryReviewQueueItemOut(BaseModel):
    """A proposal waiting for your decision. ``base_version`` is the approved version it changes
    (null for a new term); ``version`` is its provisional number."""

    version_id: uuid.UUID
    term_id: uuid.UUID
    name: str
    version: str
    base_version: str | None
    computed_change: str
    flags: GlossaryProposalFlagsOut
    folder_id: uuid.UUID
    proposed_by: str
    proposed_at: datetime


class GlossaryReviewQueueOut(BaseModel):
    """A page of the proposals you may decide, oldest first. There is no total or count."""

    items: list[GlossaryReviewQueueItemOut]
    next_cursor: str | None


class GlossaryReviewQueueSummaryOut(BaseModel):
    """How many proposals wait for your decision, counted up to 100 and never beyond."""

    pending: int = Field(ge=0, le=queue.PILL_CAP)


class GlossaryProposalDecisionOut(BaseModel):
    """Who approved or rejected the proposal and when, with the rejection reason (null for an
    approval)."""

    by: str
    at: datetime
    reason: str | None


class GlossaryProposalDetailOut(BaseModel):
    """Everything the review page shows, from one access-checked read.

    ``base`` is the approved version the proposal changes (null for a new term), so the page can
    show the difference. ``computed_change`` and ``reason_codes`` are the server's verdict.
    ``near_duplicates`` lists up to 5 terms you can see whose name resembles the proposal's.
    ``decision`` is set once the proposal was approved or rejected (a withdrawn proposal has
    none). ``can_approve`` and ``can_reject`` say what you may do now; ``approve_blocked_reason``
    says why you may not approve: ``own`` (your own proposal; only a Global admin approves their
    own) or ``downgrade`` (it lowers the classification; only a Global admin approves that, and
    you may still reject it). They are hints: approving and rejecting check everything again."""

    proposal: GlossaryTermVersionOut
    base: GlossaryTermVersionOut | None
    folder_id: uuid.UUID
    state: str
    computed_change: str
    reason_codes: list[str]
    flags: GlossaryProposalFlagsOut
    near_duplicates: list[GlossarySimilarItemOut]
    decision: GlossaryProposalDecisionOut | None
    can_approve: bool
    can_reject: bool
    approve_blocked_reason: queue.ApproveBlockedReason | None


class GlossaryOverdueItemOut(BaseModel):
    """An approved term past its review date that you own or steward. ``days_overdue`` counts
    the days since the review date (UTC). ``is_owner``: you answer for it as its owner, yourself
    or through a group. The term stays fully usable while overdue."""

    term_id: uuid.UUID
    name: str
    folder_id: uuid.UUID
    version: str
    owner: GlossaryOwnerOut
    review_by: date
    days_overdue: int = Field(ge=1)
    is_owner: bool
    last_confirmed_at: datetime | None
    last_confirmed_by: str | None


class GlossaryOverdueOut(BaseModel):
    """A page of your overdue terms, most overdue first. There is no total or count."""

    items: list[GlossaryOverdueItemOut]
    next_cursor: str | None


class GlossaryMyProposalItemOut(BaseModel):
    """One of your proposals. ``base_version`` is the approved version it changes (null for a
    new term). ``rejection_reason`` is set on a rejected proposal only. ``withdrawable`` is true
    while the proposal waits for a decision."""

    version_id: uuid.UUID
    term_id: uuid.UUID
    name: str
    version: str
    base_version: str | None
    computed_change: str
    change_type: str
    folder_id: uuid.UUID
    state: str
    term_state: str
    proposed_at: datetime
    decided_by: str | None
    decided_at: datetime | None
    rejection_reason: str | None
    withdrawable: bool


class GlossaryMyProposalsOut(BaseModel):
    """A page of your proposals, newest first. There is no total or count."""

    items: list[GlossaryMyProposalItemOut]
    next_cursor: str | None


GlossaryNoticeOutcome = Literal["approved", "rejected"]


class GlossaryNoticeItemOut(BaseModel):
    """Someone approved or rejected one of your proposals. ``reason`` is the rejection reason
    (null for an approval)."""

    version_id: uuid.UUID
    term_id: uuid.UUID
    name: str
    version: str
    folder_id: uuid.UUID
    outcome: GlossaryNoticeOutcome
    decided_by: str
    decided_at: datetime
    reason: str | None


class GlossaryNoticesOut(BaseModel):
    """A page of the decisions on your proposals from the last 30 days that you have not
    dismissed, newest first. There is no total or count."""

    items: list[GlossaryNoticeItemOut]
    next_cursor: str | None


class GlossaryNoticeDismissOut(BaseModel):
    """The notice is dismissed for you; dismissing it again changes nothing."""

    version_id: uuid.UUID
    dismissed: bool


class GlossaryImportRowErrorOut(BaseModel):
    """One problem of one row of the file. ``row`` counts the terms from 1 in file order (the
    header and blank lines are not counted); ``field`` is the column, or null for the whole row.
    ``problem`` is a fixed text that never repeats a value from the file."""

    row: int
    field: str | None
    problem: str


class GlossaryImportWarningOut(BaseModel):
    """A term you can see that resembles the row's name. A warning never blocks the import."""

    row: int
    similar_term_id: uuid.UUID
    similar_name: str
    folder_id: uuid.UUID


class GlossaryImportOut(BaseModel):
    """The check of an import file and, for a real import, what it created. A dry run writes
    nothing: ``imported`` is 0 and ``import_id`` null. ``ready`` counts the rows without errors.
    Every imported term is a proposal that waits for approval."""

    dry_run: bool
    rows: int
    ready: int
    imported: int
    import_id: uuid.UUID | None
    term_ids: list[uuid.UUID]
    errors: list[GlossaryImportRowErrorOut]
    warnings: list[GlossaryImportWarningOut]


AbbreviationText = Annotated[
    str, StringConstraints(min_length=1, max_length=ABBR_MAX_CHARS, pattern=ABBR_PATTERN)
]
ExpansionText = Annotated[
    str,
    StringConstraints(min_length=1, max_length=EXPANSION_INPUT_MAX_CHARS),
    AfterValidator(normalise_expansion),
]


class GlossaryAbbreviationIn(BaseModel):
    """A short form for the Organization's list: ``abbr`` as it appears in column names
    (lowercase letters and digits, 1 to 12) and the one word it stands for (stored normalised,
    so "Settlements" becomes "settlement")."""

    model_config = ConfigDict(extra="forbid")

    abbr: AbbreviationText
    expansion: ExpansionText

    @model_validator(mode="after")
    def _differs(self) -> GlossaryAbbreviationIn:
        if self.abbr == self.expansion:
            raise ValueError(EXPANSION_SAME_AS_ABBR)
        return self


class GlossaryAbbreviationOut(BaseModel):
    """One short form search and matching expand. A built-in row (``source`` ``builtin``) has no
    id, Organization, author or date and cannot be removed; an Organization row applies to that
    Organization's terms only."""

    id: uuid.UUID | None
    abbr: str
    expansion: str
    source: AbbreviationSource
    organization_id: uuid.UUID | None
    added_by: str | None
    added_at: datetime | None


class GlossaryAbbreviationListOut(BaseModel):
    """One page of abbreviations by short form. No total."""

    items: list[GlossaryAbbreviationOut]
    next_cursor: str | None


def _list_item(hit: TermHit, today: date) -> GlossaryTermListItemOut:
    term = hit.term
    matched = (
        GlossaryTermMatchOut(kind=hit.matched_kind, value=hit.matched_value)
        if hit.matched_kind in ("synonym", "abbreviation") and hit.matched_value is not None
        else None
    )
    return GlossaryTermListItemOut(
        id=term.id,
        name=term.name,
        meaning_preview=hit.meaning_preview,
        logical_type=hit.logical_type,
        format=hit.format,
        classification=hit.classification,
        pii=hit.pii,
        state=term.state,
        review_by=term.review_by,
        overdue=is_overdue(term.review_by, today),
        folder_id=term.folder_id,
        organization_id=term.organization_id,
        matched=matched,
    )


def _version_out(
    term: GlossaryTerm, version: GlossaryTermVersion, visible: Mapping[uuid.UUID, GlossaryTerm]
) -> GlossaryTermVersionOut:
    """One version; ``visible`` holds the related terms the caller may see (``_visible_terms``)."""
    released = version.state in RELEASED_VERSION_STATES
    return GlossaryTermVersionOut(
        id=version.id,
        term_id=version.term_id,
        term_state=term.state,
        version=f"{version.major}.{version.minor}",
        major=version.major,
        minor=version.minor,
        state=version.state,
        name=version.name,
        meaning=version.meaning,
        synonyms=list(version.synonyms),
        examples=list(version.examples),
        logical_type=version.logical_type,
        format=version.format,
        allowed_values=list(version.allowed_values),
        unit=version.unit,
        classification=version.classification,
        pii=version.pii,
        owner=GlossaryOwnerOut(type=version.owner_type, id=version.owner_id),
        related_term_ids=[i for i in version.related_term_ids if i in visible],
        change_type=version.change_type,
        computed_change=version.computed_change,
        reason_codes=list(version.reason_codes),
        content_sha256=version.content_sha256,
        proposed_by=version.proposed_by,
        proposed_at=version.proposed_at,
        decided_by=version.decided_by,
        decided_at=version.decided_at,
        self_approved=version.self_approved,
        classification_lowered=version.classification_lowered,
        stable_url=stable_url(term.id, version.major) if released else None,
    )


def _version_list_item(
    term: GlossaryTerm, version: GlossaryTermVersion, visible: Mapping[uuid.UUID, GlossaryTerm]
) -> GlossaryTermVersionListItemOut:
    return GlossaryTermVersionListItemOut(
        **_version_out(term, version, visible).model_dump(),
        decision_reason=version.decision_reason,
    )


def _history_item(
    entry: history.HistoryEntry, visible: Mapping[uuid.UUID, GlossaryTerm]
) -> GlossaryTermHistoryItemOut:
    numbered = entry.major is not None and entry.minor is not None
    return GlossaryTermHistoryItemOut(
        id=entry.event_id,
        occurred_at=entry.occurred_at,
        action=entry.action,
        actor=GlossaryHistoryActorOut(type=entry.actor_type, id=entry.actor_id),
        version=f"{entry.major}.{entry.minor}" if numbered else None,
        version_state=entry.version_state,
        term_state=entry.term_state,
        change_type=entry.change_type,
        classification=entry.classification,
        pii=entry.pii,
        self_approved=entry.self_approved,
        classification_lowered=entry.classification_lowered,
        changed_fields=list(entry.changed_fields),
        replaced_by_term_id=entry.replaced_by_term_id
        if entry.replaced_by_term_id in visible
        else None,
        review_by=entry.review_by,
    )


def _pending_out(proposal: GlossaryTermVersion | None) -> GlossaryPendingProposalOut | None:
    if proposal is None or proposal.state != "proposed":
        return None
    return GlossaryPendingProposalOut(
        version_id=proposal.id,
        version=f"{proposal.major}.{proposal.minor}",
        proposed_by=proposal.proposed_by,
        proposed_at=proposal.proposed_at,
    )


class _Scopes:
    """The caller's term scopes, asked of identity at most once per request."""

    def __init__(self, request: Request, known: TermScopes | None = None) -> None:
        self._request = request
        self._value = known

    async def __call__(self) -> TermScopes:
        if self._value is None:
            self._value = await load_term_scopes(self._request)
        return self._value


async def _visible_terms(
    session: AsyncSession, term_ids: Iterable[uuid.UUID], scopes: _Scopes
) -> dict[uuid.UUID, GlossaryTerm]:
    """The terms among ``term_ids`` the caller may see (identity is asked only if there are any).

    Every serializer of a term id that points at another term goes through here, so a hidden term
    is never named.
    """
    wanted = list(dict.fromkeys(term_ids))
    if not wanted:
        return {}
    visible = await visible_related_terms(session, wanted, await scopes())
    return {term.id: term for term in visible}


def _related_ids(*versions: GlossaryTermVersion | None) -> list[uuid.UUID]:
    return [i for version in versions if version is not None for i in version.related_term_ids]


async def _term_answer(
    session: AsyncSession,
    scopes: _Scopes,
    term: GlossaryTerm,
    current: GlossaryTermVersion | None,
    proposal: GlossaryTermVersion | None,
    *,
    head: GlossaryTermVersion | None = None,
) -> GlossaryTermOut:
    """The term answer with its related terms; ``head`` defaults to the approved version, else
    the proposal."""
    shown = head if head is not None else (current if current is not None else proposal)
    visible = await _visible_terms(session, _related_ids(current, proposal, shown), scopes)
    return _term_out(term, current, proposal, shown, visible)


def _term_out(
    term: GlossaryTerm,
    current: GlossaryTermVersion | None,
    proposal: GlossaryTermVersion | None,
    head: GlossaryTermVersion | None,
    visible: Mapping[uuid.UUID, GlossaryTerm],
) -> GlossaryTermOut:
    related = [visible[i] for i in _related_ids(head) if i in visible]
    return GlossaryTermOut(
        id=term.id,
        folder_id=term.folder_id,
        organization_id=term.organization_id,
        name=term.name,
        state=term.state,
        review_by=term.review_by,
        stable_url=stable_url(term.id, current.major) if current is not None else None,
        current_version=_version_out(term, current, visible) if current is not None else None,
        proposal=_version_out(term, proposal, visible) if proposal is not None else None,
        pending_proposal=_pending_out(proposal),
        related=[GlossaryRelatedTermOut(id=t.id, name=t.name, state=t.state) for t in related],
        last_confirmed_at=term.last_confirmed_at,
        last_confirmed_by=term.last_confirmed_by,
        created_by=term.created_by,
        created_at=term.created_at,
        updated_by=term.updated_by,
        updated_at=term.updated_at,
    )


def _archived() -> ProblemError:
    return ProblemError(
        409, "folder-archived", "Conflict", "The folder is archived; its subtree is read-only."
    )


def _content(body: GlossaryTermProposalIn, owner: PrincipalRef) -> TermContent:
    return TermContent(
        name=body.name,
        meaning=body.meaning,
        logical_type=body.logical_type,
        classification=body.classification,
        pii=body.pii,
        owner_type=owner.type,
        owner_id=owner.id,
        format=body.format,
        unit=body.unit,
        synonyms=tuple(body.synonyms),
        examples=tuple(body.examples),
        allowed_values=tuple(body.allowed_values),
        related_term_ids=tuple(body.related_term_ids),
    )


async def _path_folder_id(folder_id: uuid.UUID) -> uuid.UUID:
    return folder_id


# --- route target resolvers ---------------------------------------------------------------------


async def term_folder(
    term_id: uuid.UUID,
    request: Request,
    session: Annotated[AsyncSession, Depends(read_session)],
    _principal: Annotated[Principal, Depends(authenticate)],
) -> uuid.UUID:
    """Route target resolver: the folder that holds the term.

    An unknown term and one the caller may not see are the same 404, answered before the policy
    asks for the write permission, so its 403 never confirms a hidden id.
    """
    term, _ = await _visible_term(request, session, term_id)
    return term.folder_id


async def proposal_folder(
    version_id: uuid.UUID,
    request: Request,
    session: Annotated[AsyncSession, Depends(read_session)],
    _principal: Annotated[Principal, Depends(authenticate)],
) -> uuid.UUID:
    """Route target resolver: the folder of the term a version belongs to.

    As :func:`term_folder`; a version that was never released also needs ``glossary:read``.
    """
    row = (
        await session.execute(
            select(GlossaryTerm, GlossaryTermVersion.state)
            .join(GlossaryTermVersion, GlossaryTermVersion.term_id == GlossaryTerm.id)
            .where(GlossaryTermVersion.id == version_id)
        )
    ).one_or_none()
    if row is None:
        raise not_found()
    term, version_state = row
    scopes = await load_term_scopes(request)
    if version_state not in RELEASED_VERSION_STATES and not can_read_proposals(term, scopes):
        raise await recorded_refusal(request, READ, term.folder_id)
    if not is_term_visible(term, scopes):
        raise await recorded_refusal(request, decisive_permission(term), term.folder_id)
    return term.folder_id


@router.post(
    "/folders/{folder_id}/terms",
    summary="Propose a glossary term",
    status_code=201,
    response_model=GlossaryTermOut,
    dependencies=[require("glossary:propose", target=_path_folder_id)],
    responses={
        404: {"description": "Folder not found, or not visible to the caller"},
        409: {
            "description": "Folder is archived, or an approved term you can see in the same "
            "folder chain already uses the name or a synonym"
        },
        422: {
            "description": "A field is missing or invalid, or the owner is not a known user or "
            "group"
        },
    },
)
async def propose_glossary_term(
    folder_id: uuid.UUID,
    body: GlossaryTermProposalIn,
    request: Request,
    response: Response,
    uow: UnitOfWorkDep,
) -> GlossaryTermOut:
    """Propose a new term in a folder of any kind; a Data Steward or Global admin approves it."""
    facts = current_decision(request).folder
    if facts is None:
        raise not_found()
    if facts.archived:
        raise _archived()
    principal = request.state.principal
    owner = PrincipalRef(type=body.owner.type, id=body.owner.id)
    await check_owner(request.app.state.authorizer_factory(request), principal, owner)
    content = _content(body, owner)
    scopes = _Scopes(request)
    await check_related_terms(uow.session, body.related_term_ids, term_id=None, load_scopes=scopes)
    await refuse_visible_name_conflict(
        uow.session,
        folder_id=facts.id,
        ancestor_ids=facts.ancestor_ids,
        content=content,
        exclude_term_id=None,
        load_scopes=scopes,
    )
    term, version = await propose_term(uow, facts, content, actor_id=uow.actor.id)
    # Commit before answering: the client only sees 201 once the rows and the event are durable.
    await uow.commit()
    response.headers["Location"] = f"/api/v1/glossary/terms/{term.id}"
    return await _term_answer(uow.session, scopes, term, None, version)


@router.post(
    "/proposals/{version_id}/approve",
    summary="Approve a glossary term proposal",
    response_model=GlossaryTermOut,
    dependencies=[require("glossary:approve", target=proposal_folder)],
    responses={
        403: {
            "description": "Not a data steward here, an access token instead of a sign-in, the "
            "caller's own proposal, or a lower classification without Global admin rights"
        },
        404: {"description": "Proposal not found, or not visible to the caller"},
        409: {
            "description": "The proposal was already decided, the folder is archived, or an "
            "approved term in the same folder chain already uses the name or a synonym"
        },
        422: {
            "description": "The review date is in the past, or the change type is lower than "
            "the change needs"
        },
        503: {"description": "Authorization is temporarily unavailable"},
    },
)
async def approve_glossary_proposal(
    version_id: uuid.UUID,
    request: Request,
    uow: UnitOfWorkDep,
    body: GlossaryApproveIn | None = None,
) -> GlossaryTermOut:
    """Approve a pending proposal: the first approval makes the term version 1.0, a change gets
    the next minor or major number."""
    decision = current_decision(request)
    if decision.folder is not None and decision.folder.archived:
        raise _archived()
    try:
        term, version = await approve_proposal(
            uow,
            version_id,
            actor_id=uow.actor.id,
            may_approve_own="glossary:approve-own" in decision.permissions,
            may_approve_downgrade="glossary:approve-downgrade" in decision.permissions,
            change_type=body.change_type if body is not None else None,
            review_by=body.review_by if body is not None else None,
            today=utc_today(),
        )
    except NameTakenError as taken:
        # Release the term and key locks before asking identity what the approver may see.
        await uow.session.rollback()
        scopes = await load_term_scopes(request)
        raise name_taken(first_visible(taken.conflicts, scopes)) from None
    await uow.commit()
    return await _term_answer(uow.session, _Scopes(request), term, version, None)


@router.post(
    "/proposals/{version_id}/reject",
    summary="Reject a glossary term proposal",
    response_model=GlossaryTermOut,
    dependencies=[require("glossary:approve", target=proposal_folder)],
    responses={
        403: {
            "description": "Not a data steward here, an access token instead of a sign-in, or "
            "the caller's own proposal"
        },
        404: {"description": "Proposal not found, or not visible to the caller"},
        409: {"description": "The proposal was already decided, or the folder is archived"},
        422: {"description": "The reason is missing, empty or longer than 1000 characters"},
    },
)
async def reject_glossary_proposal(
    version_id: uuid.UUID,
    body: GlossaryRejectIn,
    request: Request,
    uow: UnitOfWorkDep,
) -> GlossaryTermOut:
    """Reject a pending proposal with a reason the proposer sees. A never-approved term becomes
    rejected and can be proposed again; an approved term keeps its approved version."""
    decision = current_decision(request)
    if decision.folder is not None and decision.folder.archived:
        raise _archived()
    term, _ = await reject_proposal(
        uow,
        version_id,
        actor_id=uow.actor.id,
        may_decide_own="glossary:approve-own" in decision.permissions,
        reason=body.reason,
    )
    current = await load_version(uow.session, term.current_version_id)
    await uow.commit()
    return await _term_answer(uow.session, _Scopes(request), term, current, None)


@router.post(
    "/proposals/{version_id}/withdraw",
    summary="Withdraw your own glossary term proposal",
    response_model=GlossaryTermOut,
    dependencies=[require("glossary:propose", target=proposal_folder)],
    responses={
        403: {
            "description": "The caller may read the folder but not propose there, or the "
            "proposal is someone else's"
        },
        404: {"description": "Proposal not found, or not visible to the caller"},
        409: {"description": "The proposal was already decided, or the folder is archived"},
    },
)
async def withdraw_glossary_proposal(
    version_id: uuid.UUID,
    request: Request,
    uow: UnitOfWorkDep,
) -> GlossaryTermOut:
    """Take back your own pending proposal (a new term or a change). A never-approved term
    becomes withdrawn and can be proposed again; a change frees the term for a new proposal."""
    decision = current_decision(request)
    if decision.folder is not None and decision.folder.archived:
        raise _archived()
    term, _ = await withdraw_proposal(uow, version_id, actor_id=uow.actor.id)
    current = await load_version(uow.session, term.current_version_id)
    await uow.commit()
    return await _term_answer(uow.session, _Scopes(request), term, current, None)


@router.post(
    "/terms/{term_id}/deprecate",
    summary="Deprecate a glossary term",
    response_model=GlossaryTermOut,
    dependencies=[require("glossary:deprecate", target=term_folder)],
    responses={
        403: {"description": "The caller may read the term's folder but not deprecate there"},
        404: {"description": "Term not found, or not visible to the caller"},
        409: {
            "description": "The term is not approved or has an open proposal, or the folder is "
            "archived"
        },
        422: {"description": "The successor is not another approved term you can see"},
        503: {"description": "Authorization is temporarily unavailable"},
    },
)
async def deprecate_glossary_term(
    term_id: uuid.UUID,
    request: Request,
    uow: UnitOfWorkDep,
    body: GlossaryDeprecateIn | None = None,
) -> GlossaryTermOut:
    """Deprecate an approved term for good, optionally naming its successor. It keeps answering
    at its address, frees its name and synonyms, and is never deleted. Deprecating a deprecated
    term changes nothing."""
    decision = current_decision(request)
    if decision.folder is not None and decision.folder.archived:
        raise _archived()
    replaced_by = body.replaced_by_term_id if body is not None else None
    # The caller's scopes are read before any lock, so no identity call happens under it.
    scopes = await load_term_scopes(request) if replaced_by is not None else None
    term, changed = await deprecate_term(
        uow,
        term_id,
        actor_id=uow.actor.id,
        replaced_by=replaced_by,
        is_visible=lambda successor: scopes is not None and is_term_visible(successor, scopes),
    )
    current = await load_version(uow.session, term.current_version_id)
    if changed:
        await uow.commit()
    return await _term_answer(uow.session, _Scopes(request, scopes), term, current, None)


_CHANGE_RESPONSES: dict[int | str, dict[str, object]] = {
    403: {"description": "The caller may read the term's folder but not propose there"},
    404: {"description": "Term not found, or not visible to the caller"},
    409: {
        "description": "The term already has an open proposal, is deprecated or is not approved, "
        "or the folder is archived"
    },
    422: {"description": "A field is missing or invalid, or the content changes nothing"},
}


@router.post(
    "/terms/{term_id}/proposals",
    summary="Propose a change to a glossary term, or propose it again",
    status_code=201,
    response_model=GlossaryTermOut,
    dependencies=[require("glossary:propose", target=term_folder)],
    responses={
        **_CHANGE_RESPONSES,
        409: {
            "description": "The term already has an open proposal, is deprecated or is not "
            "approved, the folder is archived, or an approved term you can see in the same "
            "folder chain already uses the name or a synonym"
        },
        422: {
            "description": "A field is missing or invalid, the content changes nothing, or the "
            "owner is not a known user or group"
        },
        503: {"description": "Authorization is temporarily unavailable"},
    },
)
async def propose_glossary_change(
    term_id: uuid.UUID,
    body: GlossaryTermChangeIn,
    request: Request,
    response: Response,
    uow: UnitOfWorkDep,
) -> GlossaryTermOut:
    """Propose a new version of an approved term; the server classifies it minor or breaking. A
    rejected or withdrawn term that was never approved is proposed again here, as a new term."""
    facts = current_decision(request).folder
    if facts is None:
        raise not_found()
    if facts.archived:
        raise _archived()
    principal = request.state.principal
    owner = PrincipalRef(type=body.owner.type, id=body.owner.id)
    await check_owner(request.app.state.authorizer_factory(request), principal, owner)
    content = _content(body, owner)
    # The term's state answers first; then a rename or a new synonym is checked like a new name
    # (the term never conflicts with itself). Both run before the term lock.
    await precheck_change(uow.session, term_id, content)
    scopes = _Scopes(request)
    await check_related_terms(
        uow.session, body.related_term_ids, term_id=term_id, load_scopes=scopes
    )
    await refuse_visible_name_conflict(
        uow.session,
        folder_id=facts.id,
        ancestor_ids=facts.ancestor_ids,
        content=content,
        exclude_term_id=term_id,
        load_scopes=scopes,
    )
    # The scopes are read before the term lock, so no identity call happens under it.
    viewer = await scopes()
    term, current, version = await propose_change(
        uow,
        term_id,
        content,
        actor_id=uow.actor.id,
        is_visible=lambda related: is_term_visible(related, viewer),
    )
    await uow.commit()
    response.headers["Location"] = f"/api/v1/glossary/terms/{term.id}"
    return await _term_answer(uow.session, scopes, term, current, version)


@router.post(
    "/terms/{term_id}/change-check",
    summary="Check how the server would classify a glossary term change",
    response_model=GlossaryChangeCheckOut,
    dependencies=[require("glossary:propose", target=term_folder)],
    responses=_CHANGE_RESPONSES,
)
async def check_glossary_change(
    term_id: uuid.UUID,
    body: GlossaryTermChangeIn,
    request: Request,
    session: Annotated[AsyncSession, Depends(read_session)],
) -> GlossaryChangeCheckOut:
    """The change type, reasons and provisional version a change proposal would get. Writes
    nothing and does not check the owner."""
    facts = current_decision(request).folder
    if facts is not None and facts.archived:
        raise _archived()
    term = (
        await session.execute(select(GlossaryTerm).where(GlossaryTerm.id == term_id))
    ).scalar_one_or_none()
    if term is None:
        raise not_found()
    owner = PrincipalRef(type=body.owner.type, id=body.owner.id)
    viewer = await load_term_scopes(request)
    content = await keep_hidden_related(
        session, term, _content(body, owner), lambda related: is_term_visible(related, viewer)
    )
    plan = await plan_change(session, term, content)
    return GlossaryChangeCheckOut(
        change=plan.classification.change,
        reason_codes=list(plan.classification.reason_codes),
        classification_lowered=plan.classification.lowered,
        provisional_version=plan.version,
    )


async def _visible_term(
    request: Request, session: AsyncSession, term_id: uuid.UUID
) -> tuple[GlossaryTerm, TermScopes]:
    """The term if the caller may see it, with the caller's scopes.

    An unknown id is the 404; a hidden term is the same 404 once identity recorded the refusal.
    """
    term = (
        await session.execute(select(GlossaryTerm).where(GlossaryTerm.id == term_id))
    ).scalar_one_or_none()
    if term is None:
        raise not_found()
    scopes = await load_term_scopes(request)
    if not is_term_visible(term, scopes):
        raise await recorded_refusal(request, decisive_permission(term), term.folder_id)
    return term, scopes


@router.get(
    "/terms",
    summary="List and search the glossary terms you can see",
    response_model=GlossaryTermListOut,
    dependencies=[require("glossary:list")],
    responses={
        422: {"description": "Invalid query, filter, limit or cursor"},
        503: {"description": "Authorization is temporarily unavailable"},
    },
)
async def list_glossary_terms(
    request: Request,
    session: Annotated[AsyncSession, Depends(read_session)],
    q: Annotated[
        str | None,
        Query(max_length=MAX_Q_LENGTH, description="Name, synonym, abbreviation or meaning"),
    ] = None,
    letter: Annotated[
        str | None, Query(pattern="^[A-Z#]$", description="First letter, or # for any other")
    ] = None,
    state: GlossaryStateFilter = "approved",
    classification: GlossaryClassification | None = None,
    pii: bool | None = None,
    folder_id: uuid.UUID | None = None,
    owner_type: GlossaryOwnerType | None = None,
    owner_id: Annotated[str | None, Query(min_length=1, max_length=OWNER_ID_MAX_CHARS)] = None,
    limit: Annotated[int, Query(ge=1, le=MAX_LIMIT)] = DEFAULT_LIMIT,
    cursor: Annotated[str | None, Query()] = None,
) -> GlossaryTermListOut:
    """The terms you may see, by name, or by relevance when ``q`` is set, in keyset pages."""
    if (owner_type is None) != (owner_id is None):
        missing = "/query/owner_id" if owner_id is None else "/query/owner_type"
        raise ProblemError(
            422,
            "validation-error",
            "Unprocessable Content",
            "The request failed validation.",
            errors=[{"pointer": missing, "detail": "owner_type and owner_id go together"}],
        )
    filters = TermFilters(
        q=q,
        letter=letter,
        state=state,
        classification=classification,
        pii=pii,
        folder_id=folder_id,
        owner_type=owner_type,
        owner_id=owner_id,
        limit=limit,
        cursor=cursor,
    )
    scopes = await load_term_scopes(request)
    page = await search_terms(session, scopes, filters)
    today = utc_today()
    return GlossaryTermListOut(
        items=[_list_item(hit, today) for hit in page.items],
        next_cursor=page.next_cursor,
        letters=page.letters,
    )


@router.get(
    "/similar",
    summary="Find glossary terms similar to a name",
    response_model=GlossarySimilarOut,
    dependencies=[require("glossary:list")],
    responses={
        404: {"description": "Folder not found, or not visible to the caller"},
        422: {"description": "The name is missing or longer than 120 characters"},
        503: {"description": "Authorization is temporarily unavailable"},
    },
)
async def similar_glossary_terms(
    request: Request,
    session: Annotated[AsyncSession, Depends(read_session)],
    name: Annotated[str, Query(min_length=1, max_length=TERM_NAME_MAX_CHARS)],
    folder_id: uuid.UUID,
    exclude_term_id: uuid.UUID | None = None,
) -> GlossarySimilarOut:
    """Terms you may see in the folder, the folders above it and the folders below it whose name
    or a synonym equals or resembles ``name``: the warning of the term form and the review page.
    A name under 3 characters gets an empty list. ``exclude_term_id`` leaves out the term being
    edited."""
    authorizer = request.app.state.authorizer_factory(request)
    try:
        # The folder must be one whose terms the caller reads; identity records a refusal.
        decision = await authorizer.check(request.state.principal, READ_APPROVED, folder_id)
    except AuthorizerUnavailable as exc:
        raise unavailable() from exc
    facts = decision.folder
    if decision.outcome is not Outcome.ALLOW or facts is None:
        raise not_found()
    scopes = await load_term_scopes(request)
    found = await similar_terms(
        session, scopes, name, facts.id, facts.ancestor_ids, exclude_term_id=exclude_term_id
    )
    return GlossarySimilarOut(items=[_similar_item(hit) for hit in found])


@router.post(
    "/term-matches",
    summary="Find glossary terms that match column names",
    response_model=GlossaryTermMatchesOut,
    dependencies=[require("glossary:list")],
    responses={
        404: {"description": "Folder not found, or not visible to the caller"},
        422: {
            "description": "Too many column names or bindings, a name that is empty, too long "
            "or not plain text, or a major outside 1 to 999999"
        },
        503: {"description": "Authorization is temporarily unavailable"},
    },
)
async def glossary_term_matches(
    body: GlossaryTermMatchesIn,
    request: Request,
    session: Annotated[AsyncSession, Depends(read_session)],
) -> GlossaryTermMatchesOut:
    """The terms each column name looks like: an approved or proposed term you may see, in the
    folder or a folder above it, whose name, synonym or abbreviation spelling has the same
    normalised key as the column name. Exact keys only, never a near spelling. For each binding,
    the spec its URL pins, ``outside_chain`` or ``not_available``. Writes nothing."""
    authorizer = request.app.state.authorizer_factory(request)
    try:
        # The folder must be one whose terms the caller reads; identity records a refusal.
        decision = await authorizer.check(request.state.principal, READ_APPROVED, body.folder_id)
    except AuthorizerUnavailable as exc:
        raise unavailable() from exc
    facts = decision.folder
    if decision.outcome is not Outcome.ALLOW or facts is None:
        raise not_found()
    # The contract folder and the folders above it: never a sibling or a folder below.
    chain = [*facts.ancestor_ids, facts.id]
    scopes = await load_term_scopes(request)
    found = await column_matches(session, scopes, chain, body.columns)
    refs = [BindingRef(term_id=ref.term_id, major=ref.major) for ref in body.bindings]
    specs = await resolve_binding_specs(session, scopes, chain, refs)
    return GlossaryTermMatchesOut(
        columns=[_column_match_out(match) for match in found],
        bindings=[_binding_spec_out(spec) for spec in specs],
    )


def _binding_spec_out(spec: BindingSpec) -> GlossaryBindingSpecOut:
    return GlossaryBindingSpecOut(
        term_id=spec.term_id,
        major=spec.major,
        status=spec.status,
        state=spec.state,
        version=spec.version,
        name=spec.name,
        meaning=spec.meaning,
        logical_type=spec.logical_type,
        format=spec.format,
        classification=spec.classification,
        allowed_values=None if spec.allowed_values is None else list(spec.allowed_values),
        unit=spec.unit,
    )


def _column_match_out(match: ColumnMatch) -> GlossaryColumnMatchOut:
    return GlossaryColumnMatchOut(
        column=match.column,
        terms=[
            GlossaryMatchedTermOut(
                id=term.term_id,
                name=term.name,
                state=term.state,
                major=term.major,
                matched_on=term.matched_on,
                meaning_preview=term.meaning_preview,
                logical_type=term.logical_type,
                classification=term.classification,
            )
            for term in match.terms
        ],
        more=match.more,
    )


def _queue_item(item: queue.QueueItem) -> GlossaryReviewQueueItemOut:
    version = item.version
    return GlossaryReviewQueueItemOut(
        version_id=version.id,
        term_id=version.term_id,
        name=version.name,
        version=f"{version.major}.{version.minor}",
        base_version=item.base_version,
        computed_change=version.computed_change,
        flags=GlossaryProposalFlagsOut(
            own=item.own, classification_lowered=version.classification_lowered
        ),
        folder_id=item.folder_id,
        proposed_by=version.proposed_by,
        proposed_at=version.proposed_at,
    )


@router.get(
    "/review-queue",
    summary="List the glossary proposals you may decide",
    response_model=GlossaryReviewQueueOut,
    dependencies=[require("glossary:list")],
    responses={
        422: {"description": "Invalid limit or cursor"},
        503: {"description": "Authorization is temporarily unavailable"},
    },
)
async def list_glossary_review_queue(
    request: Request,
    session: Annotated[AsyncSession, Depends(read_session)],
    limit: Annotated[int, Query(ge=1, le=queue.MAX_LIMIT)] = queue.DEFAULT_LIMIT,
    cursor: Annotated[str | None, Query(max_length=queue.MAX_CURSOR_CHARS)] = None,
) -> GlossaryReviewQueueOut:
    """Pending proposals in the folders where you may approve, oldest first. Your own proposals
    appear only where you may approve them too (a Global admin), flagged ``own``. A proposal
    that lowers the classification appears flagged, even where only a Global admin may approve
    it, because you may still reject it."""
    if cursor is not None:
        queue.decode_queue_cursor(cursor)  # a bad cursor is a 422 before identity is asked
    scopes = await queue.load_approve_scopes(request)
    page = await queue.review_queue(
        session, scopes, request.state.principal.id, limit=limit, cursor=cursor
    )
    return GlossaryReviewQueueOut(
        items=[_queue_item(item) for item in page.items], next_cursor=page.next_cursor
    )


@router.get(
    "/review-queue/summary",
    summary="Count the glossary proposals you may decide, up to 100",
    response_model=GlossaryReviewQueueSummaryOut,
    dependencies=[require("glossary:list")],
    responses={503: {"description": "Authorization is temporarily unavailable"}},
)
async def glossary_review_queue_summary(
    request: Request,
    session: Annotated[AsyncSession, Depends(read_session)],
) -> GlossaryReviewQueueSummaryOut:
    """The number of proposals in your review queue, at most 100: the count behind the
    navigation badge. It counts only proposals you may decide."""
    scopes = await queue.load_approve_scopes(request)
    pending = await queue.queue_summary(session, scopes, request.state.principal.id)
    return GlossaryReviewQueueSummaryOut(pending=pending)


def _similar_item(hit: NearDuplicate) -> GlossarySimilarItemOut:
    return GlossarySimilarItemOut(
        id=hit.term_id,
        name=hit.name,
        folder_id=hit.folder_id,
        state=hit.state,
        reason=hit.reason,
        blocking=hit.blocking,
    )


def _decision_out(version: GlossaryTermVersion) -> GlossaryProposalDecisionOut | None:
    if version.decided_by is None or version.decided_at is None:
        return None
    return GlossaryProposalDecisionOut(
        by=version.decided_by, at=version.decided_at, reason=version.decision_reason
    )


@router.get(
    "/proposals/{version_id}",
    summary="Get a glossary proposal for review",
    response_model=GlossaryProposalDetailOut,
    dependencies=[require("glossary:list")],
    responses={
        404: {"description": "Proposal not found, or the caller may not read proposals there"},
        503: {"description": "Authorization is temporarily unavailable"},
    },
)
async def get_glossary_proposal(
    version_id: uuid.UUID,
    request: Request,
    session: Annotated[AsyncSession, Depends(read_session)],
) -> GlossaryProposalDetailOut:
    """A proposal with the version it changes, the server's verdict, the flags, similar terms
    you can see, the decision once made, and whether you may approve or reject it. You need to
    be allowed to read proposals in the term's folder: editors, admins and Data Stewards there."""
    term, version, base = await queue.proposal_detail(session, version_id)
    principal = request.state.principal
    authorizer = request.app.state.authorizer_factory(request)
    try:
        # Identity records a refusal itself; the permissions held there decide the hints.
        decision = await authorizer.check(principal, READ, term.folder_id)
    except AuthorizerUnavailable as exc:
        raise unavailable() from exc
    if decision.outcome is not Outcome.ALLOW:
        raise not_found()
    scopes = await load_term_scopes(request)
    similar = await similar_terms(
        session, scopes, version.name, term.folder_id, term.ancestor_ids, exclude_term_id=term.id
    )
    allowed = queue.capabilities(version, principal.id, decision.permissions)
    visible = await _visible_terms(session, _related_ids(version, base), _Scopes(request, scopes))
    return GlossaryProposalDetailOut(
        proposal=_version_out(term, version, visible),
        base=_version_out(term, base, visible) if base is not None else None,
        folder_id=term.folder_id,
        state=version.state,
        computed_change=version.computed_change,
        reason_codes=list(version.reason_codes),
        flags=GlossaryProposalFlagsOut(
            own=version.proposed_by == principal.id,
            classification_lowered=version.classification_lowered,
        ),
        near_duplicates=[_similar_item(hit) for hit in similar],
        decision=_decision_out(version),
        can_approve=allowed.can_approve,
        can_reject=allowed.can_reject,
        approve_blocked_reason=allowed.approve_blocked_reason,
    )


_READ_RESPONSES: dict[int | str, dict[str, object]] = {
    404: {"description": "Term not found, or not visible to the caller"},
    503: {"description": "Authorization is temporarily unavailable"},
}


@router.get(
    "/terms/{term_id}",
    summary="Get a glossary term",
    response_model=GlossaryTermOut,
    dependencies=[require("glossary:list")],
    responses=_READ_RESPONSES,
)
async def get_glossary_term(
    term_id: uuid.UUID,
    request: Request,
    session: Annotated[AsyncSession, Depends(read_session)],
) -> GlossaryTermOut:
    """Read a term you may see: its approved version, the related terms you may see and, where
    you may read proposals, its pending proposal."""
    term, scopes = await _visible_term(request, session, term_id)
    current = await load_version(session, term.current_version_id)
    reads_proposals = can_read_proposals(term, scopes)
    latest = await load_version(session, term.latest_version_id) if reads_proposals else None
    proposal = latest if latest is not None and latest.state == "proposed" else None
    head = current if current is not None else latest
    return await _term_answer(session, _Scopes(request, scopes), term, current, proposal, head=head)


@router.get(
    "/terms/{term_id}/versions",
    summary="List the versions of a glossary term",
    response_model=GlossaryTermVersionListOut,
    dependencies=[require("glossary:list")],
    responses={
        404: {"description": "Term not found, or not visible to the caller"},
        422: {"description": "Invalid limit or cursor"},
        503: {"description": "Authorization is temporarily unavailable"},
    },
)
async def list_glossary_term_versions(
    term_id: uuid.UUID,
    request: Request,
    session: Annotated[AsyncSession, Depends(read_session)],
    limit: Annotated[int, Query(ge=1, le=history.MAX_LIMIT)] = history.DEFAULT_LIMIT,
    cursor: Annotated[str | None, Query(max_length=history.MAX_CURSOR_CHARS)] = None,
) -> GlossaryTermVersionListOut:
    """The versions of a term you may see, newest first: the approved and superseded ones, and,
    where you may read proposals, the proposed, rejected and withdrawn ones with the rejection
    reason."""
    term, scopes = await _visible_term(request, session, term_id)
    page = await history.term_versions(
        session,
        term.id,
        include_unreleased=can_read_proposals(term, scopes),
        limit=limit,
        cursor=cursor,
    )
    visible = await _visible_terms(session, _related_ids(*page.items), _Scopes(request, scopes))
    return GlossaryTermVersionListOut(
        items=[_version_list_item(term, version, visible) for version in page.items],
        next_cursor=page.next_cursor,
    )


@router.get(
    "/terms/{term_id}/history",
    summary="List the changes of a glossary term",
    response_model=GlossaryTermHistoryOut,
    dependencies=[require("glossary:list")],
    responses={
        404: {"description": "Term not found, or the caller may not read its proposals"},
        422: {"description": "Invalid limit or cursor"},
        503: {"description": "Authorization is temporarily unavailable"},
    },
)
async def list_glossary_term_history(
    term_id: uuid.UUID,
    request: Request,
    session: Annotated[AsyncSession, Depends(read_session)],
    limit: Annotated[int, Query(ge=1, le=history.MAX_LIMIT)] = history.DEFAULT_LIMIT,
    cursor: Annotated[str | None, Query(max_length=history.MAX_CURSOR_CHARS)] = None,
) -> GlossaryTermHistoryOut:
    """Who changed the term and when, newest first, for callers who may read proposals in the
    term's folder: the action, the version, the change type, the flags and the names of the
    changed fields. Never the meaning, examples, synonyms, allowed values or reasons."""
    term = (
        await session.execute(select(GlossaryTerm).where(GlossaryTerm.id == term_id))
    ).scalar_one_or_none()
    if term is None:
        raise not_found()
    scopes = await load_term_scopes(request)
    if not can_read_proposals(term, scopes):
        raise await recorded_refusal(request, READ, term.folder_id)
    page = await history.term_history(session, term.id, limit=limit, cursor=cursor)
    successors = [e.replaced_by_term_id for e in page.items if e.replaced_by_term_id is not None]
    visible = await _visible_terms(session, successors, _Scopes(request, scopes))
    return GlossaryTermHistoryOut(
        items=[_history_item(entry, visible) for entry in page.items],
        next_cursor=page.next_cursor,
    )


@router.get(
    "/terms/{term_id}/versions/{ref}",
    summary="Get a glossary term version",
    response_model=GlossaryTermVersionOut,
    dependencies=[require("glossary:list")],
    responses={
        404: {"description": "Term or version not found, or not visible to the caller"},
        503: {"description": "Authorization is temporarily unavailable"},
    },
)
async def get_glossary_term_version(
    term_id: uuid.UUID,
    ref: VersionRef,
    request: Request,
    session: Annotated[AsyncSession, Depends(read_session)],
) -> GlossaryTermVersionOut:
    """Read an approved term version by ``<major>`` (its newest minor) or ``<major>.<minor>``."""
    term, scopes = await _visible_term(request, session, term_id)
    version = await resolve_version_ref(session, term.id, ref)
    if version is None:
        raise not_found()
    visible = await _visible_terms(session, _related_ids(version), _Scopes(request, scopes))
    return _version_out(term, version, visible)


# ---- the caller's own lists -----------------------------------------------------------------


async def _grantees(request: Request) -> frozenset[tuple[str, str]]:
    """Every identity the caller answers to (itself and its groups); any doubt is 503."""
    authorizer = request.app.state.authorizer_factory(request)
    if not isinstance(authorizer, GranteeAuthorizer):
        raise unavailable()
    try:
        return await authorizer.grantees(request.state.principal)
    except AuthorizerUnavailable as exc:
        raise unavailable() from exc


def _confirm_refused() -> ProblemError:
    return ProblemError(
        403,
        "forbidden",
        "Forbidden",
        "Only the term's owner, a data steward of its folder or a Global admin may confirm it.",
    )


@router.post(
    "/terms/{term_id}/confirm",
    summary="Confirm a glossary term is still valid",
    response_model=GlossaryTermOut,
    dependencies=[require("glossary:write")],
    responses={
        403: {
            "description": "A read-only token, or the caller sees the term but is not its "
            "owner, a data steward of its folder or a Global admin"
        },
        404: {"description": "Term not found, or not visible to the caller"},
        409: {"description": "The term is not approved"},
        422: {"description": "The review date is not a date, or it is in the past"},
        503: {"description": "Authorization is temporarily unavailable"},
    },
)
async def confirm_glossary_term(
    term_id: uuid.UUID,
    request: Request,
    uow: UnitOfWorkDep,
    body: GlossaryConfirmIn | None = None,
) -> GlossaryTermOut:
    """Confirm an approved term is still valid: its review date moves to the date you choose,
    or 12 months from today, without a new version. The term's owner (the user, or a member of
    the owner group), a data steward of its folder or a Global admin may confirm it."""
    session = uow.session
    term = (
        await session.execute(select(GlossaryTerm).where(GlossaryTerm.id == term_id))
    ).scalar_one_or_none()
    if term is None:
        raise not_found()
    scopes = await load_term_scopes(request)
    if not is_term_visible(term, scopes):
        raise await recorded_refusal(request, decisive_permission(term), term.folder_id)
    if term.state != "approved":
        raise term_not_approved()
    current = await load_version(session, term.current_version_id)
    # Authority is data: the owner match first (no denial recorded for an owner), then the
    # approve permission at the term's folder, asked fresh. Both run before the term lock.
    owns = current is not None and personal.is_owner(current, await _grantees(request))
    if not owns:
        authorizer = request.app.state.authorizer_factory(request)
        try:
            decision = await authorizer.check(
                request.state.principal, queue.APPROVE, term.folder_id, fresh=True
            )
        except AuthorizerUnavailable as exc:
            raise unavailable() from exc
        if decision.outcome is not Outcome.ALLOW:
            raise _confirm_refused()
    confirmed = await confirm_review(
        uow,
        term_id,
        actor_id=uow.actor.id,
        review_by=body.review_by if body is not None else None,
        today=utc_today(),
        owned_version_id=term.current_version_id if owns else None,
    )
    # The version as it is under the lock: an approval may have replaced the one read above.
    current = await load_version(session, confirmed.current_version_id)
    await uow.commit()
    return await _term_answer(uow.session, _Scopes(request, scopes), confirmed, current, None)


@router.get(
    "/overdue",
    summary="List the glossary terms you own or steward that are overdue for review",
    response_model=GlossaryOverdueOut,
    dependencies=[require("glossary:list")],
    responses={
        422: {"description": "Invalid limit or cursor"},
        503: {"description": "Authorization is temporarily unavailable"},
    },
)
async def list_glossary_overdue(
    request: Request,
    session: Annotated[AsyncSession, Depends(read_session)],
    limit: Annotated[int, Query(ge=1, le=personal.MAX_LIMIT)] = personal.DEFAULT_LIMIT,
    cursor: Annotated[str | None, Query(max_length=personal.MAX_CURSOR_CHARS)] = None,
) -> GlossaryOverdueOut:
    """Approved terms whose review date has passed (UTC), most overdue first: the terms you own
    (yourself or through a group) and the terms in folders where you approve glossary terms. An
    overdue term stays fully usable."""
    if cursor is not None:
        personal.decode_overdue_cursor(cursor)  # a bad cursor is a 422 before identity is asked
    grantees = await _grantees(request)
    authorizer = request.app.state.authorizer_factory(request)
    try:
        approve = await authorizer.accessible_folders(request.state.principal, queue.APPROVE)
    except AuthorizerUnavailable as exc:
        raise unavailable() from exc
    scopes = await load_term_scopes(request)
    today = utc_today()
    page = await personal.overdue_terms(
        session,
        today=today,
        grantees=grantees,
        approve=approve,
        scopes=scopes,
        limit=limit,
        cursor=cursor,
    )
    return GlossaryOverdueOut(
        items=[_overdue_item(item) for item in page.items], next_cursor=page.next_cursor
    )


def _overdue_item(item: personal.OverdueItem) -> GlossaryOverdueItemOut:
    term, version = item.term, item.version
    return GlossaryOverdueItemOut(
        term_id=term.id,
        name=term.name,
        folder_id=term.folder_id,
        version=f"{version.major}.{version.minor}",
        owner=GlossaryOwnerOut(type=version.owner_type, id=version.owner_id),
        review_by=item.review_by,
        days_overdue=item.days_overdue,
        is_owner=item.is_owner,
        last_confirmed_at=term.last_confirmed_at,
        last_confirmed_by=term.last_confirmed_by,
    )


@router.get(
    "/my-proposals",
    summary="List your glossary proposals",
    response_model=GlossaryMyProposalsOut,
    dependencies=[require("glossary:list")],
    responses={422: {"description": "Invalid limit or cursor"}},
)
async def list_my_glossary_proposals(
    request: Request,
    session: Annotated[AsyncSession, Depends(read_session)],
    limit: Annotated[int, Query(ge=1, le=personal.MAX_LIMIT)] = personal.DEFAULT_LIMIT,
    cursor: Annotated[str | None, Query(max_length=personal.MAX_CURSOR_CHARS)] = None,
) -> GlossaryMyProposalsOut:
    """Every proposal you made, newest first: new terms and changes, with their state, the
    rejection reason of a rejected one and whether you may still withdraw it."""
    page = await personal.my_proposals(
        session, request.state.principal.id, limit=limit, cursor=cursor
    )
    return GlossaryMyProposalsOut(
        items=[_my_proposal_item(item) for item in page.items], next_cursor=page.next_cursor
    )


def _my_proposal_item(item: personal.ProposalItem) -> GlossaryMyProposalItemOut:
    version = item.version
    return GlossaryMyProposalItemOut(
        version_id=version.id,
        term_id=version.term_id,
        name=version.name,
        version=f"{version.major}.{version.minor}",
        base_version=item.base_version,
        computed_change=version.computed_change,
        change_type=version.change_type,
        folder_id=item.folder_id,
        state=version.state,
        term_state=item.term_state,
        proposed_at=version.proposed_at,
        decided_by=version.decided_by,
        decided_at=version.decided_at,
        rejection_reason=version.decision_reason if version.state == "rejected" else None,
        withdrawable=version.state == "proposed",
    )


@router.get(
    "/notices",
    summary="List the recent decisions on your glossary proposals",
    response_model=GlossaryNoticesOut,
    dependencies=[require("glossary:list")],
    responses={422: {"description": "Invalid limit or cursor"}},
)
async def list_glossary_notices(
    request: Request,
    session: Annotated[AsyncSession, Depends(read_session)],
    limit: Annotated[int, Query(ge=1, le=personal.MAX_LIMIT)] = personal.DEFAULT_LIMIT,
    cursor: Annotated[str | None, Query(max_length=personal.MAX_CURSOR_CHARS)] = None,
) -> GlossaryNoticesOut:
    """Proposals of yours that someone approved or rejected in the last 30 days, newest
    decision first, unless you dismissed the notice. Shown in the app only; nothing is sent by
    e-mail."""
    page = await personal.proposal_notices(
        session, request.state.principal.id, limit=limit, cursor=cursor
    )
    return GlossaryNoticesOut(
        items=[_notice_item(item) for item in page.items], next_cursor=page.next_cursor
    )


def _notice_item(item: personal.NoticeItem) -> GlossaryNoticeItemOut:
    version = item.version
    rejected = version.state == "rejected"
    return GlossaryNoticeItemOut(
        version_id=version.id,
        term_id=version.term_id,
        name=version.name,
        version=f"{version.major}.{version.minor}",
        folder_id=item.folder_id,
        outcome="rejected" if rejected else "approved",
        decided_by=item.decided_by,
        decided_at=item.decided_at,
        reason=version.decision_reason if rejected else None,
    )


@router.post(
    "/notices/{version_id}/dismiss",
    summary="Dismiss a notice about your glossary proposal",
    response_model=GlossaryNoticeDismissOut,
    dependencies=[require("glossary:write")],
    responses={
        403: {"description": "A read-only token"},
        404: {"description": "Not a decided proposal of yours"},
    },
)
async def dismiss_glossary_notice(
    version_id: uuid.UUID,
    request: Request,
    uow: UnitOfWorkDep,
) -> GlossaryNoticeDismissOut:
    """Hide the notice of a decision on one of your proposals, for you only. Dismissing it again
    changes nothing."""
    await personal.dismiss_notice(uow.session, version_id, actor_id=uow.actor.id)
    await uow.commit()
    return GlossaryNoticeDismissOut(version_id=version_id, dismissed=True)


def _import_errors(plan: ImportPlan) -> list[GlossaryImportRowErrorOut]:
    return [
        GlossaryImportRowErrorOut(row=e.row, field=e.field, problem=e.problem) for e in plan.errors
    ]


def _import_out(plan: ImportPlan, result: ImportResult | None) -> GlossaryImportOut:
    return GlossaryImportOut(
        dry_run=result is None,
        rows=plan.row_count,
        ready=plan.ready,
        imported=0 if result is None else len(result.term_ids),
        import_id=None if result is None else result.import_id,
        term_ids=[] if result is None else list(result.term_ids),
        errors=_import_errors(plan),
        warnings=[
            GlossaryImportWarningOut(
                row=w.row,
                similar_term_id=w.similar_term_id,
                similar_name=w.similar_name,
                folder_id=w.folder_id,
            )
            for w in plan.warnings
        ],
    )


_IMPORT_FILE = {"schema": {"type": "string", "format": "binary"}}
_IMPORT_BODY = {
    "requestBody": {
        "required": True,
        "content": {media_type: _IMPORT_FILE for media_type in MEDIA_TYPES},
    }
}


@router.post(
    "/folders/{folder_id}/imports",
    summary="Import glossary terms from a CSV or JSON file",
    status_code=201,
    response_model=GlossaryImportOut,
    dependencies=[require("glossary:curate", target=_path_folder_id)],
    openapi_extra=_IMPORT_BODY,
    responses={
        200: {
            "description": "Dry run: every row checked, nothing written",
            "model": GlossaryImportOut,
        },
        403: {"description": "The caller can read the folder but may not curate its glossary"},
        404: {"description": "Folder not found, or not visible to the caller"},
        409: {"description": "Folder is archived"},
        413: {
            "description": "The file is above the byte cap, or holds more terms than the row cap"
        },
        415: {"description": "Content-Type is not text/csv or application/json"},
        422: {
            "description": "The file cannot be read (import-unreadable), or the real import found "
            "row errors and imported nothing (import-invalid)"
        },
    },
)
async def import_glossary_terms(
    folder_id: uuid.UUID,
    request: Request,
    response: Response,
    uow: UnitOfWorkDep,
    dry_run: Annotated[
        bool,
        Query(
            description="true (the default) checks the file and writes nothing; false imports "
            "every row as a proposal, only when the check finds no errors"
        ),
    ] = True,
) -> GlossaryImportOut:
    """Check a CSV or JSON file of terms, or import every row of it as a proposal in this folder.
    All or nothing: a file with any row error imports nothing."""
    facts = current_decision(request).folder
    if facts is None:
        raise not_found()
    if facts.archived:
        raise _archived()
    media_type = media_type_of(request.headers.get("content-type"))
    settings: ContractsSettings = request.app.state.settings
    limit = settings.glossary_import_max_bytes
    raw = await read_body_capped(request, limit, detail=f"The file exceeds the {limit}-byte limit.")
    caps = ImportCaps(max_rows=settings.glossary_import_max_rows)
    # CPU-bound (csv, JSON and row checks): off the event loop.
    parsed = await asyncio.to_thread(parse_import, raw, media_type, caps)
    plan = await plan_import(
        uow.session,
        parsed,
        folder_id=facts.id,
        ancestor_ids=facts.ancestor_ids,
        directory=request.app.state.authorizer_factory(request),
        principal=request.state.principal,
        load_scopes=_Scopes(request),
    )
    if dry_run:
        response.status_code = 200
        return _import_out(plan, None)
    if plan.errors:
        raise ProblemError(
            422,
            "import-invalid",
            "Unprocessable Content",
            "The import file has errors, so nothing was imported. Fix the rows and check the "
            "file again.",
            row_errors=[e.model_dump() for e in _import_errors(plan)],
        )
    result = await apply_import(uow, facts, plan, actor_id=uow.actor.id)
    # Commit before answering: the client only sees 201 once the terms and the event are durable.
    await uow.commit()
    return _import_out(plan, result)


def _abbreviation_out(row: AbbreviationRow) -> GlossaryAbbreviationOut:
    return GlossaryAbbreviationOut(
        id=row.id,
        abbr=row.abbr,
        expansion=row.expansion,
        source=row.source,
        organization_id=row.organization_id,
        added_by=row.added_by,
        added_at=row.added_at,
    )


@router.get(
    "/abbreviations",
    summary="List the abbreviations search and matching expand",
    response_model=GlossaryAbbreviationListOut,
    dependencies=[require("glossary:list")],
    responses={
        422: {"description": "Invalid query, limit or cursor"},
        503: {"description": "Authorization is temporarily unavailable"},
    },
)
async def list_glossary_abbreviations(
    request: Request,
    session: Annotated[AsyncSession, Depends(read_session)],
    organization_id: Annotated[
        uuid.UUID | None,
        Query(description="Keep the built-in rows and this Organization's rows only"),
    ] = None,
    q: Annotated[
        str | None,
        Query(
            min_length=1,
            max_length=ABBREVIATION_MAX_Q_LENGTH,
            description="Part of the abbreviation or of the word it stands for",
        ),
    ] = None,
    limit: Annotated[int, Query(ge=1, le=ABBREVIATION_MAX_LIMIT)] = ABBREVIATION_DEFAULT_LIMIT,
    cursor: Annotated[str | None, Query()] = None,
) -> GlossaryAbbreviationListOut:
    """The built-in abbreviations and the lists of the Organizations whose terms you may read, by
    abbreviation, in keyset pages. Another Organization's list is never shown: an Organization
    you cannot read lists like one without a list."""
    scopes = await load_term_scopes(request)
    page = await list_abbreviations(
        session, scopes, organization_id=organization_id, q=q, limit=limit, cursor=cursor
    )
    return GlossaryAbbreviationListOut(
        items=[_abbreviation_out(row) for row in page.items], next_cursor=page.next_cursor
    )


async def _path_organization_id(organization_id: uuid.UUID) -> uuid.UUID:
    return organization_id


def _organization_facts(request: Request) -> FolderFacts:
    """The path folder, which must be an Organization (else the 404) that is not archived."""
    facts = current_decision(request).folder
    if facts is None or facts.kind != "organization":
        raise not_found()
    if facts.archived:
        raise _archived()
    return facts


@router.post(
    "/organizations/{organization_id}/abbreviations",
    summary="Add an abbreviation to an Organization's list",
    status_code=201,
    response_model=GlossaryAbbreviationOut,
    dependencies=[require("glossary:curate", target=_path_organization_id)],
    responses={
        403: {"description": "The caller can read the folder but may not curate its glossary"},
        404: {"description": "Not an Organization folder, or not visible to the caller"},
        409: {
            "description": "The abbreviation is in the built-in list or the Organization's list "
            "already (abbreviation-exists), or the folder is archived"
        },
        422: {"description": "The abbreviation or the word it stands for is invalid"},
    },
)
async def add_glossary_abbreviation(
    organization_id: uuid.UUID,
    body: GlossaryAbbreviationIn,
    request: Request,
    uow: UnitOfWorkDep,
) -> GlossaryAbbreviationOut:
    """Add a short form to the Organization's list. Search and matching of the Organization's
    terms read it from the next request on; other Organizations never do."""
    facts = _organization_facts(request)
    row = await add_abbreviation(uow, facts, body.abbr, body.expansion)
    # Commit before answering: the client only sees 201 once the row, keys and event are durable.
    await uow.commit()
    return GlossaryAbbreviationOut(
        id=row.id,
        abbr=row.abbr,
        expansion=row.expansion,
        source="organization",
        organization_id=row.organization_id,
        added_by=row.created_by,
        added_at=row.created_at,
    )


@router.delete(
    "/organizations/{organization_id}/abbreviations/{abbreviation_id}",
    summary="Remove an abbreviation from an Organization's list",
    status_code=204,
    response_class=Response,
    dependencies=[require("glossary:curate", target=_path_organization_id)],
    responses={
        403: {"description": "The caller can read the folder but may not curate its glossary"},
        404: {
            "description": "Not an Organization folder, not visible to the caller, or no such "
            "abbreviation in its list"
        },
        409: {"description": "Folder is archived"},
    },
)
async def remove_glossary_abbreviation(
    organization_id: uuid.UUID,
    abbreviation_id: uuid.UUID,
    request: Request,
    uow: UnitOfWorkDep,
) -> Response:
    """Remove a short form from the Organization's list. Built-in abbreviations cannot be
    removed."""
    facts = _organization_facts(request)
    if await remove_abbreviation(uow, facts, abbreviation_id) is None:
        raise not_found()
    await uow.commit()
    return Response(status_code=204)
