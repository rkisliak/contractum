"""Who may read a glossary term: the caller's scopes and the one visibility rule.

An approved or deprecated term is visible where the caller's ``glossary:read-approved`` scope
covers its folder, and also when its folder is an *ancestor* of a folder in that scope: a Team user
reads the terms of its Project, its Organization and ROOT. The ancestors come from identity's
folder tree (``AncestorAuthorizer.accessible_folders_with_ancestors``), never from grants on those
folders, so a block-inheritance flag cannot hide a company-wide term from a user below it. Never a
sibling or a descendant outside the scope.

Proposals and other never-approved states are visible only where the caller's ``glossary:read``
scope covers the folder (editors, stewards and admins there), never through ancestors.

Single reads by id use this rule after a principal-level gate (``glossary:list``): a folder target
cannot serve them, because a Team user holds nothing at a ROOT term's folder. Lists use the same
rule as SQL (``visible_terms_clause``), so a page is trimmed by the database, never in Python.
"""

from __future__ import annotations

import uuid
from collections.abc import Collection, Sequence
from dataclasses import dataclass

from dc_auth.authorizer import AncestorAuthorizer, AuthorizerUnavailable, FolderScope
from dc_core.problems import ProblemError
from fastapi import Request
from sqlalchemy import ColumnElement, and_, any_, literal, or_
from sqlalchemy.dialects.postgresql import ARRAY
from sqlalchemy.dialects.postgresql import UUID as PG_UUID

from dc_contracts.glossary.models import GlossaryTerm
from dc_contracts.search import scope_clause

READ_APPROVED = "glossary:read-approved"
READ = "glossary:read"
# Term states a read-approved holder may see; every other state needs glossary:read.
PUBLISHED_TERM_STATES = frozenset({"approved", "deprecated"})


@dataclass(frozen=True)
class TermScopes:
    """The caller's ``glossary:read-approved`` scope with its ancestors, and its ``read`` scope."""

    read_approved: FolderScope
    ancestors: frozenset[uuid.UUID]
    read: FolderScope


def unavailable() -> ProblemError:
    return ProblemError(
        503,
        "service-unavailable",
        "Service Unavailable",
        "Authorization is temporarily unavailable.",
    )


async def load_term_scopes(request: Request) -> TermScopes:
    """Ask identity for both scopes; any doubt is 503, never an unfiltered answer."""
    authorizer = request.app.state.authorizer_factory(request)
    if not isinstance(authorizer, AncestorAuthorizer):
        raise unavailable()
    principal = request.state.principal
    try:
        read_approved, ancestors = await authorizer.accessible_folders_with_ancestors(
            principal, READ_APPROVED
        )
        read = await authorizer.accessible_folders(principal, READ)
    except AuthorizerUnavailable as exc:
        raise unavailable() from exc
    return TermScopes(read_approved=read_approved, ancestors=ancestors, read=read)


def can_read_proposals(term: GlossaryTerm, scopes: TermScopes) -> bool:
    """Whether the caller's ``glossary:read`` scope covers the term's folder."""
    return scopes.read.covers(term.folder_id, term.ancestor_ids)


def sees_published_in(
    folder_id: uuid.UUID, ancestor_ids: Sequence[uuid.UUID], scopes: TermScopes
) -> bool:
    """Whether an approved or deprecated term in this folder is visible to the caller."""
    return (
        scopes.read.covers(folder_id, ancestor_ids)
        or scopes.read_approved.covers(folder_id, ancestor_ids)
        or folder_id in scopes.ancestors
    )


def is_term_visible(term: GlossaryTerm, scopes: TermScopes) -> bool:
    """The visibility rule of the module docstring."""
    if can_read_proposals(term, scopes):
        return True
    if term.state not in PUBLISHED_TERM_STATES:
        return False
    return sees_published_in(term.folder_id, term.ancestor_ids, scopes)


def decisive_permission(term: GlossaryTerm) -> str:
    """The permission a refusal of this term is recorded under (its state decides)."""
    return READ_APPROVED if term.state in PUBLISHED_TERM_STATES else READ


def _term_scope(scope: FolderScope) -> ColumnElement[bool] | None:
    return scope_clause(
        scope, folder_col=GlossaryTerm.folder_id, ancestors_col=GlossaryTerm.ancestor_ids
    )


def visible_terms_clause(scopes: TermScopes, states: Collection[str]) -> ColumnElement[bool] | None:
    """The visibility rule as a WHERE clause over ``glossary_term`` for terms in ``states``.

    Approved and deprecated terms: the ``read`` scope or the ``read-approved`` scope covers the
    folder, or the folder is one of the scope's ancestors. Every other state: the ``read`` scope
    covers the folder. ``None`` when the caller can see no term in ``states``: the caller then
    issues no query at all and answers an empty page.
    """
    read = _term_scope(scopes.read)
    published_states = sorted(set(states) & PUBLISHED_TERM_STATES)
    other_states = sorted(set(states) - PUBLISHED_TERM_STATES)
    parts: list[ColumnElement[bool]] = []
    if published_states:
        published = [
            clause for clause in (read, _term_scope(scopes.read_approved)) if clause is not None
        ]
        if scopes.ancestors:
            ancestors = literal(sorted(scopes.ancestors, key=str), ARRAY(PG_UUID(as_uuid=True)))
            published.append(GlossaryTerm.folder_id == any_(ancestors))
        if published:
            parts.append(and_(GlossaryTerm.state.in_(published_states), or_(*published)))
    if other_states and read is not None:
        parts.append(and_(GlossaryTerm.state.in_(other_states), read))
    return or_(*parts) if parts else None
