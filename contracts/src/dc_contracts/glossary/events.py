"""Audit action names of every glossary write, with the aggregate type each one uses.

Every term write records exactly one outbox event (one ``uow.audit()`` per unit of work). Each
action splits into valid NATS subject tokens through ``dc_core.events.subject_for``, and the
contracts notices consumer has no handler for any of them, so they never notify a subscriber.
Snapshots come from the models' ``__audit_fields__`` only: never the meaning, examples, synonyms,
allowed values or a decision reason.
"""

from __future__ import annotations

from types import MappingProxyType

TERM_AGGREGATE = "glossary_term"
IMPORT_AGGREGATE = "glossary_import"
ABBREVIATION_AGGREGATE = "glossary_abbreviation"
# The key of a glossary import event's ``after`` that lists the created term ids (as text). A
# term's history (``glossary.history``) finds the import that created it by this key.
IMPORT_TERM_IDS_KEY = "term_ids"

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
    }
)
