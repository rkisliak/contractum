"""``SqlSource`` and ``bounded_read`` over a fake adapter: bounds, stop reasons and cleanup."""

from __future__ import annotations

import threading
import time
from collections.abc import Iterator, Sequence
from typing import Any

import pyarrow as pa
import pytest

from contractum.errors import DataLoadError, SourceError, UsageError
from contractum.sources.live import LiveSource, SourceDescriptor, TableRef
from contractum.sources.live import limits as live_limits
from contractum.sources.live.limits import MAX_BYTES, SampleLimits
from contractum.sources.live.redact import Redactor
from contractum.sources.live.sqlbase import SqlSource, bounded_read

_SCHEMA = pa.schema([pa.field("id", pa.int64(), nullable=False), pa.field("name", pa.string())])
_REF = TableRef(("public", "orders"), "public.orders")


class _SignInRefused(Exception):
    pass


class _Cancelled(Exception):
    pass


class _FakeAdapter:
    """Answers from ``rows`` in batches of ``batch``; ``wait`` sleeps before each batch."""

    label = "FakeSQL"
    user = "reader"
    default_schema = "public"
    statement_timeout = 600
    missing_table_hint = "pass --table SCHEMA.TABLE"

    def __init__(
        self,
        rows: int = 25,
        *,
        batch: int = 10,
        wait: float = 0.0,
        interrupt_after: int | None = None,
        stall_after: int | None = None,
        connect_error: BaseException | None = None,
        tables: Sequence[str] = ("orders",),
        notice: str | None = None,
    ) -> None:
        self.descriptor = SourceDescriptor("fake", "db.example", 5432, "shop", None, "none", "x")
        self.redactor = Redactor()
        self.rows = rows
        self.batch = batch
        self.wait = wait
        self.interrupt_after = interrupt_after
        self.stall_after = stall_after
        self.connect_error = connect_error
        self.tables = list(tables)
        self.notice = notice
        self.calls: list[str] = []
        self.samples: list[int] = []
        self.cancelled = threading.Event()

    def connect(self) -> None:
        self.calls.append("connect")
        if self.connect_error is not None:
            raise self.connect_error

    def notice_before_sample(self) -> str | None:
        if self.notice == "refuse":
            raise UsageError("this fake reads no sample")
        return self.notice

    def limit_statements(self, seconds: int) -> None:
        self.calls.append(f"limit {seconds}")

    def classify_connect_error(self, exc: Exception) -> str:
        return "sign-in" if isinstance(exc, _SignInRefused) else "connect"

    def is_cancelled(self, exc: Exception) -> bool:
        return isinstance(exc, _Cancelled)

    def sign_in_hint(self) -> str:
        return "set FAKE_PASSWORD"

    def resolve_rows(self, schema: str | None, table: str) -> list[tuple[str, str, object]]:
        return [("public", name, 1) for name in self.tables if name == table]

    def name_rows(self, schema: str | None) -> list[tuple[str, str, object]]:
        return [("public", name, 1) for name in self.tables]

    def table_rows(self, schema: str) -> list[str]:
        self.calls.append(f"tables {schema}")
        return sorted(self.tables)

    def columns(self, ref: TableRef, handle: object) -> pa.Schema:
        return _SCHEMA

    def sample(self, ref: TableRef, fields: Sequence[pa.Field], rows: int) -> Iterator[pa.Table]:
        self.calls.append("sample")
        self.samples.append(rows)
        schema = pa.schema(fields)
        total = min(self.rows, rows)
        sent = 0
        while sent < total:
            if self.interrupt_after is not None and sent >= self.interrupt_after:
                raise KeyboardInterrupt
            if self.stall_after is not None and sent >= self.stall_after:
                self.cancelled.wait(5)
                raise _Cancelled("canceling statement due to user request")
            if self.wait:
                if self.cancelled.wait(self.wait):
                    raise _Cancelled("canceling statement due to user request")
            count = min(self.batch, total - sent)
            ids = list(range(sent, sent + count))
            data = {"id": ids, "name": [f"n{i}" for i in ids]}
            yield pa.table({field.name: data[field.name] for field in fields}, schema=schema)
            sent += count

    def cancel(self) -> None:
        self.calls.append("cancel")
        self.cancelled.set()

    def close(self) -> None:
        self.calls.append("close")


def _source(adapter: _FakeAdapter) -> SqlSource:
    return SqlSource(adapter)


def _read(adapter: _FakeAdapter, rows: int, timeout: int = 60, columns: Sequence[str] = ("id",)):
    source = _source(adapter)
    ref = source.resolve(["orders"])
    return source.read(ref, list(columns), SampleLimits(rows, timeout))


def test_a_sql_source_is_a_live_source() -> None:
    assert isinstance(_source(_FakeAdapter()), LiveSource)


@pytest.mark.parametrize(
    ("limit", "rows_read", "partial", "stop"),
    [(24, 24, True, "rows"), (25, 25, False, None), (26, 25, False, None), (1, 1, True, "rows")],
)
def test_the_row_limit_reads_one_extra_row_to_know_if_the_window_is_partial(
    limit: int, rows_read: int, partial: bool, stop: str | None
) -> None:
    adapter = _FakeAdapter(25)

    result = _read(adapter, limit)

    assert adapter.samples == [limit + 1]
    assert (result.rows_read, result.partial, result.stop_reason) == (rows_read, partial, stop)
    assert result.table.num_rows == rows_read
    assert result.table.column("id").to_pylist() == list(range(rows_read))


def _batches(*tables: pa.Table) -> Any:
    return lambda: iter(tables)


def _wide(rows: int, chunks: int = 1) -> pa.Table:
    """A table whose ``nbytes`` is ``chunks`` times one chunk's (chunks share one buffer)."""
    chunk = pa.repeat(pa.scalar(7, pa.int64()), rows)
    return pa.table({"id": pa.chunked_array([chunk] * chunks)})


def test_batches_crossing_the_byte_cap_stop_at_the_cap_with_bytes() -> None:
    eighth = MAX_BYTES // 8 // 8  # rows of one 32 MiB int64 chunk
    big = _wide(eighth, chunks=5)  # 160 MiB per batch

    result = bounded_read(
        _batches(big, big, big), big.schema, SampleLimits(10**9, 60), lambda: None
    )

    assert result.stop_reason == "bytes"
    assert result.partial
    assert result.table.nbytes <= MAX_BYTES
    assert result.rows_read == MAX_BYTES // 8
    assert result.table.num_rows == result.rows_read


def test_a_first_batch_larger_than_the_cap_is_sliced_never_zero_rows() -> None:
    table = pa.table({"id": pa.array(list(range(100)), pa.int64())})

    result = bounded_read(
        _batches(table), table.schema, SampleLimits(1000, 60), lambda: None, max_bytes=8 * 10
    )
    tiny = bounded_read(
        _batches(table), table.schema, SampleLimits(1000, 60), lambda: None, max_bytes=1
    )

    assert (result.rows_read, result.stop_reason) == (10, "bytes")
    assert (tiny.rows_read, tiny.stop_reason, tiny.partial) == (1, "bytes", True)


def test_a_batch_after_the_cap_is_full_adds_no_row() -> None:
    table = pa.table({"id": pa.array(list(range(10)), pa.int64())})

    result = bounded_read(
        _batches(table, table), table.schema, SampleLimits(1000, 60), lambda: None, max_bytes=80
    )

    assert (result.rows_read, result.stop_reason) == (10, "bytes")


def test_record_batches_and_an_empty_read_are_accepted() -> None:
    batch = pa.record_batch({"id": pa.array([1, 2], pa.int64())})

    result = bounded_read(_batches(batch), batch.schema, SampleLimits(5, 60), lambda: None)
    empty = bounded_read(_batches(), batch.schema, SampleLimits(5, 60), lambda: None)

    assert (result.rows_read, result.partial) == (2, False)
    assert (empty.rows_read, empty.partial, empty.table.schema) == (0, False, batch.schema)


def test_a_batch_that_does_not_match_the_catalog_columns_is_a_data_load_error() -> None:
    other = pa.table({"id": pa.array(["x"], pa.string())})

    batches = _batches(other)
    schema = _SCHEMA.remove(1)
    limits = SampleLimits(5, 60)
    with pytest.raises(DataLoadError, match="do not match the catalog columns"):
        bounded_read(batches, schema, limits, lambda: None)


def test_the_deadline_after_three_rows_cancels_once_and_keeps_the_rows() -> None:
    adapter = _FakeAdapter(1000, batch=1, stall_after=3)

    started = time.monotonic()
    result = _read(adapter, 100, timeout=1)

    assert time.monotonic() - started < 5
    assert adapter.calls.count("cancel") == 1
    assert result.rows_read == 3
    assert (result.partial, result.stop_reason) == (True, "timeout")


def test_a_deadline_noticed_between_batches_stops_with_timeout_and_cancels_once() -> None:
    def slow() -> Iterator[pa.Table]:
        yield pa.table({"id": pa.array([1], pa.int64())})
        time.sleep(1.2)
        yield pa.table({"id": pa.array([2], pa.int64())})
        yield pa.table({"id": pa.array([3], pa.int64())})

    calls: list[int] = []
    schema = pa.schema([pa.field("id", pa.int64())])

    result = bounded_read(slow, schema, SampleLimits(10, 1), lambda: calls.append(1))

    assert result.rows_read in (1, 2)
    assert result.stop_reason == "timeout"
    assert calls == [1]


def test_the_deadline_before_the_first_row_is_a_timeout_error() -> None:
    adapter = _FakeAdapter(10, batch=1, stall_after=0)

    with pytest.raises(SourceError) as raised:
        _read(adapter, 10, timeout=1)

    assert raised.value.code == "timeout"
    assert "sent no row within 1 seconds" in str(raised.value)
    assert raised.value.hint == "raise --timeout"
    assert adapter.calls.count("cancel") == 1


def test_ctrl_c_during_a_read_cancels_closes_and_is_raised_again() -> None:
    adapter = _FakeAdapter(100, batch=10, interrupt_after=20)
    source = _source(adapter)
    ref = source.resolve(["orders"])

    with pytest.raises(KeyboardInterrupt):
        source.read(ref, ["id"], SampleLimits(50, 60))

    assert adapter.calls[-2:] == ["cancel", "close"]
    with pytest.raises(UsageError, match="source is closed"):
        source.resolve(["orders"])
    source.close()
    assert adapter.calls.count("close") == 1


def test_ctrl_c_still_wins_when_the_cleanup_fails(monkeypatch: pytest.MonkeyPatch) -> None:
    adapter = _FakeAdapter(100, interrupt_after=0)

    def broken() -> None:
        raise RuntimeError("socket gone")

    monkeypatch.setattr(adapter, "cancel", broken)
    monkeypatch.setattr(adapter, "close", broken)

    with pytest.raises(KeyboardInterrupt):
        _read(adapter, 10)


def test_two_sources_in_two_threads_read_their_own_data() -> None:
    results: dict[str, Any] = {}

    def run(name: str, rows: int) -> None:
        results[name] = _read(_FakeAdapter(rows, batch=3, wait=0.01), 1000, columns=("id", "name"))

    threads = [threading.Thread(target=run, args=(f"t{n}", n * 7)) for n in (1, 2, 3)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(10)

    for n in (1, 2, 3):
        table = results[f"t{n}"].table
        assert table.column("id").to_pylist() == list(range(n * 7))
        assert table.column("name").to_pylist() == [f"n{i}" for i in range(n * 7)]


def test_no_column_reads_the_window_through_the_first_column_and_drops_it() -> None:
    adapter = _FakeAdapter(5)

    result = _read(adapter, 3, columns=())

    assert (result.rows_read, result.partial, result.table.column_names) == (3, True, [])


def test_the_connection_opens_on_first_use_once() -> None:
    adapter = _FakeAdapter()
    source = _source(adapter)

    assert adapter.calls == []
    source.resolve(["orders"])
    source.open()
    assert adapter.calls == ["connect", "limit 60"]
    source.close()
    source.close()
    assert adapter.calls == ["connect", "limit 60", "close"]


def test_a_source_never_opened_closes_without_touching_the_driver() -> None:
    adapter = _FakeAdapter()

    with _source(adapter):
        pass

    assert adapter.calls == []


def test_a_failing_close_is_a_connect_error(monkeypatch: pytest.MonkeyPatch) -> None:
    adapter = _FakeAdapter()

    def broken() -> None:
        raise RuntimeError("socket gone")

    monkeypatch.setattr(adapter, "close", broken)
    source = _source(adapter)
    source.open()

    with pytest.raises(SourceError, match="cannot close the FakeSQL connection") as raised:
        source.close()
    assert raised.value.code == "connect"


@pytest.mark.parametrize(
    ("error", "code", "message"),
    [
        (_SignInRefused("password authentication failed"), "sign-in", "cannot sign in to FakeSQL"),
        (OSError("Connection refused"), "connect", "cannot connect to FakeSQL"),
    ],
)
def test_a_connect_failure_is_classified_by_the_adapter(
    error: Exception, code: str, message: str
) -> None:
    source = _source(_FakeAdapter(connect_error=error))

    with pytest.raises(SourceError, match=message) as raised:
        source.resolve(["orders"])

    assert raised.value.code == code
    assert raised.value.__cause__ is None
    assert raised.value.__context__ is None


def test_a_server_side_cancel_names_the_statement_timeout(monkeypatch: pytest.MonkeyPatch) -> None:
    adapter = _FakeAdapter()

    def cancelled(schema: str | None, table: str) -> list[Any]:
        raise _Cancelled("canceling statement due to statement timeout")

    monkeypatch.setattr(adapter, "resolve_rows", cancelled)

    source = _source(adapter)
    with pytest.raises(SourceError, match="stopped a statement after 600 seconds") as raised:
        source.resolve(["orders"])
    assert raised.value.code == "timeout"


def test_the_probe_reports_three_ok_stages_and_lists_the_tables() -> None:
    adapter = _FakeAdapter(tables=("orders", "customers"))

    result = _source(adapter).probe()

    assert [(stage.name, stage.ok) for stage in result.stages] == [
        ("connect", True),
        ("sign-in", True),
        ("structure", True),
    ]
    assert result.stages[0].detail == "db.example:5432"
    assert result.stages[1].detail == "reader"
    assert result.stages[2].detail == "2 tables or views in schema public"
    assert result.tables == ("customers", "orders")
    assert result.ok
    assert adapter.samples == []


def test_the_probe_with_a_table_reads_its_columns_and_no_row() -> None:
    adapter = _FakeAdapter()

    result = _source(adapter).probe("orders")

    assert result.stages[2].detail == "table public.orders, 2 columns"
    assert adapter.samples == []


def test_the_probe_reports_a_missing_table_as_a_failed_structure_stage() -> None:
    result = _source(_FakeAdapter()).probe("nope")

    assert not result.ok
    assert result.stages[2].name == "structure"
    assert "no table or view named 'nope'" in result.stages[2].detail


def test_a_refused_sign_in_stops_the_probe_after_the_sign_in_stage() -> None:
    adapter = _FakeAdapter(connect_error=_SignInRefused("password authentication failed"))

    result = _source(adapter).probe()

    assert [(stage.name, stage.ok) for stage in result.stages] == [
        ("connect", True),
        ("sign-in", False),
    ]
    assert "cannot sign in to FakeSQL" in result.stages[1].detail


def test_a_refused_connection_stops_the_probe_after_the_connect_stage() -> None:
    result = _source(_FakeAdapter(connect_error=OSError("Connection refused"))).probe()

    assert [(stage.name, stage.ok) for stage in result.stages] == [("connect", False)]
    assert result.stages[0].hint == "check the host, port, database and TLS settings of --source"


def test_a_failed_stage_carries_the_hint_and_a_passed_one_none() -> None:
    refused = _source(_FakeAdapter(connect_error=_SignInRefused("bad password"))).probe()
    missing = _source(_FakeAdapter()).probe("nope")

    assert [stage.hint for stage in refused.stages] == [None, "set FAKE_PASSWORD"]
    assert [stage.hint for stage in missing.stages] == [None, None, "pass --table SCHEMA.TABLE"]


def test_ctrl_c_during_the_probe_cancels_closes_and_is_raised_again(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    adapter = _FakeAdapter()

    def interrupted(schema: str) -> list[str]:
        raise KeyboardInterrupt

    monkeypatch.setattr(adapter, "table_rows", interrupted)
    source = _source(adapter)

    with pytest.raises(KeyboardInterrupt):
        source.probe()

    assert adapter.calls[-2:] == ["cancel", "close"]
    source.close()
    assert adapter.calls.count("close") == 1
    with pytest.raises(UsageError, match="source is closed"):
        source.open()


def test_ctrl_c_while_connecting_in_the_probe_closes_and_is_raised_again() -> None:
    adapter = _FakeAdapter(connect_error=KeyboardInterrupt())
    source = _source(adapter)

    with pytest.raises(KeyboardInterrupt):
        source.probe()

    assert adapter.calls == ["connect", "cancel", "close"]


def test_a_slow_structure_read_is_cut_by_the_probe_timeout(monkeypatch: pytest.MonkeyPatch) -> None:
    adapter = _FakeAdapter()

    def slow(schema: str) -> list[str]:
        if adapter.cancelled.wait(5):
            raise _Cancelled("canceling statement due to user request")
        return []

    monkeypatch.setattr(adapter, "table_rows", slow)

    result = _source(adapter).probe(timeout=1)

    assert result.stages[2].ok is False
    assert "did not answer within 1 seconds" in result.stages[2].detail


def test_a_slow_name_lookup_is_cut_by_the_client_deadline(monkeypatch: pytest.MonkeyPatch) -> None:
    adapter = _FakeAdapter()

    def slow(schema: str | None, table: str) -> list[tuple[str, str, object]]:
        if adapter.cancelled.wait(5):
            raise _Cancelled("canceling statement due to user request")
        return []

    monkeypatch.setattr(adapter, "resolve_rows", slow)
    started = time.monotonic()

    source = _source(adapter)
    with pytest.raises(SourceError, match="did not answer within 1 seconds") as raised:
        source.resolve(["orders"], timeout=1)

    assert time.monotonic() - started < 4
    assert raised.value.code == "timeout"
    assert raised.value.hint == "raise --timeout"
    assert adapter.calls == ["connect", "limit 1", "cancel"]


def test_a_slow_column_read_is_cut_by_the_client_deadline(monkeypatch: pytest.MonkeyPatch) -> None:
    adapter = _FakeAdapter()
    source = _source(adapter)
    ref = source.resolve(["orders"], timeout=30)

    def slow(ref: TableRef, handle: object) -> pa.Schema:
        if adapter.cancelled.wait(5):
            raise _Cancelled("canceling statement due to user request")
        return _SCHEMA

    monkeypatch.setattr(adapter, "columns", slow)

    with pytest.raises(SourceError, match="did not answer within 1 seconds"):
        source.schema(ref, timeout=1)

    assert adapter.calls == ["connect", "limit 30", "limit 1", "cancel"]


def test_a_lookup_that_answers_only_after_the_deadline_still_times_out(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    adapter = _FakeAdapter()

    def deaf(schema: str | None, table: str) -> list[tuple[str, str, object]]:
        # Like a Spark catalog call: the cancel does not stop it, it answers late.
        adapter.cancelled.wait(5)
        return [("public", table, 1)]

    monkeypatch.setattr(adapter, "resolve_rows", deaf)

    source = _source(adapter)
    with pytest.raises(SourceError, match="did not answer within 1 seconds") as raised:
        source.resolve(["orders"], timeout=1)

    assert raised.value.code == "timeout"
    assert adapter.calls == ["connect", "limit 1", "cancel"]


def test_catalog_lookups_take_the_default_timeout_and_stop_no_fast_answer() -> None:
    adapter = _FakeAdapter()
    source = _source(adapter)

    schema = source.schema(source.resolve(["orders"]))

    assert schema == _SCHEMA
    assert adapter.calls == ["connect", "limit 60", "limit 60"]


@pytest.mark.parametrize("timeout", [0, 601])
def test_the_catalog_timeout_is_checked_before_connecting(timeout: int) -> None:
    adapter = _FakeAdapter()

    source = _source(adapter)
    with pytest.raises(UsageError, match="--timeout"):
        source.resolve(["orders"], timeout=timeout)

    assert adapter.calls == []


def test_a_live_source_without_any_table_name_is_refused_before_connecting() -> None:
    from contractum.sources import load_dataset

    adapter = _FakeAdapter()

    with pytest.raises(UsageError, match="no table name to look up"):
        load_dataset(SqlSource(adapter))

    assert adapter.calls == []


def test_the_probe_timeout_is_checked() -> None:
    source = _source(_FakeAdapter())
    with pytest.raises(UsageError, match="--timeout"):
        source.probe(timeout=601)


def test_a_driver_error_during_the_read_is_a_redacted_refused_read(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    adapter = _FakeAdapter()
    adapter.redactor.register("s3cr3t-value")

    def broken(ref: TableRef, fields: Sequence[pa.Field], rows: int) -> Iterator[pa.Table]:
        raise RuntimeError("relation broke near s3cr3t-value")
        yield  # a generator, like a real adapter

    monkeypatch.setattr(adapter, "sample", broken)
    source = _source(adapter)

    ref = source.resolve(["orders"])
    limits = SampleLimits(5, 60)
    with pytest.raises(SourceError) as raised:
        source.read(ref, ["id"], limits)

    assert raised.value.code == "refused-statement"
    assert "FakeSQL refused a catalog or sample read: RuntimeError" in str(raised.value)
    assert "s3cr3t-value" not in str(raised.value)
    assert "cancel" not in adapter.calls


def test_a_table_that_was_not_resolved_is_a_usage_error() -> None:
    source = _source(_FakeAdapter())
    with pytest.raises(UsageError, match="was not resolved by this source"):
        source.schema(_REF)


def test_the_probe_names_a_host_without_a_port() -> None:
    adapter = _FakeAdapter()
    adapter.descriptor = SourceDescriptor("fake", "db.example", None, "shop", None, "none", "x")

    result = _source(adapter).probe()

    assert result.stages[0].detail == "db.example"


# --- the notice before a sample -----------------------------------------------------------------


def test_the_adapter_notice_is_shown_once_just_before_the_sample_statement() -> None:
    adapter = _FakeAdapter(notice="the sample may start a billed warehouse")
    shown: list[str] = []

    def notice(text: str) -> None:
        shown.append(text)
        adapter.calls.append("notice")

    source = SqlSource(adapter, notice=notice)
    ref = source.resolve(["orders"])
    source.schema(ref)
    assert shown == []

    source.read(ref, ["id"], SampleLimits(5, 60))

    assert shown == ["the sample may start a billed warehouse"]
    assert adapter.calls[-3:] == ["limit 60", "notice", "sample"]


def test_no_notice_without_a_sample_statement() -> None:
    adapter = _FakeAdapter(notice="billed", tables=("orders",))
    shown: list[str] = []
    source = SqlSource(adapter, notice=shown.append)

    source.probe("orders")
    source.schema(source.resolve(["orders"]))

    assert shown == []


def test_an_adapter_that_reads_no_sample_refuses_before_any_statement() -> None:
    adapter = _FakeAdapter(notice="refuse")
    shown: list[str] = []
    source = SqlSource(adapter, notice=shown.append)
    ref = source.resolve(["orders"])

    with pytest.raises(UsageError, match="reads no sample"):
        source.read(ref, ["id"], SampleLimits(5, 60))

    assert shown == []
    assert "sample" not in adapter.calls


def test_the_default_notice_is_one_line_on_stderr(capsys: pytest.CaptureFixture[str]) -> None:
    adapter = _FakeAdapter(notice="first part\nsecond   part")
    source = SqlSource(adapter)

    source.read(source.resolve(["orders"]), ["id"], SampleLimits(5, 60))

    captured = capsys.readouterr()
    assert captured.out == ""
    assert captured.err == "first part second part\n"


def _hung_cancel(adapter: _FakeAdapter, release: threading.Event) -> None:
    """The cancel stops the statement, then hangs (a network abort or close that never ends)."""

    def cancel() -> None:
        adapter.calls.append("cancel")
        adapter.cancelled.set()
        release.wait()

    adapter.cancel = cancel  # type: ignore[method-assign]


def test_a_hung_cancel_ends_the_read_and_the_connection_is_never_reused(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(live_limits, "CANCEL_GRACE", 0.2)
    adapter = _FakeAdapter(1000, batch=1, stall_after=3)
    release = threading.Event()
    _hung_cancel(adapter, release)
    rescue = threading.Timer(4, release.set)
    rescue.start()
    source = _source(adapter)
    ref = source.resolve(["orders"])
    try:
        started = time.monotonic()
        result = source.read(ref, ["id"], SampleLimits(100, 1))
        took = time.monotonic() - started

        assert took < 1 + 0.2 + 1.5
        assert (result.rows_read, result.stop_reason) == (3, "timeout")
        assert source.closed
        assert "close" not in adapter.calls
        with pytest.raises(UsageError, match="source is closed"):
            source.resolve(["orders"])
    finally:
        release.set()
        rescue.cancel()
    for _ in range(100):
        if "close" in adapter.calls:
            break
        time.sleep(0.02)
    assert adapter.calls.count("cancel") == 1
    assert adapter.calls.count("close") == 1
    source.close()
    assert adapter.calls.count("close") == 1


def test_a_failed_cancel_closes_the_connection_at_once(monkeypatch: pytest.MonkeyPatch) -> None:
    adapter = _FakeAdapter(1000, batch=1, stall_after=3)

    def refused() -> None:
        adapter.calls.append("cancel")
        adapter.cancelled.set()
        raise RuntimeError("cancel request refused")

    monkeypatch.setattr(adapter, "cancel", refused)
    source = _source(adapter)
    ref = source.resolve(["orders"])

    result = source.read(ref, ["id"], SampleLimits(100, 1))

    assert result.stop_reason == "timeout"
    assert source.closed
    assert adapter.calls[-2:] == ["cancel", "close"]
    with pytest.raises(UsageError, match="source is closed"):
        source.read(ref, ["id"], SampleLimits(100, 1))


def test_a_failed_cancel_whose_close_fails_still_reports_the_timeout(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    adapter = _FakeAdapter()

    def slow(schema: str | None, table: str) -> list[tuple[str, str, object]]:
        adapter.cancelled.wait(5)
        raise _Cancelled("canceling statement due to user request")

    def refused() -> None:
        adapter.cancelled.set()
        raise RuntimeError("cancel request refused")

    def broken() -> None:
        raise RuntimeError("socket gone")

    monkeypatch.setattr(adapter, "resolve_rows", slow)
    monkeypatch.setattr(adapter, "cancel", refused)
    monkeypatch.setattr(adapter, "close", broken)
    source = _source(adapter)

    with pytest.raises(SourceError, match="did not answer within 1 seconds"):
        source.resolve(["orders"], timeout=1)

    assert source.closed
    source.close()


def test_a_hung_cancel_of_a_catalog_lookup_times_out_and_drops_the_connection(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(live_limits, "CANCEL_GRACE", 0.2)
    adapter = _FakeAdapter()
    release = threading.Event()
    _hung_cancel(adapter, release)

    def slow(schema: str | None, table: str) -> list[tuple[str, str, object]]:
        adapter.cancelled.wait(5)
        raise _Cancelled("canceling statement due to user request")

    monkeypatch.setattr(adapter, "resolve_rows", slow)
    rescue = threading.Timer(4, release.set)
    rescue.start()
    source = _source(adapter)
    try:
        started = time.monotonic()
        with pytest.raises(SourceError, match="did not answer within 1 seconds"):
            source.resolve(["orders"], timeout=1)

        assert time.monotonic() - started < 1 + 0.2 + 1.5
        assert source.closed
    finally:
        release.set()
        rescue.cancel()


def test_a_cancel_that_returns_keeps_the_connection_open() -> None:
    adapter = _FakeAdapter(1000, batch=1, stall_after=3)
    source = _source(adapter)
    ref = source.resolve(["orders"])

    result = source.read(ref, ["id"], SampleLimits(100, 1))

    assert result.stop_reason == "timeout"
    assert not source.closed
    assert "close" not in adapter.calls
    assert source.resolve(["orders"]) == ref
