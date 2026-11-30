"""The first backend: checks evaluated on a pyarrow table.

Kernels are small methods keyed by check type. A kernel that raises becomes an ``error`` outcome
carrying only the exception type name, because Arrow messages can contain data values.
"""

from __future__ import annotations

import functools
from collections.abc import Callable, Mapping, Sequence
from typing import Any

import pyarrow as pa
import pyarrow.compute as pc
import pyarrow.types as pat

from contractum.engine import kernels
from contractum.engine.backend import (
    DIALECT_KEY,
    INTEGER_COMPATIBLE_KEY,
    NATIVE_TYPE_KEY,
    UNBOUNDED_DECIMAL_KEY,
    UNSUPPORTED_KEY,
    ColumnInfo,
    DatasetSchema,
    ParseFailure,
    RunOptions,
)
from contractum.engine.checks import (
    ArrayBounds,
    CheckOutcome,
    CheckSpec,
    ColumnPresent,
    ExtraColumns,
    FormatIs,
    InSet,
    Length,
    MultipleOf,
    NotNull,
    Pattern,
    PhysicalTypeIs,
    PrimaryKey,
    QualityMetric,
    Range,
    RowCount,
    Sample,
    Status,
    TypeIs,
    Unique,
)
from contractum.engine.kernels import KernelResult
from contractum.engine.masking import render_value
from contractum.engine.nested import Missing, NestedColumn, NestedView
from contractum.engine.normalise import normalise
from contractum.engine.quality import (
    WHOLE_TABLE_REASON,
    evaluate_quality,
    window_label,
    window_verdict,
)
from contractum.engine.sampling import SamplingInfo
from contractum.engine.types import logical_accepts, physical_type_accepts, vendor_type_family

_MAX_LISTED_COLUMNS = 10
_COLUMN_MISSING = "column is missing from the dataset"

UNBOUNDED_MESSAGE = "numeric without scale accepts fractions"


def _error_message(exc: Exception) -> str:
    """The only text an engine failure may carry: the exception type, never its message."""
    return f"check could not be evaluated: {type(exc).__name__}"


# Check type -> how to bind the spec's parameters to the kernel that judges one column.
_COLUMN_KERNELS: dict[type, Callable[[Any], Callable[[Any], KernelResult]]] = {
    Unique: lambda spec: kernels.unique,
    InSet: lambda spec: functools.partial(kernels.in_set, values=spec.values),
    Pattern: lambda spec: functools.partial(kernels.pattern, regex=spec.pattern),
    Length: lambda spec: functools.partial(
        kernels.length, min_length=spec.min_length, max_length=spec.max_length
    ),
    Range: lambda spec: functools.partial(
        kernels.range_check,
        minimum=spec.minimum,
        maximum=spec.maximum,
        exclusive_minimum=spec.exclusive_minimum,
        exclusive_maximum=spec.exclusive_maximum,
    ),
    MultipleOf: lambda spec: functools.partial(kernels.multiple_of, factor=spec.factor),
    FormatIs: lambda spec: functools.partial(kernels.format_is, fmt=spec.format),
    ArrayBounds: lambda spec: functools.partial(
        kernels.array_bounds,
        min_items=spec.min_items,
        max_items=spec.max_items,
        unique_items=spec.unique_items,
    ),
}


class ArrowBackend:
    """Evaluates checks on one pyarrow table.

    ``rows_total`` is the size of the source before a limit or sample, ``row_index`` maps table
    positions to source row numbers when the table is a subset. ``sampled`` marks a random
    sample and ``partial`` a window that stopped before the end of the table; on either, the
    whole-table checks (unique, primary key, duplicateValues, rowCount) fail only on a violation
    the rows read prove and are skipped otherwise, never passed. ``parse_failures`` carries,
    for each column that was read as text and coerced, the values that did not parse (one entry per
    coerced column, even with count 0).

    A live source marks catalog columns in the field metadata: a column whose type is not
    comparable (``contractum.native_type``) skips every check that reads it, a scale-0 decimal
    marked ``contractum.integer_compatible`` holds a contract integer (with a note), and
    ``contractum.unbounded_decimal`` (PostgreSQL ``numeric`` without precision) holds a contract
    number but not an integer.
    """

    name = "arrow"

    def __init__(
        self,
        table: pa.Table,
        *,
        rows_total: int | None = None,
        sampled: bool = False,
        partial: bool = False,
        row_index: Sequence[int] | None = None,
        parse_failures: Mapping[str, ParseFailure] | None = None,
    ) -> None:
        self._source_types = {field.name: field.type for field in table.schema}
        self._metadata = {field.name: dict(field.metadata or {}) for field in table.schema}
        self._table = normalise(table)
        self._view = NestedView(self._table)
        self.rows_total = table.num_rows if rows_total is None else rows_total
        self.sampled = sampled
        self.partial = partial
        self._row_index = row_index
        self._parse_failures = dict(parse_failures or {})
        self._kernels: dict[type, Callable[[Any, RunOptions], CheckOutcome]] = {
            ColumnPresent: self._present,
            ExtraColumns: self._extra_columns,
            TypeIs: self._type_is,
            PhysicalTypeIs: self._physical_type,
            NotNull: self._not_null,
            PrimaryKey: self._primary_key,
            QualityMetric: self._quality,
            RowCount: self._quality,
        }
        for spec_type, bind in _COLUMN_KERNELS.items():
            self._kernels[spec_type] = functools.partial(self._on_column, bind)

    @classmethod
    def from_schema(cls, schema: pa.Schema) -> ArrowBackend:
        """A backend over an empty table of the given schema (schema-only runs)."""
        return cls(schema.empty_table())

    @classmethod
    def from_sampling(
        cls,
        table: pa.Table,
        info: SamplingInfo,
        *,
        parse_failures: Mapping[str, ParseFailure] | None = None,
    ) -> ArrowBackend:
        """A backend over a limited or sampled table, citing source row positions."""
        return cls(
            table,
            rows_total=info.rows_total,
            sampled=info.sampled,
            partial=info.partial,
            row_index=info.row_index,
            parse_failures=parse_failures,
        )

    @property
    def rows_tested(self) -> int:
        return int(self._table.num_rows)

    @property
    def _window(self) -> str | None:
        """How a failure message names a partial window, or None when every row is checked."""
        return window_label(sampled=self.sampled, partial=self.partial, rows=self.rows_tested)

    def schema(self) -> DatasetSchema:
        return DatasetSchema(
            tuple(ColumnInfo(name, str(dtype)) for name, dtype in self._source_types.items())
        )

    def evaluate(self, checks: Sequence[CheckSpec], opts: RunOptions) -> list[CheckOutcome]:
        outcomes: list[CheckOutcome] = []
        for spec in checks:
            kernel = self._kernels.get(type(spec))
            if kernel is None:
                reason = f"{spec.rule} checks are not evaluated by the arrow backend yet"
                outcomes.append(self._skipped(spec, reason))
                continue
            not_comparable = self._not_comparable(spec, opts)
            if not_comparable is not None:
                outcomes.append(self._skipped(spec, not_comparable))
                continue
            try:
                outcomes.append(kernel(spec, opts))
            except Exception as exc:  # noqa: BLE001 - any kernel failure must become an outcome
                outcomes.append(self._outcome(spec, "error", message=_error_message(exc)))
        return outcomes

    def _outcome(self, spec: CheckSpec, status: Status, **fields: Any) -> CheckOutcome:
        return CheckOutcome(
            check_id=spec.check_id,
            category=spec.category,
            column=spec.column,
            rule=spec.rule,
            status=status,
            severity=spec.severity,
            sampled=self.sampled,
            **fields,
        )

    def _skipped(self, spec: CheckSpec, reason: str) -> CheckOutcome:
        return self._outcome(spec, "skipped", skipped_reason=reason)

    def _failed(self, spec: CheckSpec, **fields: Any) -> CheckOutcome:
        status: Status = "warning" if spec.severity == "warning" else "failed"
        return self._outcome(spec, status, **fields)

    def _resolve(self, spec: CheckSpec, opts: RunOptions) -> str | None:
        return self._resolve_name(spec.source_column, opts)

    def _resolve_name(self, wanted: str | None, opts: RunOptions) -> str | None:
        names = self._table.column_names
        if wanted is None or wanted in names:
            return wanted
        if opts.ignore_case:
            return next((name for name in names if name.lower() == wanted.lower()), None)
        return None

    def _locate(self, spec: CheckSpec, opts: RunOptions) -> NestedColumn | Missing:
        """The values a check judges: a top-level column or a nested path, else why not."""
        if spec.steps:
            return self._view.column(spec.steps, ignore_case=opts.ignore_case)
        name = self._resolve(spec, opts)
        if name is None:
            return Missing(_COLUMN_MISSING)
        return NestedColumn(self._table[name], source_type=self._source_types[name])

    def _field_metadata(self, name: str | None) -> dict[bytes, bytes]:
        return self._metadata.get(name, {}) if name is not None else {}

    def _not_comparable(self, spec: CheckSpec, opts: RunOptions) -> str | None:
        """Why a check cannot judge its column: the column's type is not comparable.

        Presence and extra-column checks only need the name, so they still run.
        """
        if isinstance(spec, (ColumnPresent, ExtraColumns)):
            return None
        for wanted in _read_columns(spec):
            reason = _not_comparable_reason(self._field_metadata(self._resolve_name(wanted, opts)))
            if reason is not None:
                return reason
        return None

    def _row(self, position: int) -> int:
        return int(self._row_index[position]) if self._row_index is not None else position

    def _sample(self, row: int, value: Any, dtype: Any, masked: bool) -> Sample:
        return Sample(self._row(row), self._shown(value, dtype, masked))

    @staticmethod
    def _shown(value: Any, dtype: Any, masked: bool) -> str | None:
        """The text a sample carries: null stays null, anything else is rendered (and masked)."""
        return None if value is None else render_value(value, dtype, masked=masked)

    def _present(self, spec: ColumnPresent, opts: RunOptions) -> CheckOutcome:
        located = self._locate(spec, opts)
        if not isinstance(located, Missing):
            return self._outcome(spec, "passed")
        if spec.steps:
            if located.absent:
                return self._failed(spec, message=located.reason)
            return self._skipped(spec, located.reason)
        return self._failed(
            spec, message=f"column {spec.source_column!r} is missing from the dataset"
        )

    def _extra_columns(self, spec: ExtraColumns, opts: RunOptions) -> CheckOutcome:
        fold: Callable[[str], str] = str.lower if opts.ignore_case else str
        expected = {fold(name) for name in spec.expected}
        extras = [name for name in self._table.column_names if fold(name) not in expected]
        if not extras:
            return self._outcome(spec, "passed", observed=0, threshold=0)
        listed = ", ".join(self._extra_label(name) for name in extras[:_MAX_LISTED_COLUMNS])
        if len(extras) > _MAX_LISTED_COLUMNS:
            listed += ", ..."
        return self._failed(
            spec,
            message=f"{len(extras)} columns are not in the contract: {listed}",
            observed=len(extras),
            threshold=0,
        )

    def _extra_label(self, name: str) -> str:
        """The column name, with "type not comparable" when its type cannot be compared."""
        reason = _not_comparable_reason(self._field_metadata(name))
        return name if reason is None else f"{name} ({reason})"

    def _type_is(self, spec: TypeIs, opts: RunOptions) -> CheckOutcome:
        located = self._locate(spec, opts)
        if isinstance(located, Missing):
            return self._skipped(spec, located.reason)
        failure = None if spec.steps else self._parse_failures.get(self._resolve(spec, opts) or "")
        if failure is not None:
            return self._parse_type(spec, failure, opts)
        dtype = located.dtype
        metadata = self._field_metadata(self._resolve_name(_root_column(spec), opts))
        unbounded = metadata.get(UNBOUNDED_DECIMAL_KEY)
        if unbounded is not None and not spec.steps:
            return self._unbounded_type(spec, _text(unbounded))
        compatible = metadata.get(INTEGER_COMPATIBLE_KEY)
        if (
            compatible is not None
            and spec.logical_type == "integer"
            and pat.is_decimal(dtype)
            and dtype.scale == 0
        ):
            return self._outcome(
                spec,
                "passed",
                message=f"integer accepted as {_text(compatible)}",
                observed=str(dtype),
                threshold=spec.logical_type,
            )
        if logical_accepts(spec.logical_type, dtype, strict_types=spec.strict):
            return self._outcome(spec, "passed", observed=str(dtype), threshold=spec.logical_type)
        return self._failed(
            spec,
            message=f"column type {dtype} does not hold {spec.logical_type} values",
            failed_rows=located.total,
            total_rows=located.total,
            observed=str(dtype),
            threshold=spec.logical_type,
        )

    def _unbounded_type(self, spec: TypeIs, native: str) -> CheckOutcome:
        """An exact decimal of unknown scale holds numbers, never only integers."""
        if spec.logical_type == "number":
            return self._outcome(spec, "passed", observed=native, threshold=spec.logical_type)
        message = (
            UNBOUNDED_MESSAGE
            if spec.logical_type == "integer"
            else f"column type {native} does not hold {spec.logical_type} values"
        )
        return self._failed(spec, message=message, observed=native, threshold=spec.logical_type)

    def _physical_type(self, spec: PhysicalTypeIs, opts: RunOptions) -> CheckOutcome:
        located = self._locate(spec, opts)
        if isinstance(located, Missing):
            return self._skipped(spec, located.reason)
        actual = located.dtype
        metadata = self._field_metadata(self._resolve_name(_root_column(spec), opts))
        unbounded = metadata.get(UNBOUNDED_DECIMAL_KEY)
        if unbounded is not None and not spec.steps:
            # Judged on the catalog type, not on the decimal the sample settled into, so a
            # schema-only run and a sample give the same verdict.
            family = vendor_type_family(spec.physical_type)
            if family is not None and family.kind == "number":
                return self._outcome(
                    spec, "passed", observed=_text(unbounded), threshold=spec.physical_type
                )
            return self._failed(
                spec,
                message=f"column type {_text(unbounded)} is not {spec.physical_type}",
                observed=_text(unbounded),
                threshold=spec.physical_type,
            )
        accepted = physical_type_accepts(spec.physical_type, actual)
        if accepted is None:
            return self._skipped(spec, f"physicalType {spec.physical_type!r} has no Arrow mapping")
        if accepted:
            return self._outcome(spec, "passed", observed=str(actual), threshold=spec.physical_type)
        return self._failed(
            spec,
            message=f"column type {actual} is not {spec.physical_type}",
            failed_rows=located.total,
            total_rows=located.total,
            observed=str(actual),
            threshold=spec.physical_type,
        )

    def _parse_type(self, spec: TypeIs, failure: ParseFailure, opts: RunOptions) -> CheckOutcome:
        total = self.rows_tested
        if failure.count == 0:
            return self._outcome(
                spec, "passed", failed_rows=0, total_rows=total, threshold=spec.logical_type
            )
        samples: tuple[Sample, ...] = ()
        if opts.samples:
            pairs = list(zip(failure.rows, failure.values, strict=False))[: opts.max_failures]
            samples = tuple(
                self._sample(row, value, pa.large_string(), spec.masked) for row, value in pairs
            )
        return self._failed(
            spec,
            message=f"{failure.count} values are not parseable as {spec.logical_type}",
            failed_rows=failure.count,
            total_rows=total,
            threshold=spec.logical_type,
            samples=samples,
        )

    def _not_null(self, spec: NotNull, opts: RunOptions) -> CheckOutcome:
        located = self._locate(spec, opts)
        if isinstance(located, Missing):
            return self._skipped(spec, located.reason)
        result = kernels.not_null(located.values, located.present)
        return self._finish(spec, result, [located], opts)

    def _finish(
        self,
        spec: CheckSpec,
        result: KernelResult,
        columns: Sequence[NestedColumn],
        opts: RunOptions,
        *,
        whole_table: bool = False,
    ) -> CheckOutcome:
        """Turn a kernel result into an outcome with bounded, masked failure samples.

        A ``whole_table`` check on a partial window fails only when the rows read prove the
        violation (the message names the window) and is skipped otherwise, never passed.
        """
        if result.skipped_reason is not None:
            return self._skipped(spec, result.skipped_reason)
        fields: dict[str, Any] = {
            "failed_rows": result.failed_rows,
            "total_rows": result.total_rows,
            "observed": result.observed,
            "threshold": result.threshold,
        }
        message = result.message
        window = self._window if whole_table else None
        if window is not None:
            message = window_verdict(result.failed_rows != 0, message, window)
            if message is None:
                return self._skipped(spec, WHOLE_TABLE_REASON)
        if result.failed_rows == 0:
            return self._outcome(spec, "passed", **fields)
        return self._failed(
            spec,
            message=message,
            samples=self._failure_samples(spec, result.failed_mask, columns, opts),
            **fields,
        )

    def _failure_samples(
        self, spec: CheckSpec, mask: Any, columns: Sequence[NestedColumn], opts: RunOptions
    ) -> tuple[Sample, ...]:
        if not opts.samples or mask is None:
            return ()
        positions = pc.indices_nonzero(mask)[: opts.max_failures].to_pylist()
        first = columns[0]
        if len(columns) == 1:
            values = first.values
            return tuple(
                self._sample(first.top_row(p), values[p].as_py(), values.type, spec.masked)
                for p in positions
            )
        return tuple(
            Sample(
                self._row(p),
                [
                    self._shown(column.values[p].as_py(), column.values.type, spec.masked)
                    for column in columns
                ],
            )
            for p in positions
        )

    def _on_column(
        self,
        bind: Callable[[Any], Callable[[Any], KernelResult]],
        spec: CheckSpec,
        opts: RunOptions,
    ) -> CheckOutcome:
        located = self._locate(spec, opts)
        if isinstance(located, Missing):
            return self._skipped(spec, located.reason)
        whole_table = isinstance(spec, Unique)
        return self._finish(
            spec, bind(spec)(located.values), [located], opts, whole_table=whole_table
        )

    def _primary_key(self, spec: PrimaryKey, opts: RunOptions) -> CheckOutcome:
        names = [self._resolve_name(name, opts) for name in spec.columns]
        gone = [want for want, name in zip(spec.columns, names, strict=True) if name is None]
        if gone:
            return self._skipped(spec, f"key column {gone[0]!r} is missing from the dataset")
        columns = [NestedColumn(self._table[name]) for name in names if name is not None]
        result = kernels.primary_key([column.values for column in columns])
        return self._finish(spec, result, columns, opts, whole_table=True)

    def _quality(self, spec: QualityMetric | RowCount, opts: RunOptions) -> CheckOutcome:
        if isinstance(spec, RowCount):
            return self._quality_outcome(spec, [], opts)
        if spec.column is not None:
            located = self._locate(spec, opts)
            if isinstance(located, Missing):
                return self._skipped(spec, located.reason)
            return self._quality_outcome(spec, [located], opts)
        wanted = spec.arguments.get("properties") or ()
        resolved = [(name, self._resolve_name(name, opts)) for name in wanted]
        gone = next((name for name, found in resolved if found is None), None)
        if gone is not None:
            return self._skipped(spec, f"column {gone!r} is missing from the dataset")
        columns = [
            NestedColumn(self._table[found], source_type=self._source_types[found])
            for _, found in resolved
            if found is not None
        ]
        return self._quality_outcome(spec, columns, opts)

    def _quality_outcome(
        self, spec: QualityMetric | RowCount, columns: list[NestedColumn], opts: RunOptions
    ) -> CheckOutcome:
        result = evaluate_quality(
            spec, columns, rows=self.rows_tested, sampled=self.sampled, partial=self.partial
        )
        if result.skipped_reason is not None:
            return self._skipped(spec, result.skipped_reason)
        fields: dict[str, Any] = {
            "failed_rows": result.failed_rows,
            "total_rows": result.total_rows,
            "observed": result.observed,
            "threshold": result.threshold,
            "message": result.message,
        }
        if result.passed:
            return self._outcome(spec, "passed", **fields)
        samples = self._failure_samples(spec, result.mask, columns, opts)
        return self._failed(spec, samples=samples, **fields)


def _root_column(spec: CheckSpec) -> str | None:
    """The top-level dataset column a check reads (the first step of a nested path)."""
    if spec.steps and spec.steps[0] is not None:
        return spec.steps[0]
    return spec.source_column


def _read_columns(spec: CheckSpec) -> tuple[str | None, ...]:
    """The top-level dataset columns a check reads."""
    if isinstance(spec, PrimaryKey):
        return spec.columns
    if isinstance(spec, RowCount):
        return ()
    if isinstance(spec, QualityMetric) and spec.column is None:
        wanted = spec.arguments.get("properties") or ()
        return tuple(name for name in wanted if isinstance(name, str))
    return (_root_column(spec),)


def _not_comparable_reason(metadata: Mapping[bytes, bytes]) -> str | None:
    """``type not comparable: native type X (dialect)`` for a column marked by a live source."""
    native = metadata.get(NATIVE_TYPE_KEY)
    if native is None:
        return None
    dialect = metadata.get(DIALECT_KEY)
    reason = f"type not comparable: native type {_text(native)}"
    if dialect is not None:
        reason += f" ({_text(dialect)})"
    unsupported = metadata.get(UNSUPPORTED_KEY)
    if unsupported is not None:
        reason += f": {_text(unsupported)}"
    return reason


def _text(value: bytes) -> str:
    return value.decode("utf-8", errors="replace")
