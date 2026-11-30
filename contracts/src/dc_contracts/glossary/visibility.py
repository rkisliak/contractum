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
cannot serve them, because a Team user holds nothing at a ROOT term's folder.
"""

from __future__ import annotations

import uuid
from dataclasses import dataclass

from dc_auth.authorizer import AncestorAuthorizer, AuthorizerUnavailable, FolderScope
from dc_core.problems import ProblemError
from fastapi import Request

from dc_contracts.glossary.models import GlossaryTerm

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


def is_term_visible(term: GlossaryTerm, scopes: TermScopes) -> bool:
    """The visibility rule of the module docstring."""
    if can_read_proposals(term, scopes):
        return True
    if term.state not in PUBLISHED_TERM_STATES:
        return False
    return (
        scopes.read_approved.covers(term.folder_id, term.ancestor_ids)
        or term.folder_id in scopes.ancestors
    )


def decisive_permission(term: GlossaryTerm) -> str:
    """The permission a refusal of this term is recorded under (its state decides)."""
    return READ_APPROVED if term.state in PUBLISHED_TERM_STATES else READ
