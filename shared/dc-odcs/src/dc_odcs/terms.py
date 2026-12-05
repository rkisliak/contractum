"""The one term-name normaliser (GLOS-05, GLOS-06) that contracts, the matcher and the SDK share.

``normalise_name`` turns a glossary term name, a synonym or a contract column name into the key
that uniqueness, search and matching compare. Every spelling of one name gives one key: "Customer
ID", "customer_id", "customerId", "CUSTOMER-ID" and the fullwidth "Ｃｕｓｔｏｍｅｒ ＩＤ" are all
``customer id``. The steps, in order:

1. Refuse input longer than :data:`MAX_NAME_INPUT_CHARS` before any other work.
2. Unicode NFKC, so compatibility forms (fullwidth letters, ligatures, superscripts) cannot slip
   past uniqueness as different names.
3. Split into words at every run of characters that are not letters, marks or numbers, at a
   lower-to-upper case change (camelCase), before the last capital of an acronym run that starts a
   new word (``HTTPServer`` is ``http server``, while a plural acronym such as ``URLs`` stays one
   word), and between letters and digits.
4. Casefold each word and apply NFKC again, then the trivial plural rule (:data:`PLURAL_RULES`) to
   the last word only.
5. Join the words with one space.

One linear pass with one character of lookahead does the splitting: there is no regular
expression, so no input can make it backtrack. ``name_initial`` gives the A-Z strip letter.

The built-in abbreviation list (GLOS-10) and ``abbreviation_variants`` live here too. The variants
use only the mapping the caller passes: contracts merges the term's own Organization list with
:data:`BUILTIN_ABBREVIATIONS` (D-19), and this module never looks anything up.

Bindings (BIND-01). A column is bound to a glossary term by an entry of its schema property's
``authoritativeDefinitions`` whose ``url`` is an optional ``scheme://authority`` followed by the
path ``/api/v1/glossary/terms/<uuid>/versions/<major>``. Contractum recognises a binding only by
that path, on any host, and never by the entry's ``type`` (the editor writes
:data:`GLOSSARY_LINK_TYPE`). Nothing may follow the major except one trailing ``/``: a query, a
fragment, a further segment or an exact ``{major}.{minor}`` version makes the entry a plain link. A
glossary URL at the document root or on a schema object is a plain link too. ``iter_properties``
walks every schema property (nested ``properties`` and array ``items`` included) with an explicit
stack, and ``extract_term_bindings`` raises :class:`~dc_odcs.errors.TooManyLinks` past
:data:`MAX_TERM_BINDINGS` instead of returning a shortened list. The binding pattern is anchored on
the whole URL, so it never overlaps the contract link rules of ``dc_odcs.refs``;
``tests/golden/term_bindings.json`` pins both directions.

Matching (the mandatory-binding switch). ``column_match_keys`` gives each named column one key,
compared by equality with the name and synonym keys of approved terms: a generic column name
(:data:`RESERVED_COLUMN_KEYS`) only in its object-qualified form, such as ``customer id``, with
the object's name singularised (``orders`` gives ``order id``).
``is_opted_out`` recognises the "intentionally not bound" ``customProperties`` marker.
"""

from __future__ import annotations

import itertools
import re
import unicodedata
from collections.abc import Iterator, Mapping
from dataclasses import dataclass
from types import MappingProxyType
from typing import Any, Literal, NamedTuple

from dc_odcs.errors import TooManyLinks

MAX_NAME_INPUT_CHARS = 512
# NFKC can expand one character to 18 (U+FDFA), so the key gets its own cap. A name of up to 200
# characters never reaches it: 18 characters plus one separating space per input character.
MAX_NAME_KEY_CHARS = 4096
MAX_VARIANTS = 32

NAME_TOO_LONG = "name too long"

# Unicode general-category initials that make up a word. Everything else separates words.
WORD_CATEGORIES = frozenset({"L", "M", "N"})
LETTER_CATEGORY = "L"
MARK_CATEGORY = "M"
NUMBER_CATEGORY = "N"

# The letter that may follow an acronym run without starting a new word ("URLs", "IDs").
ACRONYM_PLURAL = "s"

# The trivial plural rule for the last word: the first suffix that matches wins. Each row is
# (suffix, replacement, minimum word length). The final row strips one "s" from a word of at least
# four characters unless the word ends in one of PLURAL_KEEP_ENDINGS.
PLURAL_RULES: tuple[tuple[str, str, int], ...] = (
    ("ies", "y", 4),
    ("sses", "ss", 5),
    ("s", "", 4),
)
PLURAL_KEEP_ENDINGS: tuple[str, ...] = ("ss", "us", "is")

# The 27-entry initial list (UI-SPEC "Abbreviations"): short form -> the word it stands for.
BUILTIN_ABBREVIATIONS: Mapping[str, str] = MappingProxyType(
    {
        "acct": "account",
        "addr": "address",
        "amt": "amount",
        "avg": "average",
        "bal": "balance",
        "cat": "category",
        "cnt": "count",
        "cust": "customer",
        "desc": "description",
        "dt": "date",
        "emp": "employee",
        "id": "identifier",
        "inv": "invoice",
        "mgr": "manager",
        "nbr": "number",
        "num": "number",
        "ord": "order",
        "pct": "percent",
        "prod": "product",
        "qty": "quantity",
        "ref": "reference",
        "seq": "sequence",
        "src": "source",
        "tgt": "target",
        "ts": "timestamp",
        "txn": "transaction",
        "usr": "user",
    }
)

_Kind = Literal["upper", "letter", "digit", "mark", "separator"]


def _kind(ch: str) -> _Kind:
    """The splitting class of one NFKC character.

    "upper" is a letter that casefolding changes and that is not lowercase. Casefolded text has no
    such letter (checked over every code point), so a key never splits again on a second pass.
    """
    category = unicodedata.category(ch)[0]
    if category not in WORD_CATEGORIES:
        return "separator"
    if category == MARK_CATEGORY:
        return "mark"
    if category == NUMBER_CATEGORY:
        return "digit"
    if ch.casefold() != ch and not ch.islower():
        return "upper"
    return "letter"


def _acronym_ends_before(text: str, index: int) -> bool:
    """Whether the capital at ``index`` starts a new word after an acronym run.

    True when the next character is a lowercase letter, except for a single plural "s" that ends
    the word ("URLs").
    """
    after = index + 1
    if after >= len(text) or _kind(text[after]) != "letter":
        return False
    if text[after] != ACRONYM_PLURAL:
        return True
    return after + 1 < len(text) and _kind(text[after + 1]) in ("letter", "mark")


def _split_words(text: str) -> list[str]:
    """Split NFKC text into words in one pass. A mark joins the word it follows."""
    words: list[str] = []
    current: list[str] = []
    previous: _Kind | None = None
    for index, ch in enumerate(text):
        kind = _kind(ch)
        if kind == "separator":
            if current:
                words.append("".join(current))
                current = []
            previous = None
            continue
        if kind == "mark":
            current.append(ch)
            continue
        if current and previous is not None and _is_boundary(previous, kind, text, index):
            words.append("".join(current))
            current = []
        current.append(ch)
        previous = kind
    if current:
        words.append("".join(current))
    return words


def _is_boundary(previous: _Kind, kind: _Kind, text: str, index: int) -> bool:
    if (previous == "digit") != (kind == "digit"):
        return True
    if previous == "letter" and kind == "upper":
        return True
    return previous == "upper" and kind == "upper" and _acronym_ends_before(text, index)


def _singular(word: str) -> str:
    for suffix, replacement, min_length in PLURAL_RULES:
        if len(word) >= min_length and word.endswith(suffix):
            if not replacement and word.endswith(PLURAL_KEEP_ENDINGS):
                return word
            return word[: len(word) - len(suffix)] + replacement
    return word


def _fold(word: str) -> str:
    return unicodedata.normalize("NFKC", word.casefold())


def normalise_name(text: str) -> str:
    """The comparison key of a term name or column name (see the module docstring).

    Returns ``""`` for empty or separator-only input. Raises ``ValueError("name too long")`` when
    the input is longer than :data:`MAX_NAME_INPUT_CHARS` (checked first) or the key would be
    longer than :data:`MAX_NAME_KEY_CHARS`; it raises nothing else. Idempotent.
    """
    if len(text) > MAX_NAME_INPUT_CHARS:
        raise ValueError(NAME_TOO_LONG)
    words = [_fold(word) for word in _split_words(unicodedata.normalize("NFKC", text))]
    if words:
        words[-1] = _singular(words[-1])
    key = " ".join(words)
    if len(key) > MAX_NAME_KEY_CHARS:
        raise ValueError(NAME_TOO_LONG)
    return key


def name_initial(text: str) -> str:
    """The A-Z strip letter of a name (GLOS-06, D-02): ``"A"`` to ``"Z"`` or ``"#"``.

    The first character after leading whitespace, NFKD-folded with its combining marks dropped and
    uppercased: "Émission" is "E", "1st party" and "" are "#".
    """
    stripped = text.lstrip()
    if not stripped:
        return "#"
    base = [
        ch for ch in unicodedata.normalize("NFKD", stripped[0]) if not unicodedata.combining(ch)
    ]
    if not base:
        return "#"
    initial = base[0].upper()[0]
    return initial if "A" <= initial <= "Z" else "#"


def abbreviation_variants(key: str, abbreviations: Mapping[str, str]) -> frozenset[str]:
    """The abbreviation spellings of a normalised key, both ways (GLOS-10, D-19).

    Each word may be swapped for the word its short form stands for ("cust" to "customer"), for
    any short form of a word ("number" to "nbr" and "num") and for the other short forms of the
    word a short form stands for ("num" to "nbr"). The result is the cross product in a stable
    order, without ``key`` itself and with at most :data:`MAX_VARIANTS` entries. Only
    ``abbreviations`` is read (short form to word, both already normalised); a word that stands for
    several words ("po" for "purchase order") expands but is never contracted, because a key word
    has no space.
    """
    short_forms: dict[str, list[str]] = {}
    for short, word in abbreviations.items():
        short_forms.setdefault(word, []).append(short)
    options: list[tuple[str, ...]] = []
    for word in key.split():
        choices = [word]
        expansion = abbreviations.get(word)
        if expansion is not None:
            choices.append(expansion)
            choices.extend(sorted(short_forms.get(expansion, ())))
        choices.extend(sorted(short_forms.get(word, ())))
        options.append(tuple(dict.fromkeys(choices)))
    variants: dict[str, None] = {}
    for combination in itertools.product(*options):
        candidate = " ".join(combination)
        if candidate != key:
            variants[candidate] = None
            if len(variants) >= MAX_VARIANTS:
                break
    return frozenset(variants)


GLOSSARY_LINK_TYPE = "glossary"
TERM_BINDING_PATH = "/api/v1/glossary/terms/"
MAX_TERM_BINDINGS = 1000
MAX_TERM_MAJOR = 999999
# The longest URL the binding pattern looks at: a longer string is a plain link, unread.
MAX_BINDING_URL_CHARS = 2048

# Term facts on the contracts -> validation wire (Phase 22). Contracts resolves each distinct
# ``(term id, major)`` of a document and sends it under the canonical key ``"<uuid>/<major>"``
# (lowercase, ASCII, at most 43 characters), never under the author's raw URL. The ASCII-escaped
# JSON of the whole ``term_facts`` member (as the run request encodes it) is at most
# ``TERM_WIRE_MAX_BYTES``: over it, a save sends no facts and a publish is refused. Validation's
# ``run_body_cap`` adds the same budget as slack.
TERM_WIRE_MAX_BYTES = 2 * 1024 * 1024
TERM_FACT_KEY_PATTERN = (
    r"^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}/[1-9][0-9]{0,5}$"
)
TERM_FACT_STATES = ("approved", "superseded", "deprecated", "proposed", "not_found")

_UUID = r"[0-9A-Fa-f]{8}-[0-9A-Fa-f]{4}-[0-9A-Fa-f]{4}-[0-9A-Fa-f]{4}-[0-9A-Fa-f]{12}"
# Used with ``fullmatch``: an optional ``http(s)://authority``, then exactly the binding path and a
# major of 1 to 999999 without a leading zero, then at most one trailing slash.
_TERM_BINDING_URL = re.compile(
    r"(?:https?://[^/?#\s]+)?"
    + re.escape(TERM_BINDING_PATH)
    + "("
    + _UUID
    + r")/versions/([1-9][0-9]{0,5})/?"
)


@dataclass(frozen=True)
class TermBinding:
    """One binding: the term and major it pins, the pointer to its ``url`` and to its property."""

    term_id: str
    major: int
    pointer: str
    property_pointer: str


def parse_term_binding_url(url: str) -> tuple[str, int] | None:
    """``(lowercase term id, major)`` when ``url`` is a binding URL, else ``None``."""
    if len(url) > MAX_BINDING_URL_CHARS:
        return None
    found = _TERM_BINDING_URL.fullmatch(url)
    if found is None:
        return None
    return found.group(1).lower(), int(found.group(2))


def term_fact_key(term_id: str, major: int) -> str:
    """The canonical wire key of one bound term major: ``"<lowercase uuid>/<major>"``."""
    return f"{term_id.lower()}/{major}"


def _property_name(node: dict[str, Any]) -> str | None:
    name = node.get("name")
    return name if isinstance(name, str) and name else None


def _children(
    node: dict[str, Any], pointer: str, parent: str | None
) -> list[tuple[str, dict[str, Any], str | None]]:
    """The nested properties of a property, in key order: ``properties[]`` and ``items``.

    Each child carries the name of its nearest named ancestor (the property itself when it has a
    name, else the ancestor it inherited): the object that qualifies a reserved column name.
    """
    owner = _property_name(node) or parent
    out: list[tuple[str, dict[str, Any], str | None]] = []
    for key, value in node.items():
        if key == "properties" and isinstance(value, list):
            out.extend(
                (f"{pointer}/properties/{index}", child, owner)
                for index, child in enumerate(value)
                if isinstance(child, dict)
            )
        elif key == "items" and isinstance(value, dict):
            out.append((f"{pointer}/items", value, owner))
    return out


def _walk(document: Any) -> Iterator[tuple[str, dict[str, Any], str | None]]:
    """``(pointer, property, owner name)`` for every schema property, in document order."""
    if not isinstance(document, dict):
        return
    schema = document.get("schema")
    if not isinstance(schema, list):
        return
    stack: list[tuple[str, dict[str, Any], str | None]] = []
    for index in range(len(schema) - 1, -1, -1):
        element = schema[index]
        if not isinstance(element, dict):
            continue
        properties = element.get("properties")
        if not isinstance(properties, list):
            continue
        owner = _property_name(element)
        for position in range(len(properties) - 1, -1, -1):
            prop = properties[position]
            if isinstance(prop, dict):
                stack.append((f"/schema/{index}/properties/{position}", prop, owner))
    while stack:
        pointer, prop, owner = stack.pop()
        yield pointer, prop, owner
        # reversed, so the first child is popped first (document order)
        stack.extend(reversed(_children(prop, pointer, owner)))


def iter_properties(document: Any) -> Iterator[tuple[str, dict[str, Any]]]:
    """``(pointer, property)`` for every schema property of ``document``, in document order.

    Every property of every ``schema`` element, then depth first its nested ``properties`` and its
    array ``items`` (which may carry ``properties`` of its own). The schema elements themselves are
    not properties. An explicit stack, never recursion, so a deeply nested document cannot exhaust
    the interpreter stack. Any shape is accepted; what is not a mapping is skipped.
    """
    for pointer, prop, _owner in _walk(document):
        yield pointer, prop


def _definition_urls(prop: Mapping[str, Any]) -> Iterator[tuple[int, str]]:
    """``(index, url)`` of every ``authoritativeDefinitions`` entry with a string url."""
    definitions = prop.get("authoritativeDefinitions")
    if not isinstance(definitions, list):
        return
    for index, entry in enumerate(definitions):
        if isinstance(entry, dict) and isinstance(entry.get("url"), str):
            yield index, entry["url"]


def extract_term_bindings(
    document: Any, *, max_bindings: int = MAX_TERM_BINDINGS
) -> list[TermBinding]:
    """Every binding of ``document`` in document order; raises past ``max_bindings``.

    Reads only the ``authoritativeDefinitions[].url`` strings of schema properties and ignores the
    entry's ``type``. Every binding entry counts, a repeated one too, so binding number
    ``max_bindings + 1`` raises ``TooManyLinks(kind="term")``: the list is complete or there is
    none.
    """
    bindings: list[TermBinding] = []
    for pointer, prop in iter_properties(document):
        for index, url in _definition_urls(prop):
            parsed = parse_term_binding_url(url)
            if parsed is None:
                continue
            if len(bindings) >= max_bindings:
                raise TooManyLinks(kind="term", limit=max_bindings)
            bindings.append(
                TermBinding(
                    parsed[0], parsed[1], f"{pointer}/authoritativeDefinitions/{index}/url", pointer
                )
            )
    return bindings


# Deterministic matching for the mandatory-binding switch (Phase 22, MAND-01 to MAND-04). A column
# matches a term only when its key equals the key of the term's approved name or of a synonym:
# never an abbreviation spelling, never a fuzzy match. Both sides cut the key the same way, so a
# key stored by contracts (``glossary_term_key``) and a column key computed here compare equal.
MAX_MATCH_KEY_CHARS = 256
# Generic column names that match only in their object-qualified form: a column ``id`` of the
# object ``customer`` (or ``customers``: the object's name is singularised like any key's last
# word) is ``customer id`` and matches only a term named or synonymised "Customer ID".
RESERVED_COLUMN_KEYS = frozenset({"id", "name", "status", "code"})
# The audited "intentionally not bound" marker, kept in the author's bytes as one entry of the
# property's ``customProperties`` (valid ODCS 3.1 and 3.2 ``CustomProperty``); a ``description``
# may carry the reason.
OPT_OUT_PROPERTY = "glossaryBinding"
OPT_OUT_VALUE = "intentionallyUnbound"


class ColumnMatchKey(NamedTuple):
    """One column's matching key: the property pointer, the key and whether it is qualified."""

    pointer: str
    key: str
    qualified: bool


def match_key(text: str) -> str:
    """``normalise_name`` cut to :data:`MAX_MATCH_KEY_CHARS`; ``""`` for a name too long to key."""
    try:
        return normalise_name(text)[:MAX_MATCH_KEY_CHARS].rstrip()
    except ValueError:
        return ""


def column_match_keys(document: Any) -> list[ColumnMatchKey]:
    """The matching key of every named schema property of ``document``, in document order.

    A column's key is :func:`match_key` of its name. A reserved key (:data:`RESERVED_COLUMN_KEYS`)
    is replaced by the key of ``"<owner> <name>"``, where the owner is the nearest named ancestor
    (the parent property, else the schema object), and marked ``qualified``. The owner goes in as
    its own key, so the plural rule singularises its last word too: a column ``id`` of the object
    ``orders`` is ``order id``. A reserved column with no usable owner yields nothing. A property
    without a usable name yields nothing.
    """
    out: list[ColumnMatchKey] = []
    for pointer, prop, owner in _walk(document):
        name = _property_name(prop)
        if name is None:
            continue
        key = match_key(name)
        if not key:
            continue
        if key not in RESERVED_COLUMN_KEYS:
            out.append(ColumnMatchKey(pointer, key, False))
            continue
        owner_key = match_key(owner) if owner is not None else ""
        if not owner_key:
            continue
        qualified = match_key(f"{owner_key} {name}")
        if qualified and qualified not in RESERVED_COLUMN_KEYS:
            out.append(ColumnMatchKey(pointer, qualified, True))
    return out


def is_opted_out(prop: Any) -> bool:
    """Whether a schema property carries the "intentionally not bound" marker.

    True only for a ``customProperties`` entry whose ``property`` is :data:`OPT_OUT_PROPERTY` and
    whose ``value`` is :data:`OPT_OUT_VALUE`, both exactly.
    """
    if not isinstance(prop, dict):
        return False
    entries = prop.get("customProperties")
    if not isinstance(entries, list):
        return False
    return any(
        isinstance(entry, dict)
        and entry.get("property") == OPT_OUT_PROPERTY
        and entry.get("value") == OPT_OUT_VALUE
        for entry in entries
    )
