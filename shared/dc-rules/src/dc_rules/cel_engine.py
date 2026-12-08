"""`ExpressionEngine` adapter over cel-expr-python (the cel-1 and cel-2 surfaces, D-136, D-152).

cel-1 binds ``this``, ``contract`` and ``ctx``; cel-2 adds ``previous``, ``changes`` and ``refs``.
Each is its own environment because the engine rejects an undeclared identifier at compile time,
which keeps a cel-1 rule set evaluating exactly as it always did.

Two error channels, mapped differently:

* compile: every failure of the engine's compile step is a ``RuleCompileError("compile_error")``
  regardless of text (syntax, undeclared identifier such as ``previous``, unknown function such
  as ``now()``, parser recursion limit, codepoint limit); a concrete non-bool return type is
  ``not_boolean``. ``map_engine_text`` is never used at compile time.
* evaluation: an engine error arrives either as a returned ERROR value or as a raised
  ``RuntimeError`` (the iteration budget). Both map through ``map_engine_text``.

Job-wide bindings. The engine converts a referenced binding (``refs``, ``contract``, ...) into
its own values once per activation, and an activation cannot take ``this`` separately. So
``bind`` builds one activation per rule with the job-wide bindings and supplies ``this`` per node
through an internal function, in a second compile of the same text wrapped as
``cel.bind(this, <node>(), (...))``. That internal environment is never used to check what an
author wrote. The fast path answers only ``true`` or ``false``: any other result, and any rule the
wrapped form cannot compile, is decided by the per-node ``evaluate`` exactly as before. A
condition that names no job-wide binding keeps the per-node path too: handing ``this`` back from a
function costs more than binding it as a variable, so only a rule that reads ``contract``,
``previous``, ``changes`` or ``refs`` gains.

This module is the only one that imports ``cel_expr_python``.
"""

from __future__ import annotations

import re
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from importlib import metadata
from typing import Any

from cel_expr_python import cel
from cel_expr_python.ext import ext_bindings, ext_lists, ext_math, ext_optional, ext_strings

from dc_rules.functions import FUNCTIONS, DcFunction
from dc_rules.ports import BoundCondition, ErrorCode, ExpressionEngine, RuleCompileError

_DETAIL_CHARS = 300


def engine_version() -> str:
    """Versions of the library and both engines, for the pins recorded with every run."""
    parts = [
        f"dc-rules {metadata.version('dc-rules')}",
        f"cel-expr-python {metadata.version('cel-expr-python')}",
        f"python-jsonpath {metadata.version('python-jsonpath')}",
    ]
    return "; ".join(parts)


def map_engine_text(text: str) -> ErrorCode:
    """Map the engine's evaluation-time error text to an error code (engine-specific table)."""
    if "Iteration budget exceeded" in text:
        return "budget_exceeded"
    if "NOT_FOUND" in text:
        return "no_such_key"
    if "No matching overloads" in text:
        return "type_error"
    if "INVALID_ARGUMENT" in text:
        return "invalid_argument"
    return "engine_error"


CEL1_VARIABLES = ("this", "contract", "ctx")
CEL2_VARIABLES = (*CEL1_VARIABLES, "previous", "changes", "refs")

# The internal function that hands the matched node to a wrapped condition. It exists only in the
# internal environments, so an author's condition can never name it (the public compile rejects it).
_NODE_FUNCTION = "__dc_this"
_WRAP_HEAD = f"cel.bind(this, {_NODE_FUNCTION}(), (\n"
_WRAP_TAIL = "\n))"  # the newline ends a trailing line comment of the author's text

# A string literal (optionally raw), so a name inside one is not counted, and a job-wide binding
# named as a bare identifier. Only a cost heuristic: a wrong answer changes speed, never a result.
_STRING_LITERAL = re.compile(r"""[rR]?"(?:[^"\\\n]|\\.)*"|[rR]?'(?:[^'\\\n]|\\.)*'""")
_JOB_BINDING = re.compile(r"(?<![\w.])(?:contract|previous|changes|refs)(?!\w)", re.ASCII)


def _reads_job_binding(source: str) -> bool:
    """True when the condition names ``contract``, ``previous``, ``changes`` or ``refs``."""
    return _JOB_BINDING.search(_STRING_LITERAL.sub('""', source)) is not None


def _declare(function: DcFunction) -> Any:
    return cel.FunctionDecl(
        function.name,
        [
            cel.Overload(
                id=function.overload_id,
                return_type=cel.Type.BOOL,
                parameters=[cel.Type.STRING, cel.Type.STRING],
                impl=function.impl,
            )
        ],
    )


def _declare_node_function() -> Any:
    # No implementation here: each bound condition supplies its own in its activation.
    return cel.FunctionDecl(
        _NODE_FUNCTION,
        [cel.Overload(id=_NODE_FUNCTION, return_type=cel.Type.DYN, parameters=[])],
    )


def _new_env(
    variables: tuple[str, ...], functions: Sequence[DcFunction] = (), *, internal: bool = False
) -> Any:
    declared = [_declare(f) for f in functions]
    if internal:
        declared.append(_declare_node_function())
    return cel.NewEnv(
        variables={name: cel.Type.DYN for name in variables},
        functions=declared,
        extensions=[
            ext_strings.ExtStrings(),
            ext_optional.ExtOptional(),
            ext_lists.ExtLists(),
            ext_bindings.ExtBindings(),
            ext_math.ExtMath(),
        ],
    )


@dataclass(eq=False)
class CompiledCondition:
    """A compiled condition: the program the author's text compiled to, plus its source.

    ``wrapped`` is the same text compiled once, on first ``bind``, in the internal environment;
    ``None`` until then, and ``None`` for good when the wrapped form does not compile (for example
    at the parser's nesting limit), so that rule keeps the per-node path.
    """

    program: Any
    source: str
    dsl_version: str
    wrapped: Any = field(default=None, repr=False)
    wrap_tried: bool = field(default=False, repr=False)


def _program(compiled: Any) -> Any:
    return compiled.program if isinstance(compiled, CompiledCondition) else compiled


def _run(program: Any, **kwargs: Any) -> bool | ErrorCode:
    try:
        value = program.eval(**kwargs)
    except MemoryError:
        return "memory_exceeded"
    except RuntimeError as exc:
        return map_engine_text(str(exc))
    if value.type().name() == "ERROR":
        return map_engine_text(str(value.plain_value()))
    result = value.plain_value()
    if isinstance(result, bool):
        return result
    return "not_boolean"


class _PerNode:
    """The fallback bound condition: every node is one full ``evaluate`` call."""

    def __init__(self, engine: CelEngine, compiled: Any, shared: Mapping[str, Any]) -> None:
        self._engine = engine
        self._compiled = compiled
        self._shared = dict(shared)

    def evaluate(self, this: Any) -> bool | ErrorCode:
        return self._engine.evaluate(self._compiled, {"this": this, **self._shared})


class _SharedActivation:
    """One activation per rule: the job-wide bindings are converted once, ``this`` per node."""

    def __init__(self, env: Any, wrapped: Any, fallback: _PerNode, shared: Mapping[str, Any]):
        self._wrapped = wrapped
        self._fallback = fallback
        self._node: Any = None
        node_impl = cel.Function(
            _NODE_FUNCTION, [], False, self._current_node, return_type=cel.Type.DYN
        )
        self._activation = env.Activation(data=dict(shared), functions=[node_impl])

    def _current_node(self) -> Any:
        return self._node

    def evaluate(self, this: Any) -> bool | ErrorCode:
        self._node = this
        try:
            verdict = _run(self._wrapped, activation=self._activation)
        finally:
            self._node = None
        if verdict is True or verdict is False:
            return verdict
        # Errors (and anything not boolean) are decided by the per-node path, so every error code
        # stays exactly what a separate evaluation returns (for example ``this`` is converted
        # eagerly here but lazily there).
        return self._fallback.evaluate(this)


class CelEngine(ExpressionEngine):
    name = "cel-expr-python"

    def __init__(self, functions: Sequence[DcFunction] = FUNCTIONS) -> None:
        """``functions`` are the `dc.*` helpers of the cel-2 environment (never of cel-1)."""
        self.version = metadata.version("cel-expr-python")
        self._envs = {
            "cel-1": _new_env(CEL1_VARIABLES),
            "cel-2": _new_env(CEL2_VARIABLES, functions),
        }
        # Same surface plus the internal node function; never used to check an author's text.
        self._internal_envs = {
            "cel-1": _new_env(CEL1_VARIABLES, internal=True),
            "cel-2": _new_env(CEL2_VARIABLES, functions, internal=True),
        }

    def compile(self, expression: str, dsl_version: str = "cel-1") -> Any:
        env = self._envs.get(dsl_version)
        if env is None:
            raise RuleCompileError("compile_error", f"unknown dsl_version {dsl_version!r}")
        try:
            compiled = env.compile(expression)
        except RuntimeError as exc:
            raise RuleCompileError("compile_error", str(exc)[:_DETAIL_CHARS]) from exc
        return_type = compiled.return_type().name()
        if return_type not in ("BOOL", "DYN"):
            raise RuleCompileError(
                "not_boolean", f"the condition must be boolean, it returns {return_type}"
            )
        return CompiledCondition(compiled, expression, dsl_version)

    def evaluate(self, compiled: Any, bindings: Mapping[str, Any]) -> bool | ErrorCode:
        return _run(_program(compiled), data=dict(bindings))

    def bind(self, compiled: Any, shared: Mapping[str, Any]) -> BoundCondition:
        """Bind the job-wide ``shared`` bindings once; the result evaluates one node at a time."""
        fallback = _PerNode(self, compiled, shared)
        if not isinstance(compiled, CompiledCondition) or "this" in shared:
            return fallback
        if not _reads_job_binding(compiled.source):
            return fallback
        wrapped = self._wrapped(compiled)
        if wrapped is None:
            return fallback
        try:
            return _SharedActivation(
                self._internal_envs[compiled.dsl_version], wrapped, fallback, shared
            )
        except Exception:  # an activation that cannot be built keeps the per-node path
            return fallback

    def _wrapped(self, compiled: CompiledCondition) -> Any:
        if not compiled.wrap_tried:
            compiled.wrap_tried = True
            env = self._internal_envs[compiled.dsl_version]
            try:
                compiled.wrapped = env.compile(_WRAP_HEAD + compiled.source + _WRAP_TAIL)
            except RuntimeError:
                compiled.wrapped = None
        return compiled.wrapped

    def compiled_size(self, compiled: Any) -> int:
        return len(_program(compiled).serialize())
