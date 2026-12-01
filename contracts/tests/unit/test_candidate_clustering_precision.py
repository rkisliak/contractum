"""Clustering precision and recall on the labelled fixture (pairwise, against the gold labels).

The fixture ``fixtures/candidate_clusters.json`` was written before the thresholds were tuned:
gold clusters a steward would accept, generic and noise columns (gold null) and homonym traps
(id pairs that must never share a cluster). A predicted pair is correct when both columns carry
the same non-null gold label.
"""

from __future__ import annotations

import itertools
import json
from pathlib import Path
from typing import Any

import pytest
from dc_contracts.glossary.candidates import type_family
from dc_contracts.glossary.clustering import GENERIC_KEYS, Observation, canonical_key, cluster
from dc_contracts.glossary.keys import merged_abbreviations
from dc_odcs.terms import normalise_name

pytestmark = pytest.mark.unit

FIXTURE = Path(__file__).parent / "fixtures" / "candidate_clusters.json"
MIN_PRECISION = 0.90
MIN_RECALL = 0.70


def _load() -> dict[str, Any]:
    data: dict[str, Any] = json.loads(FIXTURE.read_text(encoding="utf-8"))
    return data


def _predicted_groups(data: dict[str, Any]) -> tuple[list[set[str]], dict[str, str]]:
    """Cluster the fixture; returns the observation ids per cluster and the gold labels."""
    abbreviations = merged_abbreviations(data["abbreviations"])
    rows = data["observations"]
    observations = []
    node_of: dict[str, tuple[str, str]] = {}
    for row in rows:
        key = normalise_name(row["name"])
        family = type_family(row["logical_type"], None)
        node_of[row["id"]] = (key, family)
        observations.append(
            Observation(
                key=key,
                spelling=row["name"],
                type_family=family,
                description=row.get("description"),
                sources=frozenset({row["id"]}),
            )
        )
    groups = []
    for item in cluster(observations, abbreviations):
        members = set(item.members)
        groups.append({oid for oid, node in node_of.items() if node in members})
    gold = {row["id"]: row["gold"] for row in rows}
    return groups, gold


def _pairs(groups: list[set[str]]) -> set[frozenset[str]]:
    return {frozenset(pair) for group in groups for pair in itertools.combinations(group, 2)}


def test_fixture_shape() -> None:
    data = _load()
    rows = data["observations"]
    assert len(rows) >= 150
    assert len({row["gold"] for row in rows if row["gold"]}) >= 25
    assert sum(1 for row in rows if row["gold"] is None) >= 30
    assert len(data["traps"]) >= 10


def test_pairwise_precision_and_recall_on_the_fixture() -> None:
    data = _load()
    groups, gold = _predicted_groups(data)
    predicted = _pairs(groups)
    by_label: dict[str, set[str]] = {}
    for oid, label in gold.items():
        if label is not None:
            by_label.setdefault(label, set()).add(oid)
    expected = _pairs(list(by_label.values()))
    correct = predicted & expected
    precision = len(correct) / len(predicted) if predicted else 0.0
    recall = len(correct) / len(expected)
    wrong = sorted(sorted(pair) for pair in predicted - expected)[:10]
    message = (
        f"precision={precision:.3f} recall={recall:.3f} predicted={len(predicted)}"
        f" expected={len(expected)} correct={len(correct)} first wrong pairs={wrong}"
    )
    assert precision >= MIN_PRECISION, message
    assert recall >= MIN_RECALL, message


def test_no_homonym_trap_shares_a_cluster() -> None:
    data = _load()
    groups, _gold = _predicted_groups(data)
    for first, second in data["traps"]:
        assert not any(first in group and second in group for group in groups), (first, second)


def test_no_cluster_is_made_of_generic_keys_only() -> None:
    data = _load()
    abbreviations = merged_abbreviations(data["abbreviations"])
    generic = GENERIC_KEYS | {canonical_key(key, abbreviations) for key in GENERIC_KEYS}
    groups, _gold = _predicted_groups(data)
    names = {row["id"]: row["name"] for row in data["observations"]}
    for group in groups:
        keys = {canonical_key(normalise_name(names[oid]), abbreviations) for oid in group}
        assert not keys <= generic, keys
