"""``contractum source test``: one line per step, exit 0 or 2, no data read, nothing leaked."""

from __future__ import annotations

from collections.abc import Callable, Sequence
from types import TracebackType
from typing import Any, Self

import pyarrow as pa
import pytest
from support.auth import Outcome, run_main

from contractum.errors import SourceError
from contractum.sources import live
from contractum.sources.live import (
    LiveSource,
    ProbeResult,
    ProbeStage,
    ReadResult,
    SampleLimits,
    SourceDescriptor,
    TableRef,
)
from contractum.sources.live.redact import Redactor

URL = "postgresql://reader@db.example:5432/shop?sslmode=verify-full"
_OK = (
    ProbeStage("connect", True, "db.example:5432"),
    ProbeStage("sign-in", True, "reader"),
)


class _ProbeSource:
    """A live source whose probe returns ``result`` (or raises ``error``); it reads nothing."""

    descriptor = SourceDescriptor(
        "postgres", "db.example", 5432, "shop", "public", "password", "verify-full"
    )

    def __init__(self, result: ProbeResult | None = None, error: BaseException | None = None):
        self.result = result or ProbeResult(())
        self.error = error
        self.redactor = Redactor()
        self.probes: list[tuple[str | None, int | None]] = []
        self.closed = 0

    def probe(self, table: str | None = None, timeout: int | None = None) -> ProbeResult:
        self.probes.append((table, timeout))
        if self.error is not None:
            raise self.error
        return self.result

    def resolve(self, candidates: Sequence[str], timeout: int | None = None) -> TableRef:
        raise AssertionError("source test resolved a table outside the probe")

    def schema(self, ref: TableRef, timeout: int | None = None) -> pa.Schema:
        raise AssertionError("source test read a schema outside the probe")

    def read(self, ref: TableRef, columns: Sequence[str], limits: SampleLimits) -> ReadResult:
        raise AssertionError("source test read table rows")

    def close(self) -> None:
        self.closed += 1

    def __enter__(self) -> Self:
        return self

    def __exit__(
        self,
        exc_type: type[BaseException] | None,
        exc: BaseException | None,
        traceback: TracebackType | None,
    ) -> None:
        self.close()


@pytest.fixture
def opened(monkeypatch: pytest.MonkeyPatch) -> Callable[[_ProbeSource], list[str]]:
    """Make ``connect`` hand out the given fake; returns the source texts it was called with."""

    def install(fake: _ProbeSource) -> list[str]:
        given: list[str] = []

        def connect(source: str) -> LiveSource:
            given.append(source)
            return fake

        monkeypatch.setattr(live, "connect", connect)
        return given

    return install


@pytest.fixture
def no_connect(monkeypatch: pytest.MonkeyPatch) -> None:
    def refuse(source: str) -> LiveSource:
        raise AssertionError("a connection was opened")

    monkeypatch.setattr(live, "connect", refuse)


def _run(
    argv: list[str], capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> Outcome:
    return run_main(["source", "test", *argv], capsys=capsys, monkeypatch=monkeypatch)


def test_the_fake_is_a_live_source() -> None:
    assert isinstance(_ProbeSource(), LiveSource)


def test_three_passed_steps_print_three_lines_and_exit_0(
    opened: Callable[[_ProbeSource], list[str]],
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    fake = _ProbeSource(
        ProbeResult((*_OK, ProbeStage("structure", True, "table public.orders, 4 columns")))
    )
    given = opened(fake)

    outcome = _run([URL, "--table", "public.orders", "--timeout", "5"], capsys, monkeypatch)

    assert outcome.code == 0, outcome.output
    assert outcome.stdout.splitlines() == [
        "connect: ok (db.example:5432)",
        "sign-in: ok (reader)",
        "structure: ok (table public.orders, 4 columns)",
    ]
    assert given == [URL]
    assert fake.probes == [("public.orders", 5)]
    assert fake.closed == 1


def test_the_source_is_named_by_its_descriptor_never_as_given(
    opened: Callable[[_ProbeSource], list[str]],
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    opened(_ProbeSource(ProbeResult((*_OK, ProbeStage("structure", True, "")))))

    outcome = _run([URL], capsys, monkeypatch)

    assert outcome.code == 0
    assert (
        "checking postgres: host db.example, port 5432, database shop, schema public, "
        "sign-in password, TLS verify-full" in outcome.stderr
    )
    assert URL not in outcome.output
    assert "sslmode" not in outcome.output
    assert "structure: ok\n" in outcome.stdout


def test_quiet_keeps_the_step_lines_and_drops_the_progress_line(
    opened: Callable[[_ProbeSource], list[str]],
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    opened(_ProbeSource(ProbeResult((*_OK, ProbeStage("structure", True, "x")))))

    outcome = run_main(["-q", "source", "test", URL], capsys=capsys, monkeypatch=monkeypatch)

    assert outcome.code == 0
    assert outcome.stderr == ""
    assert len(outcome.stdout.splitlines()) == 3


def test_a_refused_sign_in_prints_not_run_for_the_structure_and_exits_2_with_the_hint(
    opened: Callable[[_ProbeSource], list[str]],
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    fake = _ProbeSource(
        ProbeResult(
            (
                ProbeStage("connect", True, "db.example:5432"),
                ProbeStage(
                    "sign-in",
                    False,
                    "cannot sign in to PostgreSQL: OperationalError: password authentication "
                    "failed",
                    "set CONTRACTUM_SOURCE_PASSWORD",
                ),
            )
        )
    )
    opened(fake)

    outcome = _run([URL], capsys, monkeypatch)

    assert outcome.code == 2
    assert outcome.stdout.splitlines() == [
        "connect: ok (db.example:5432)",
        "sign-in: failed (cannot sign in to PostgreSQL: OperationalError: password "
        "authentication failed)",
        "structure: not run",
    ]
    assert "error: the sign-in step of the connection check failed" in outcome.stderr
    assert "hint: set CONTRACTUM_SOURCE_PASSWORD" in outcome.stderr
    assert fake.closed == 1


def test_a_failed_connect_marks_both_later_steps_not_run(
    opened: Callable[[_ProbeSource], list[str]],
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    opened(_ProbeSource(ProbeResult((ProbeStage("connect", False, "cannot connect"),))))

    outcome = _run([URL], capsys, monkeypatch)

    assert outcome.code == 2
    assert outcome.stdout.splitlines() == [
        "connect: failed (cannot connect)",
        "sign-in: not run",
        "structure: not run",
    ]
    assert "error: the connect step of the connection check failed" in outcome.stderr
    assert "hint:" not in outcome.stderr


def test_a_failed_structure_read_exits_2(
    opened: Callable[[_ProbeSource], list[str]],
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    missing = ProbeStage("structure", False, "no table or view named 'nope'", "pass --table")
    opened(_ProbeSource(ProbeResult((*_OK, missing))))

    outcome = _run([URL, "--table", "nope"], capsys, monkeypatch)

    assert outcome.code == 2
    assert outcome.stdout.splitlines()[-1] == "structure: failed (no table or view named 'nope')"
    assert "error: the structure step of the connection check failed" in outcome.stderr


def test_a_source_error_from_connect_exits_2_with_its_hint(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    def connect(source: str) -> LiveSource:
        raise SourceError("driver-libraries", "the driver library is missing", hint="install it")

    monkeypatch.setattr(live, "connect", connect)

    outcome = _run([URL], capsys, monkeypatch)

    assert outcome.code == 2
    assert "error: the driver library is missing" in outcome.stderr
    assert "hint: install it" in outcome.stderr
    assert outcome.stdout == ""


def test_ctrl_c_during_the_probe_exits_130_and_closes_the_source(
    opened: Callable[[_ProbeSource], list[str]],
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    fake = _ProbeSource(error=KeyboardInterrupt())
    opened(fake)

    outcome = _run([URL], capsys, monkeypatch)

    assert outcome.code == 130
    assert fake.closed == 1
    assert "aborted" in outcome.stderr


def test_the_listed_tables_and_every_detail_are_escaped(
    opened: Callable[[_ProbeSource], list[str]],
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    structure = ProbeStage("structure", True, "2 tables or views in schema public")
    tables = ("orders", "evil\x1b[2J\u202etable")
    opened(_ProbeSource(ProbeResult((*_OK, structure), tables)))

    outcome = _run([URL], capsys, monkeypatch)

    assert outcome.code == 0
    assert outcome.stdout.splitlines()[3:] == ["  orders", "  evil\\x1b[2J\\u202etable"]
    assert "\x1b" not in outcome.output
    assert "\u202e" not in outcome.output


def test_a_secret_in_a_detail_or_hint_is_redacted(
    opened: Callable[[_ProbeSource], list[str]],
    canary_token: str,
    assert_no_secret: Callable[..., None],
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    failed = ProbeStage(
        "sign-in", False, f"server said {canary_token}", f"not {canary_token} again"
    )
    fake = _ProbeSource(ProbeResult((ProbeStage("connect", True, "db.example:5432"), failed)))
    fake.redactor.register(canary_token)
    opened(fake)

    outcome = _run([URL], capsys, monkeypatch)

    assert outcome.code == 2
    assert "sign-in: failed (server said ***)" in outcome.stdout
    assert "hint: not *** again" in outcome.stderr
    assert_no_secret(outcome.output, canary_token)


@pytest.mark.parametrize(
    ("argv", "message"),
    [
        (["--timeout", "601"], "--timeout"),
        (["--timeout", "0"], "--timeout"),
        (["--table", "a.b.c.d"], "more than 3 parts"),
        (["--table", "bad\x1bname"], "control or formatting character"),
    ],
)
@pytest.mark.usefixtures("no_connect")
def test_a_bad_option_is_refused_before_connecting(
    argv: list[str],
    message: str,
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    outcome = _run([URL, *argv], capsys, monkeypatch)

    assert outcome.code == 2
    assert message in outcome.output


@pytest.mark.usefixtures("no_connect")
def test_a_source_is_required(
    capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    outcome = _run([], capsys, monkeypatch)

    assert outcome.code == 2
    assert "Missing argument 'SOURCE'" in outcome.output


def test_a_password_in_the_url_is_refused_without_echoing_it(
    canary_token: str,
    assert_no_secret: Callable[..., None],
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from contractum.sources.live import postgres

    def refuse(*args: Any, **kwargs: Any) -> None:
        raise AssertionError("a connection was opened")

    monkeypatch.setattr(postgres.PostgresSource, "__init__", refuse)

    outcome = _run([f"postgresql://u:{canary_token}@db.example/shop"], capsys, monkeypatch)

    assert outcome.code == 2
    assert "CONTRACTUM_SOURCE_PASSWORD" in outcome.output
    assert_no_secret(outcome.output, canary_token)


def test_the_source_group_lists_test(
    capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    outcome = run_main(["source", "--help"], capsys=capsys, monkeypatch=monkeypatch)

    assert outcome.code == 0
    assert "test  Check the connection, the sign-in and the structure read." in outcome.stdout
