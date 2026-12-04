"""Rejection type raised by the ingest pipeline.

``dc_odcs`` is pure library code with no web dependency, so it cannot raise an HTTP problem
itself. ``ContractRejected`` carries everything the contracts service needs to render an RFC 9457
problem (``urn:dc:problem:<slug>``), see docs/user/api-guide.md.
"""

from __future__ import annotations

from typing import Literal

LinkKind = Literal["contract", "term"]


class ContractRejected(Exception):  # noqa: N818 - name fixed by the plan's published interface
    """The submitted document must be refused (parse error or hard gate failure)."""

    def __init__(
        self,
        *,
        status: int,
        slug: str,
        title: str,
        detail: str,
        pointer: str | None = None,
    ) -> None:
        super().__init__(f"{slug}: {detail}")
        self.status = status
        self.slug = slug
        self.title = title
        self.detail = detail
        self.pointer = pointer


def malformed(detail: str, pointer: str | None = None) -> ContractRejected:
    return ContractRejected(
        status=422,
        slug="malformed-document",
        title="Malformed document",
        detail=detail,
        pointer=pointer,
    )


class TooManyLinks(ValueError):
    """A document holds more links of one kind than its cap (WR-04, BIND-01).

    The extractors raise it instead of returning a shortened list, so a link past the cap can never
    escape the reference index, the delete guard or the facts a rule sees. The ingest gate turns it
    into a 422 ``too-many-links`` with :func:`too_many_links`.
    """

    def __init__(self, *, kind: LinkKind, limit: int) -> None:
        super().__init__(f"more than {limit} {kind} links")
        self.kind: LinkKind = kind
        self.limit = limit


_LINK_NOUNS: dict[LinkKind, str] = {"contract": "contract links", "term": "glossary bindings"}


def too_many_links(exc: TooManyLinks) -> ContractRejected:
    """The 422 refusal for a document over a link cap. The detail names only the limit and kind."""
    return ContractRejected(
        status=422,
        slug="too-many-links",
        title="Too many links",
        detail=(
            f"The document has more than {exc.limit} {_LINK_NOUNS[exc.kind]}. "
            "Remove links or split the contract."
        ),
    )
