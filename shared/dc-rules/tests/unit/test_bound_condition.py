"""`ExpressionEngine.bind`: the job-wide bindings are built once per rule, not per matched node.

`cel-expr-python` converts a referenced binding (``refs``, ``contract``) once per activation, so
rebuilding the activation per node made a rule over ``refs.terms`` quadratic in bound columns.
These tests pin that `evaluate_rule` binds once per rule, that the per-node path is only used for
results that are not true or false, and that a bound evaluation always answers exactly what a
separate `evaluate` call answers (every error code included).
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

import pytest
from dc_rules import cel_engine
from dc_rules.cel_engine import CelEngine
from dc_rules.evaluator import evaluate_rule
from dc_rules.model import RuleDef
from dc_rules.normalize import normalize_document
from dc_rules.ports import BoundCondition, ErrorCode, Limits, RuleCompileError
from dc_rules.targets import JsonPathTargeter

pytestmark = pytest.mark.unit

TARGETER = JsonPathTargeter()

TERM_LOOKUP = (
    "has(this.term) && this.term in refs.terms && refs.terms[this.term].state == 'approved'"
)


def make_rule(condition: str, target: str = "$.schema[*].properties[*]") -> RuleDef:
    return RuleDef.model_validate(
        {
            "key": "bound-rule",
            "target": target,
            "condition": condition,
            "severity": "error",
            "message": "Bound rule.",
            "fixtures": {"pass": [{"document": {}}], "fail": [{"document": {}}]},
        }
    )


def bound_document(columns: int) -> dict[str, Any]:
    properties = [{"name": f"c{i}", "term": f"t{i}"} for i in range(columns)]
    return {"schema": [{"name": "orders", "properties": properties}]}


def cel2_bindings(columns: int, *, approved: bool = True) -> dict[str, Any]:
    state = "approved" if approved else "deprecated"
    terms = {f"t{i}": {"state": state} for i in range(columns)}
    return {"previous": None, "changes": [], "refs": {"terms": terms}}


class CountingEngine(CelEngine):
    """The real engine, counting how often bindings are built and the per-node path runs."""

    def __init__(self) -> None:
        super().__init__()
        self.binds = 0
        self.evaluations = 0

    def bind(self, compiled: Any, shared: Mapping[str, Any]) -> BoundCondition:
        self.binds += 1
        return super().bind(compiled, shared)

    def evaluate(self, compiled: Any, bindings: Mapping[str, Any]) -> bool | ErrorCode:
        self.evaluations += 1
        return super().evaluate(compiled, bindings)


def run(engine: CelEngine, rule: RuleDef, columns: int, *, approved: bool = True) -> Any:
    return evaluate_rule(
        rule,
        engine.compile(rule.condition, "cel-2"),
        TARGETER.compile(rule.target),
        bound_document(columns),
        {"operation": "publish"},
        engine=engine,
        targeter=TARGETER,
        limits=Limits(),
        extra_bindings=cel2_bindings(columns, approved=approved),
    )


def test_the_bindings_are_built_once_per_rule_however_many_nodes_match(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    activations = 0
    original = cel_engine._SharedActivation.__init__

    def counting_init(self: Any, *args: Any, **kwargs: Any) -> None:
        nonlocal activations
        activations += 1
        original(self, *args, **kwargs)

    monkeypatch.setattr(cel_engine._SharedActivation, "__init__", counting_init)
    engine = CountingEngine()
    result = run(engine, make_rule(TERM_LOOKUP), 300)
    assert (result.outcome, result.matched) == ("pass", 300)
    assert engine.binds == 1
    assert activations == 1
    assert engine.evaluations == 0  # no node rebuilt the bindings


def test_failing_nodes_are_answered_by_the_shared_activation_too() -> None:
    engine = CountingEngine()
    result = run(engine, make_rule(TERM_LOOKUP), 50, approved=False)
    assert (result.outcome, len(result.findings)) == ("fail", 50)
    assert engine.binds == 1
    assert engine.evaluations == 0


def test_an_erroring_node_is_decided_by_the_per_node_path_with_the_same_code() -> None:
    engine = CountingEngine()
    result = run(engine, make_rule("refs.terms[this.term].missing == 1"), 3)
    assert result.outcome == "error"
    assert [f.error_code for f in result.findings] == ["no_such_key"] * 3
    assert engine.evaluations == 3


PARITY_CASES: list[tuple[str, Any]] = [
    ("this.xs.all(x, x >= 0)", {"xs": list(range(9_999))}),
    ("this.xs.all(x, x >= 0)", {"xs": list(range(10_000))}),
    ("this.a.y == 1", {"a": {}}),
    ("has(this.a.y)", {"a": {}}),
    ("this.s + 1 == 2", {"s": "x"}),
    ("this.n / 0 == 1", {"n": 1}),
    ("this.s.matches('[') ", {"s": "x"}),
    ("this", {"n": 1}),
    ("this.xs[5] == 1", {"xs": [1]}),
    ("true", {"n": 2**70}),  # ``this`` is never read, so its conversion never fails
    ("this.n == 1", {"n": 2**70}),
    ("[1, 2].all(this, this > 0) && this.k == 'v'", {"k": "v"}),
    ("this.k == 'v' // a trailing line comment", {"k": "v"}),
    ("cel.bind(this, 1, this == 1)", {"k": "v"}),
    ("refs.terms['t1'].state == 'approved' && previous == null", {}),
    ("changes.size() == 0 && ctx.operation == 'publish' && contract.kind == 'x'", {}),
    ("dc.type_coherent(this.l, this.p)", {"l": "integer", "p": "varchar"}),
    ("(" * 30 + "this.k == 'v'" + ")" * 30, {"k": "v"}),  # wrapped form is over the depth limit
]


@pytest.fixture
def always_shared(monkeypatch: pytest.MonkeyPatch) -> None:
    """Take the shared activation for every condition, not only those naming a job binding."""
    monkeypatch.setattr(cel_engine, "_reads_job_binding", lambda source: True)


@pytest.mark.usefixtures("always_shared")
@pytest.mark.parametrize(("condition", "this"), PARITY_CASES)
def test_a_bound_evaluation_answers_exactly_what_a_separate_evaluation_answers(
    condition: str, this: Any
) -> None:
    engine = CelEngine()
    compiled = engine.compile(condition, "cel-2")
    shared = {
        "contract": {"kind": "x"},
        "ctx": {"operation": "publish"},
        **cel2_bindings(3),
    }
    expected = engine.evaluate(compiled, {"this": this, **shared})
    bound = engine.bind(compiled, shared)
    assert bound.evaluate(this) == expected
    assert bound.evaluate(this) == expected  # reusing the activation changes nothing


def test_the_parity_cases_cover_both_answers_and_errors() -> None:
    engine = CelEngine()
    shared = {"contract": {"kind": "x"}, "ctx": {"operation": "publish"}, **cel2_bindings(3)}
    answers = {
        engine.evaluate(engine.compile(c, "cel-2"), {"this": t, **shared}) for c, t in PARITY_CASES
    }
    assert {True, False, "budget_exceeded", "no_such_key", "not_boolean"} <= answers


def test_nodes_are_evaluated_independently_on_one_activation() -> None:
    engine = CountingEngine()
    bound = engine.bind(
        engine.compile("this.k == 'v' && 't0' in refs.terms", "cel-2"), cel2_bindings(1)
    )
    assert [bound.evaluate({"k": v}) for v in ("v", "w", "v")] == [True, False, True]
    assert engine.evaluations == 0


def test_a_cel_1_rule_binds_without_the_cel_2_names() -> None:
    engine = CountingEngine()
    compiled = engine.compile("this.k == contract.k && ctx.folder_kind == 'team'")
    bound = engine.bind(compiled, {"contract": {"k": "v"}, "ctx": {"folder_kind": "team"}})
    assert bound.evaluate({"k": "v"}) is True
    assert engine.evaluations == 0


@pytest.mark.parametrize(
    ("condition", "shared_path"),
    [
        ("this.k == 'v'", False),
        ("this.refs == 'x' && this.contract == 'y'", False),
        ("this.k == 'refs' && \"previous\" != this.k", False),
        ("ctx.folder_kind == 'team'", False),
        ("'t0' in refs.terms", True),
        ("contract.kind == 'x'", True),
        ("previous == null", True),
        ("changes.size() == 0", True),
    ],
)
def test_only_a_condition_naming_a_job_binding_takes_the_shared_activation(
    condition: str, shared_path: bool
) -> None:
    # Handing ``this`` back from a function costs more than binding it as a variable, so a rule
    # that reads only ``this`` and ``ctx`` keeps the per-node path.
    engine = CountingEngine()
    shared = {"contract": {"kind": "x"}, "ctx": {"folder_kind": "team"}, **cel2_bindings(1)}
    bound = engine.bind(engine.compile(condition, "cel-2"), shared)
    bound.evaluate({"k": "v", "refs": "x", "contract": "y"})
    assert engine.evaluations == (0 if shared_path else 1)


def test_the_internal_node_function_is_not_part_of_either_surface() -> None:
    engine = CelEngine()
    for dsl_version in ("cel-1", "cel-2"):
        with pytest.raises(RuleCompileError) as caught:
            engine.compile("__dc_this() == null", dsl_version)
        assert caught.value.code == "compile_error"


def test_a_foreign_program_and_a_shared_this_keep_the_per_node_path() -> None:
    engine = CountingEngine()
    compiled = engine.compile("this == 1", "cel-2")
    assert engine.bind(compiled.program, {}).evaluate(1) is True
    assert engine.bind(compiled, {"this": 2}).evaluate(1) is False  # shared wins, as before
    assert engine.evaluations == 2


def test_the_compiled_size_is_the_size_of_the_authors_program() -> None:
    engine = CelEngine()
    compiled = engine.compile("this.k == 'v'", "cel-2")
    engine.bind(compiled, {})
    assert engine.compiled_size(compiled) == len(compiled.program.serialize())


def test_large_bound_contracts_reuse_one_conversion_of_refs() -> None:
    # 1000 bound columns against 1000 terms: one bind, no per-node rebuild.
    engine = CountingEngine()
    result = run(engine, make_rule(TERM_LOOKUP), 1000)
    assert (result.outcome, result.matched) == ("pass", 1000)
    assert (engine.binds, engine.evaluations) == (1, 0)


def test_normalised_out_of_range_integers_evaluate_on_the_shared_path() -> None:
    engine = CountingEngine()
    compiled = engine.compile("this.n > 1.0 && refs.big > 1.0", "cel-2")
    bound = engine.bind(compiled, {"refs": normalize_document({"big": 2**70})})
    assert bound.evaluate(normalize_document({"n": 2**70})) is True
    assert engine.evaluations == 0
