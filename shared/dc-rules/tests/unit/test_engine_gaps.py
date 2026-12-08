"""Bound conditions that keep the per-node path, and the worker module run as a program."""

from __future__ import annotations

import io
import runpy
import sys
from typing import Any

import pytest
from dc_rules import cel_engine
from dc_rules.cel_engine import CelEngine

pytestmark = pytest.mark.unit

SHARED: dict[Any, Any] = {"contract": {"k": "v"}, "previous": None, "changes": [], "refs": {}}


def test_a_rule_whose_wrapped_form_is_over_the_parser_depth_keeps_the_per_node_path() -> None:
    engine = CelEngine()
    # Compiles on its own, but the shared-activation wrapper adds two levels past the limit.
    expression = "(" * 31 + "contract.k == 'v'" + ")" * 31
    compiled = engine.compile(expression, "cel-2")
    bound = engine.bind(compiled, SHARED)
    assert isinstance(bound, cel_engine._PerNode)
    assert compiled.wrap_tried is True
    assert compiled.wrapped is None
    assert bound.evaluate({}) is True
    # The failed wrap is remembered: a second bind does not compile it again.
    assert isinstance(engine.bind(compiled, SHARED), cel_engine._PerNode)


def test_a_shared_activation_the_engine_refuses_to_build_keeps_the_per_node_path() -> None:
    engine = CelEngine()
    compiled = engine.compile("contract.k == 'v'", "cel-2")
    # The engine takes only text names; any other key fails while the activation is built.
    bound = engine.bind(compiled, {**SHARED, 1: 2})
    assert isinstance(bound, cel_engine._PerNode)
    with pytest.raises(TypeError):
        bound.evaluate({})


class Resource:
    """Stands in for ``resource`` so running the worker never changes the test process limits."""

    RLIMIT_AS = 9
    RLIMIT_CORE = 4
    RLIMIT_CPU = 0
    RLIM_INFINITY = -1

    def setrlimit(self, which: int, limits: tuple[int, int]) -> None:
        return None

    def getrlimit(self, which: int) -> tuple[int, int]:
        return (-1, -1)


def test_running_the_worker_module_as_a_program_exits_zero_on_end_of_input(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    out: Any = io.StringIO()
    monkeypatch.setitem(sys.modules, "resource", Resource())
    monkeypatch.delitem(sys.modules, "dc_rules.worker")  # run as a script: no "already imported"
    monkeypatch.setattr(sys, "argv", ["dc_rules.worker", "--cpu-limit-s", "3"])
    monkeypatch.setattr(sys, "stdin", io.StringIO(""))
    monkeypatch.setattr(sys, "stdout", out)
    monkeypatch.setattr(sys, "stderr", io.StringIO())
    with pytest.raises(SystemExit) as caught:
        runpy.run_module("dc_rules.worker", run_name="__main__")
    assert caught.value.code == 0
