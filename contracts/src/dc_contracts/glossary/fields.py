"""The limits and field types of a term's content, shared by the term routes and the import.

A term proposed through the API (``dc_contracts.api.glossary``) and a term read from an import
file (``dc_contracts.glossary.importer``) pass the same checks, so both use these types. The
literals equal ``dc_contracts.glossary.models`` ``LOGICAL_TYPES`` and ``CLASSIFICATIONS``
(``contracts/tests/unit/test_glossary_dto.py`` pins it), so the OpenAPI document lists each enum.
"""

from __future__ import annotations

from typing import Annotated, Literal

from dc_core.names import NameRule
from pydantic import StringConstraints

TERM_NAME_MAX_CHARS = 120
MEANING_MAX_CHARS = 2000
MAX_SYNONYMS = 20
MAX_EXAMPLES = 10
EXAMPLE_MAX_CHARS = 200
MAX_ALLOWED_VALUES = 100
ALLOWED_VALUE_MAX_CHARS = 200
FORMAT_MAX_CHARS = 64
UNIT_MAX_CHARS = 32
MAX_RELATED_TERMS = 20

GlossaryLogicalType = Literal[
    "string", "integer", "number", "boolean", "date", "timestamp", "time", "object", "array"
]
GlossaryClassification = Literal["public", "internal", "confidential", "restricted"]

TermName = Annotated[str, StringConstraints(min_length=1, max_length=TERM_NAME_MAX_CHARS), NameRule]
Meaning = Annotated[
    str, StringConstraints(strip_whitespace=True, min_length=1, max_length=MEANING_MAX_CHARS)
]
Example = Annotated[
    str, StringConstraints(strip_whitespace=True, min_length=1, max_length=EXAMPLE_MAX_CHARS)
]
AllowedValue = Annotated[str, StringConstraints(min_length=1, max_length=ALLOWED_VALUE_MAX_CHARS)]
FormatText = Annotated[
    str, StringConstraints(strip_whitespace=True, min_length=1, max_length=FORMAT_MAX_CHARS)
]
UnitText = Annotated[
    str, StringConstraints(strip_whitespace=True, min_length=1, max_length=UNIT_MAX_CHARS)
]

__all__ = [
    "ALLOWED_VALUE_MAX_CHARS",
    "EXAMPLE_MAX_CHARS",
    "FORMAT_MAX_CHARS",
    "MAX_ALLOWED_VALUES",
    "MAX_EXAMPLES",
    "MAX_RELATED_TERMS",
    "MAX_SYNONYMS",
    "MEANING_MAX_CHARS",
    "TERM_NAME_MAX_CHARS",
    "UNIT_MAX_CHARS",
    "AllowedValue",
    "Example",
    "FormatText",
    "GlossaryClassification",
    "GlossaryLogicalType",
    "Meaning",
    "TermName",
    "UnitText",
]
