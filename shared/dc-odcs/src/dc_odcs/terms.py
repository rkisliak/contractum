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
"""

from __future__ import annotations

import itertools
import unicodedata
from collections.abc import Mapping
from types import MappingProxyType
from typing import Literal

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
