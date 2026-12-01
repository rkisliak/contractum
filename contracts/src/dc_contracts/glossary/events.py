"""Audit action names of every glossary write, with the aggregate type each one uses.

Every term write records exactly one outbox event (one ``uow.audit()`` per unit of work). Each
action splits into valid NATS subject tokens through ``dc_core.events.subject_for``. The contracts
notices consumer handles only ``VERSION_APPROVED``, and only a breaking one: it notifies the
subscriber cards pinned to versions bound to the term's previous major
(``notices._term_breaking_approved``). Every other action notifies nobody.
Snapshots come from the models' ``__audit_fields__`` only: never the meaning, examples, synonyms,
allowed values or a decision reason. Candidate events carry ids and states (never the fixed
meaning or a dismissal reason); an upload event carries ids, counts and the content hash (never a
table, column or type).
"""

from __future__ import annotations

from types import MappingProxyType

TERM_AGGREGATE = "glossary_term"
IMPORT_AGGREGATE = "glossary_import"
ABBREVIATION_AGGREGATE = "glossary_abbreviation"
CANDIDATE_AGGREGATE = "glossary_candidate"
CANDIDATE_SOURCE_AGGREGATE = "glossary_candidate_source"

TERM_PROPOSED = "glossary_term.proposed"
VERSION_PROPOSED = "glossary_term.version_proposed"
VERSION_APPROVED = "glossary_term.version_approved"
VERSION_REJECTED = "glossary_term.version_rejected"
PROPOSAL_WITHDRAWN = "glossary_term.proposal_withdrawn"
TERM_DEPRECATED = "glossary_term.deprecated"
REVIEW_CONFIRMED = "glossary_term.review_confirmed"
IMPORT_COMPLETED = "glossary_import.completed"
ABBREVIATION_ADDED = "glossary_abbreviation.added"
ABBREVIATION_REMOVED = "glossary_abbreviation.removed"
# Steward decisions on candidates (the detector itself records no event: derived rows).
CANDIDATE_UPDATED = "glossary_candidate.updated"
CANDIDATE_MERGED = "glossary_candidate.merged"
CANDIDATE_DISMISSED = "glossary_candidate.dismissed"
CANDIDATE_PROMOTED = "glossary_candidate.promoted"
CANDIDATE_SOURCE_UPLOADED = "glossary_candidate_source.uploaded"

# action -> aggregate type, read only.
ACTION_AGGREGATES: MappingProxyType[str, str] = MappingProxyType(
    {
        TERM_PROPOSED: TERM_AGGREGATE,
        VERSION_PROPOSED: TERM_AGGREGATE,
        VERSION_APPROVED: TERM_AGGREGATE,
        VERSION_REJECTED: TERM_AGGREGATE,
        PROPOSAL_WITHDRAWN: TERM_AGGREGATE,
        TERM_DEPRECATED: TERM_AGGREGATE,
        REVIEW_CONFIRMED: TERM_AGGREGATE,
        IMPORT_COMPLETED: IMPORT_AGGREGATE,
        ABBREVIATION_ADDED: ABBREVIATION_AGGREGATE,
        ABBREVIATION_REMOVED: ABBREVIATION_AGGREGATE,
        CANDIDATE_UPDATED: CANDIDATE_AGGREGATE,
        CANDIDATE_MERGED: CANDIDATE_AGGREGATE,
        CANDIDATE_DISMISSED: CANDIDATE_AGGREGATE,
        CANDIDATE_PROMOTED: CANDIDATE_AGGREGATE,
        CANDIDATE_SOURCE_UPLOADED: CANDIDATE_SOURCE_AGGREGATE,
    }
)
