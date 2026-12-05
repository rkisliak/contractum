"""Deterministic clustering of observed column names into glossary candidates (DETC-01).

Pure: no database, no clock, no randomness, no logging. The detector passes the observations of one
partition (one Organization, or ROOT) with that partition's merged abbreviation list, and files
the returned clusters. Steps:

1. Nodes: observations with the same (normalised key, type family) are one node; their sources
   merge. A node's canonical key (:func:`canonical_key`) replaces each word by the word its short
   form stands for (built-in plus the Organization list) and folds a few fixed phrases
   (:data:`CANONICAL_PHRASES`), so ``cust_email_addr`` and ``customerEmailAddress`` meet.
2. Exact links: nodes with the same (canonical key, type family) are joined.
3. Fuzzy links, only inside one known type family (``unknown`` joins exact canonical keys only):
   nodes are blocked by (type family, shared non-generic word), on at most
   :data:`MAX_BLOCK_WORDS` words of a key (the first in sorted order); a block above
   :data:`TOKEN_BLOCK_CAP` nodes is skipped. One call compares at most
   :data:`MAX_COMPARED_PAIRS` distinct pairs, which bounds its memory and run time; past that,
   no further fuzzy link is made and ``on_budget`` is called. A canonical key of one word of at most
   :data:`SHORT_TOKEN_CHARS` characters never takes a fuzzy link. A pair is joined when
   ``rapidfuzz.fuzz.token_sort_ratio`` of the canonical keys reaches :data:`NAME_THRESHOLD`; a pair
   in the grey zone (:data:`GREY_THRESHOLD` up to the name threshold) is joined only when both
   descriptions reach :data:`DESCRIPTION_THRESHOLD` with ``fuzz.token_set_ratio``. Every call
   passes ``score_cutoff``; the numpy matrix helpers are never used.
4. Union-find over the sorted nodes (the lower index is always the root). A component of more
   than :data:`MAX_CLUSTER_KEYS` nodes is split back into its exact canonical groups (the
   chaining guard), and a component whose canonical keys are all generic (:data:`GENERIC_KEYS`)
   is dropped, so ``id`` alone never becomes a candidate while ``customer id`` does.
5. Clusters are returned sorted by their members, so the output is the same for any input order.

Thresholds, tuned once on ``contracts/tests/unit/fixtures/candidate_clusters.json`` (192 labelled
columns, 34 gold clusters, 55 generic or noise columns, 14 homonym traps): name 90, grey zone
80, description 70. Measured pairwise precision 1.000 and recall 0.912 (the precision test
requires at least 0.90 and 0.70).
"""

from __future__ import annotations

from collections.abc import Callable, Iterable, Iterator, Mapping, Sequence
from dataclasses import dataclass
from itertools import combinations

from rapidfuzz import fuzz, utils

# Names that never form a candidate on their own (compared after canonicalisation as well).
GENERIC_KEYS = frozenset(
    {
        "id",
        "name",
        "code",
        "type",
        "status",
        "value",
        "description",
        "date",
        "time",
        "timestamp",
        "created at",
        "updated at",
        "created by",
        "updated by",
        "flag",
        "amount",
        "number",
        "count",
        "key",
        "comment",
        "notes",
        "note",
        "active",
        "deleted",
        "version",
        "source",
        "category",
        "label",
        "title",
        "text",
        "data",
    }
)
# Fixed phrase folds applied to canonical keys, longest first.
CANONICAL_PHRASES: tuple[tuple[str, str], ...] = (
    ("telephone number", "phone"),
    ("email address", "email"),
    ("phone number", "phone"),
    ("telephone", "phone"),
    ("e mail", "email"),
)
TOKEN_BLOCK_CAP = 200
# Words of one key that put it in a block, and the pairs one call may compare. Without them the
# compared pairs grow with nodes x words x TOKEN_BLOCK_CAP (about 90 bytes and 4 microseconds each).
MAX_BLOCK_WORDS = 8
MAX_COMPARED_PAIRS = 1_000_000
MAX_CLUSTER_KEYS = 25
SHORT_TOKEN_CHARS = 4
NAME_THRESHOLD = 90
GREY_THRESHOLD = 80
DESCRIPTION_THRESHOLD = 70
# Bounds of the canonical rewrite: rounds of abbreviation expansion and the key length.
MAX_CANONICAL_ROUNDS = 8
MAX_CANONICAL_CHARS = 1024
UNKNOWN_FAMILY = "unknown"


@dataclass(frozen=True)
class Observation:
    """One observed column: its normalised key, a spelling, its type family and sources."""

    key: str
    spelling: str
    type_family: str
    description: str | None = None
    sources: frozenset[str] = frozenset()


@dataclass(frozen=True)
class Cluster:
    """Nodes (key, type family) that stand for one meaning, with the union of their sources."""

    members: tuple[tuple[str, str], ...]
    sources: frozenset[str]


def _fold_phrases(text: str) -> str:
    padded = f" {text} "
    changed = True
    while changed:
        changed = False
        for phrase, replacement in CANONICAL_PHRASES:
            needle = f" {phrase} "
            if needle in padded:
                padded = padded.replace(needle, f" {replacement} ")
                changed = True
    return " ".join(padded.split())


def _one_round(key: str, abbreviations: Mapping[str, str]) -> str:
    expanded = " ".join(abbreviations.get(word, word) for word in key.split())
    return _fold_phrases(expanded)


def canonical_key(key: str, abbreviations: Mapping[str, str]) -> str:
    """The comparison form of a normalised key: abbreviations expanded, phrases folded.

    ``abbreviations`` maps a normalised short form to its normalised word or words (the merged
    built-in and Organization list); nothing else is read. The rewrite runs to a fixed point, so
    the result is idempotent, and a cycle in the list ends on the smallest key of the cycle. A
    list that keeps rewriting stops after :data:`MAX_CANONICAL_ROUNDS` rounds or before the key
    passes :data:`MAX_CANONICAL_CHARS`.
    """
    trail = [key]
    current = key
    for _ in range(MAX_CANONICAL_ROUNDS):
        following = _one_round(current, abbreviations)
        if following == current or len(following) > MAX_CANONICAL_CHARS:
            return current
        if following in trail:
            return min(trail[trail.index(following) :])
        trail.append(following)
        current = following
    return current


@dataclass
class _Node:
    key: str
    family: str
    spelling: str
    description: str | None
    sources: set[str]


def _nodes(observations: Iterable[Observation]) -> list[_Node]:
    by_node: dict[tuple[str, str], _Node] = {}
    for item in observations:
        node = by_node.get((item.key, item.type_family))
        description = item.description.strip() if item.description else None
        if node is None:
            by_node[(item.key, item.type_family)] = _Node(
                item.key, item.type_family, item.spelling, description or None, set(item.sources)
            )
            continue
        node.spelling = min(node.spelling, item.spelling)
        if description and (node.description is None or description < node.description):
            node.description = description
        node.sources |= item.sources
    return [by_node[pair] for pair in sorted(by_node)]


class _UnionFind:
    def __init__(self, size: int) -> None:
        self._parent = list(range(size))

    def find(self, index: int) -> int:
        root = index
        while self._parent[root] != root:
            root = self._parent[root]
        while self._parent[index] != root:
            self._parent[index], index = root, self._parent[index]
        return root

    def union(self, first: int, second: int) -> None:
        a, b = self.find(first), self.find(second)
        if a != b:
            self._parent[max(a, b)] = min(a, b)


def _linked(first: str, second: str, desc_first: str | None, desc_second: str | None) -> bool:
    score = fuzz.token_sort_ratio(first, second, score_cutoff=GREY_THRESHOLD)
    if score >= NAME_THRESHOLD:
        return True
    if not score or desc_first is None or desc_second is None:
        return False
    lifted = fuzz.token_set_ratio(
        desc_first,
        desc_second,
        processor=utils.default_process,
        score_cutoff=DESCRIPTION_THRESHOLD,
    )
    return lifted >= DESCRIPTION_THRESHOLD


def _is_short(canonical: str) -> bool:
    return " " not in canonical and len(canonical) <= SHORT_TOKEN_CHARS


def _fuzzy_pairs(blocks: Mapping[tuple[str, str], list[int]]) -> Iterator[tuple[int, int]]:
    """Each pair of nodes that shares a block, once, in block order."""
    seen: set[tuple[int, int]] = set()
    for block in (blocks[name] for name in sorted(blocks)):
        if len(block) > TOKEN_BLOCK_CAP:
            continue
        for first, second in combinations(block, 2):
            pair = (first, second) if first < second else (second, first)
            if pair not in seen:
                seen.add(pair)
                yield first, second


def _exact_groups(
    nodes: Sequence[_Node], canonical: Sequence[str], links: _UnionFind
) -> dict[tuple[str, str], list[int]]:
    """The node indexes per (canonical key, family), each group linked into one component."""
    groups: dict[tuple[str, str], list[int]] = {}
    for index, node in enumerate(nodes):
        groups.setdefault((canonical[index], node.family), []).append(index)
    for members in groups.values():
        for index in members[1:]:
            links.union(members[0], index)
    return groups


def _word_blocks(
    groups: Mapping[tuple[str, str], list[int]], generic_words: set[str]
) -> dict[tuple[str, str], list[int]]:
    """The group representatives per (family, shared non-generic word)."""
    blocks: dict[tuple[str, str], list[int]] = {}
    for (text, family), members in sorted(groups.items()):
        if family == UNKNOWN_FAMILY or _is_short(text):
            continue
        for word in sorted(set(text.split()) - generic_words)[:MAX_BLOCK_WORDS]:
            blocks.setdefault((family, word), []).append(members[0])
    return blocks


def _components(canonical: Sequence[str], links: _UnionFind) -> list[list[int]]:
    """The linked components; one over the key cap is split back into its canonical groups."""
    components: dict[int, list[int]] = {}
    for index in range(len(canonical)):
        components.setdefault(links.find(index), []).append(index)
    parts: list[list[int]] = []
    for members in components.values():
        if len(members) <= MAX_CLUSTER_KEYS:
            parts.append(members)
            continue
        split: dict[str, list[int]] = {}
        for index in members:
            split.setdefault(canonical[index], []).append(index)
        parts.extend(split.values())
    return parts


def cluster(
    observations: Sequence[Observation],
    abbreviations: Mapping[str, str],
    on_budget: Callable[[], None] | None = None,
) -> list[Cluster]:
    """Group observations into candidate clusters (see the module docstring).

    ``on_budget`` is called once when :data:`MAX_COMPARED_PAIRS` stops the fuzzy comparison.
    """
    nodes = _nodes(observations)
    canonical = [canonical_key(node.key, abbreviations) for node in nodes]
    generic = GENERIC_KEYS | {canonical_key(key, abbreviations) for key in GENERIC_KEYS}
    generic_words = {key for key in generic if " " not in key}
    links = _UnionFind(len(nodes))

    # Exact canonical groups: one representative (the lowest index) per (canonical, family).
    groups = _exact_groups(nodes, canonical, links)
    # Fuzzy links between representatives, blocked by (family, shared non-generic word).
    blocks = _word_blocks(groups, generic_words)
    described = {members[0]: _group_description(nodes, members) for members in groups.values()}
    for count, (first, second) in enumerate(_fuzzy_pairs(blocks)):
        if count >= MAX_COMPARED_PAIRS:
            if on_budget is not None:
                on_budget()
            break
        if _linked(canonical[first], canonical[second], described[first], described[second]):
            links.union(first, second)

    parts = _components(canonical, links)
    clusters = [
        Cluster(
            members=tuple(sorted((nodes[i].key, nodes[i].family) for i in part)),
            sources=frozenset(source for i in part for source in nodes[i].sources),
        )
        for part in parts
        if not {canonical[i] for i in part} <= generic
    ]
    return sorted(clusters, key=lambda item: item.members)


def _group_description(nodes: Sequence[_Node], members: Sequence[int]) -> str | None:
    """The smallest description of an exact canonical group, or ``None`` when it has none."""
    found = [text for i in members if (text := nodes[i].description)]
    return min(found) if found else None
