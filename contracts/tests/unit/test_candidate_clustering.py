"""Candidate clustering: canonical keys, the stoplist, type blocking and determinism."""

from __future__ import annotations

import pytest
from dc_contracts.glossary import clustering
from dc_contracts.glossary.candidates import type_family
from dc_contracts.glossary.clustering import (
    GENERIC_KEYS,
    MAX_CLUSTER_KEYS,
    Cluster,
    Observation,
    canonical_key,
    cluster,
)
from dc_contracts.glossary.keys import merged_abbreviations
from dc_odcs.terms import normalise_name

pytestmark = pytest.mark.unit

ABBREVIATIONS = merged_abbreviations({"po": "purchase order", "clnt": "client"})


def _obs(
    spelling: str,
    logical: str | None = "string",
    source: str = "s1",
    description: str | None = None,
) -> Observation:
    return Observation(
        key=normalise_name(spelling),
        spelling=spelling,
        type_family=type_family(logical, None),
        description=description,
        sources=frozenset({source}),
    )


def _keys(clusters: list[Cluster]) -> list[set[str]]:
    return [{key for key, _family in item.members} for item in clusters]


def test_canonical_key_expands_abbreviations_across_spelling_styles() -> None:
    assert canonical_key("acct nbr", ABBREVIATIONS) == "account number"
    assert canonical_key(normalise_name("cust_email_addr"), ABBREVIATIONS) == canonical_key(
        normalise_name("customerEmailAddress"), ABBREVIATIONS
    )
    assert canonical_key(normalise_name("cust_email"), ABBREVIATIONS) == canonical_key(
        normalise_name("customer_email_addr"), ABBREVIATIONS
    )


def test_canonical_key_folds_the_fixed_phrases() -> None:
    assert canonical_key("customer email address", ABBREVIATIONS) == "customer email"
    assert canonical_key("phone nbr", ABBREVIATIONS) == "phone"
    assert canonical_key("contact telephone number", ABBREVIATIONS) == "contact phone"
    assert canonical_key("e mail", ABBREVIATIONS) == "email"


def test_canonical_key_expands_a_multi_word_abbreviation() -> None:
    assert canonical_key("po nbr", ABBREVIATIONS) == "purchase order number"


@pytest.mark.parametrize(
    "spelling",
    ["cust_email_addr", "po_num", "txn_ts", "phone_nbr", "customer.id", "AcctNum", "", "x"],
)
def test_canonical_key_is_idempotent(spelling: str) -> None:
    once = canonical_key(normalise_name(spelling), ABBREVIATIONS)
    assert canonical_key(once, ABBREVIATIONS) == once


def test_canonical_key_stops_on_an_abbreviation_cycle() -> None:
    cyclic = {"aa": "bb", "bb": "aa"}
    first = canonical_key("aa total", cyclic)
    assert first == canonical_key("bb total", cyclic)
    assert canonical_key(first, cyclic) == first


def test_canonical_key_reads_only_the_mapping_it_is_given() -> None:
    assert canonical_key("clnt name", ABBREVIATIONS) == "client name"
    assert canonical_key("clnt name", merged_abbreviations({})) == "clnt name"


def test_generic_names_alone_never_form_a_cluster() -> None:
    observations = [
        _obs(name, logical, source=f"s{index}")
        for index, (name, logical) in enumerate(
            [
                ("id", "integer"),
                ("ID", "integer"),
                ("Id", "integer"),
                ("name", "string"),
                ("Name", "string"),
                ("created_at", "timestamp"),
                ("createdAt", "timestamp"),
                ("dt", "date"),
                ("date", "date"),
                ("amt", "number"),
                ("amount", "number"),
            ]
        )
    ]
    assert cluster(observations, ABBREVIATIONS) == []
    assert {"id", "name", "status", "type", "code", "value", "created at"} <= GENERIC_KEYS


def test_a_qualified_generic_name_survives() -> None:
    observations = [
        _obs("customer_id", "integer", source="a"),
        _obs("custId", "integer", source="b"),
        _obs("id", "integer", source="c"),
    ]
    result = cluster(observations, ABBREVIATIONS)
    assert _keys(result) == [{"customer id", "cust id"}]
    assert result[0].sources == frozenset({"a", "b"})


def test_type_families_never_share_a_cluster() -> None:
    observations = [
        _obs("order_status", "string", source="a"),
        _obs("orderStatus", "string", source="b"),
        _obs("order_status", "integer", source="c"),
        _obs("OrderStatus", "integer", source="d"),
    ]
    result = cluster(observations, ABBREVIATIONS)
    assert len(result) == 2
    for item in result:
        assert len({family for _key, family in item.members}) == 1


def test_unknown_family_groups_only_exact_canonical_keys() -> None:
    known = [_obs("currency_code", "string", "a"), _obs("currency_cd", "string", "b")]
    assert _keys(cluster(known, ABBREVIATIONS)) == [{"currency code", "currency cd"}]
    unknown = [
        _obs("currency_code", None, "a"),
        _obs("currency_cd", None, "b"),
        _obs("cust_email", None, "c"),
        _obs("customerEmail", None, "d"),
    ]
    assert sorted(map(sorted, _keys(cluster(unknown, ABBREVIATIONS)))) == [
        ["currency cd"],
        ["currency code"],
        ["cust email", "customer email"],
    ]


def test_a_single_short_token_clusters_only_on_canonical_equality(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # Thresholds low enough that "rate" would score into "interest rate" without the rule.
    monkeypatch.setattr(clustering, "NAME_THRESHOLD", 40)
    monkeypatch.setattr(clustering, "GREY_THRESHOLD", 40)
    observations = [
        _obs("rate", "number", "a"),
        _obs("rates", "number", "b"),
        _obs("interest_rate", "number", "c"),
        _obs("loan_interest_rate", "number", "d"),
    ]
    assert sorted(map(sorted, _keys(cluster(observations, ABBREVIATIONS)))) == [
        ["interest rate", "loan interest rate"],
        ["rate"],
    ]


def test_descriptions_lift_only_a_grey_zone_pair() -> None:
    plain = [_obs("unit_price", "number", "a"), _obs("unit_prc", "number", "b")]
    assert len(cluster(plain, ABBREVIATIONS)) == 2
    described = [
        _obs("unit_price", "number", "a", "Price of one unit"),
        _obs("unit_prc", "number", "b", "Price of one unit"),
    ]
    assert len(cluster(described, ABBREVIATIONS)) == 1
    far = [
        _obs("interest_rate", "number", "a", "Annual rate"),
        _obs("conversion_rate", "number", "b", "Annual rate"),
    ]
    assert len(cluster(far, ABBREVIATIONS)) == 2


def test_the_chaining_guard_splits_an_oversized_component() -> None:
    count = MAX_CLUSTER_KEYS + 5
    observations = [_obs(f"customer_email_{n}", "string", f"s{n}") for n in range(count)]
    result = cluster(observations, ABBREVIATIONS)
    assert len(result) == count
    assert all(len(item.members) <= MAX_CLUSTER_KEYS for item in result)


def test_output_is_identical_for_any_input_order() -> None:
    names = [
        "cust_email",
        "customerEmail",
        "customer_email_addr",
        "acct_nbr",
        "accountNumber",
        "account_no",
        "id",
        "order_dt",
        "orderDate",
        "po_number",
        "purchase_order_number",
        "currency_code",
        "currency_cd",
        "rate",
    ]
    observations = [_obs(name, "string", f"s{index}") for index, name in enumerate(names)]
    expected = cluster(observations, ABBREVIATIONS)
    assert expected == sorted(expected, key=lambda item: item.members)
    for shift in range(len(observations)):
        rotated = observations[shift:] + observations[:shift]
        assert cluster(rotated, ABBREVIATIONS) == expected
        assert cluster(rotated[::-1], ABBREVIATIONS) == expected


def test_observations_of_one_key_merge_their_sources() -> None:
    observations = [_obs("customer_id", "integer", "a"), _obs("customer_id", "integer", "b")]
    [only] = cluster(observations, ABBREVIATIONS)
    assert only.members == (("customer id", "integer"),)
    assert only.sources == frozenset({"a", "b"})


def test_canonical_key_is_bounded_on_a_long_chain_or_a_growing_list() -> None:
    chain = {f"w{n}": f"w{n + 1}" for n in range(clustering.MAX_CANONICAL_ROUNDS + 2)}
    assert canonical_key("w0", chain) == f"w{clustering.MAX_CANONICAL_ROUNDS}"
    growing = {"ab": "ab ab"}
    assert len(canonical_key("ab", growing)) <= clustering.MAX_CANONICAL_CHARS


def test_an_oversized_block_takes_no_fuzzy_link(monkeypatch: pytest.MonkeyPatch) -> None:
    observations = [_obs("currency_code", "string", "a"), _obs("currency_cd", "string", "b")]
    monkeypatch.setattr(clustering, "TOKEN_BLOCK_CAP", 1)
    assert len(cluster(observations, ABBREVIATIONS)) == 2


def test_union_find_keeps_the_lowest_index_as_root_and_compresses_paths() -> None:
    links = clustering._UnionFind(4)
    links.union(2, 3)
    links.union(1, 2)
    links.union(0, 1)
    assert [links.find(index) for index in (3, 2, 1, 0)] == [0, 0, 0, 0]


def _wordy(count: int, words: int = 10) -> list[Observation]:
    """``count`` keys of ``words`` words each, drawn so that many keys share many words."""
    vocabulary = [f"alpha{chr(97 + n // 26)}{chr(97 + n % 26)}x" for n in range(words * 3)]
    return [
        Observation(
            key=" ".join(
                vocabulary[(i * 7 + j * (i % 11 + 1)) % len(vocabulary)] for j in range(words)
            ),
            spelling=f"k{i}",
            type_family="string",
            sources=frozenset({"s1"}),
        )
        for i in range(count)
    ]


def _count_comparisons(monkeypatch: pytest.MonkeyPatch) -> list[tuple[str, str]]:
    compared: list[tuple[str, str]] = []

    def linked(first: str, second: str, *_: object) -> bool:
        compared.append((first, second))
        return False

    monkeypatch.setattr(clustering, "_linked", linked)
    return compared


def test_the_compared_pairs_of_one_call_are_bounded(monkeypatch: pytest.MonkeyPatch) -> None:
    compared = _count_comparisons(monkeypatch)
    monkeypatch.setattr(clustering, "MAX_COMPARED_PAIRS", 500)
    reached: list[None] = []
    observations = _wordy(150)

    result = cluster(observations, {}, lambda: reached.append(None))

    assert len(compared) == 500
    assert reached == [None]
    # Every key is still grouped: the budget only stops further fuzzy links.
    assert sum(len(item.members) for item in result) == len({o.key for o in observations})


def test_under_the_budget_nothing_is_reported(monkeypatch: pytest.MonkeyPatch) -> None:
    compared = _count_comparisons(monkeypatch)
    reached: list[None] = []

    cluster(_wordy(20), {}, lambda: reached.append(None))

    assert 0 < len(compared) <= 20 * 19 // 2
    assert len(set(compared)) == len(compared)
    assert reached == []


def test_only_the_first_words_of_a_long_key_block_it(monkeypatch: pytest.MonkeyPatch) -> None:
    compared = _count_comparisons(monkeypatch)

    def key(prefix: str) -> str:
        own = [f"{prefix}{letter}word" for letter in "abcdefgh"]
        return " ".join([*own, "zulushared"])

    cluster(
        [Observation(key=key(p), spelling=p, type_family="string") for p in ("kilo", "lima")], {}
    )

    assert compared == []
