"""The redactor: registered secrets, secret patterns, exception chains, driver loggers, threads."""

from __future__ import annotations

import gc
import logging
import threading
import urllib.parse
from collections.abc import Callable, Iterator
from typing import Any

import pytest

from contractum.sources.live import redact
from contractum.sources.live.redact import (
    DRIVER_LOGGERS,
    MASK,
    MAX_MESSAGE_CHARS,
    Redactor,
    active_redactors,
    clean_all,
    quiet_driver_loggers,
)

CANARY = "Cn4ry-p@ss/w0rd;}%x-24ch"


def test_clean_masks_a_registered_value_and_its_url_quoted_forms(
    assert_no_secret: Callable[..., None],
) -> None:
    redactor = Redactor()
    redactor.register(CANARY)
    text = (
        f"plain {CANARY}, quoted {urllib.parse.quote(CANARY, safe='')}, "
        f"plus {urllib.parse.quote_plus(CANARY)}"
    )

    cleaned = redactor.clean(text)

    assert_no_secret(cleaned, CANARY, urllib.parse.quote(CANARY, safe=""))
    assert cleaned.count(MASK) == 3


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("postgresql://alice:hunter2-xyz@db/shop", "postgresql://alice:***@db/shop"),
        ("host=db password=hunter2-xyz dbname=shop", "host=db password=*** dbname=shop"),
        ("PWD={hunter2;xyz};Server=db", "PWD=***;Server=db"),
        ("PWD={hun}}ter2;x}}yz};Server=db", "PWD=***;Server=db"),
        ('{"access_token": "hunter2-xyz"}', '{"access_token": ***}'),
        ("client_secret='hunter2 xyz'", "client_secret=***"),
    ],
)
def test_clean_masks_secret_patterns_it_was_never_told_about(text: str, expected: str) -> None:
    assert Redactor().clean(text) == expected


def test_messages_without_a_secret_stay_as_they_are() -> None:
    text = 'connection failed: password authentication failed for user "postgres"'
    assert Redactor().clean(text) == text


@pytest.mark.parametrize("value", [None, "", "   "])
def test_empty_values_are_not_registered(value: str | None) -> None:
    redactor = Redactor()
    redactor.register(value)
    assert redactor.clean("a b c") == "a b c"
    assert repr(redactor) == "Redactor(0 secrets)"


def test_clean_exception_covers_message_cause_context_and_repr(
    assert_no_secret: Callable[..., None],
) -> None:
    class Empty(Exception):
        def __str__(self) -> str:
            return ""

        def __repr__(self) -> str:
            return f"Empty({CANARY!r})"

    redactor = Redactor()
    redactor.register(CANARY)
    try:
        try:
            try:
                raise Empty()
            except Empty as inner:
                raise ValueError(f"context {CANARY}") from inner
        except ValueError:
            raise RuntimeError(f"top\n  {CANARY}") from None
    except RuntimeError as exc:
        top = exc
    top.__cause__ = ValueError(f"cause {CANARY}")

    text = redactor.clean_exception(top)

    assert_no_secret(text, CANARY)
    assert text.startswith("RuntimeError: top *** <- ValueError: cause ***")
    assert "\n" not in text


def test_clean_exception_follows_context_and_stops_on_a_cycle() -> None:
    first = ValueError("first")
    second = KeyError("second")
    first.__context__ = second
    second.__context__ = first

    assert Redactor().clean_exception(first) == "ValueError: first <- KeyError: 'second'"


def test_clean_exception_is_cut_to_the_limit() -> None:
    text = Redactor().clean_exception(ValueError("x" * 5000))
    assert len(text) == MAX_MESSAGE_CHARS
    assert text.endswith("...")


def test_quiet_driver_loggers_silences_masks_and_restores(
    caplog: pytest.LogCaptureFixture, assert_no_secret: Callable[..., None]
) -> None:
    redactor = Redactor()
    redactor.register(CANARY)
    psycopg_logger = logging.getLogger("psycopg")
    psycopg_logger.setLevel(logging.INFO)
    caplog.set_level(logging.DEBUG)
    try:
        with quiet_driver_loggers(redactor):
            assert all(logging.getLogger(name).level == logging.CRITICAL for name in DRIVER_LOGGERS)
            psycopg_logger.warning("warn %s", CANARY)
            try:
                raise ValueError(CANARY)
            except ValueError:
                psycopg_logger.critical("crit %s", CANARY, exc_info=True)
        assert psycopg_logger.level == logging.INFO
        assert logging.getLogger("urllib3").level == logging.NOTSET
        assert psycopg_logger.filters == []
    finally:
        psycopg_logger.setLevel(logging.NOTSET)

    records = [record for record in caplog.records if record.name == "psycopg"]
    assert [record.levelno for record in records] == [logging.CRITICAL]
    assert_no_secret(caplog.text, CANARY)
    assert "crit ***" in caplog.text


def test_two_sources_in_parallel_threads_keep_their_own_secrets() -> None:
    original_factory = logging.getLogRecordFactory()
    first, second = Redactor(), Redactor()
    first.register("first-secret-value-16")
    second.register("second-secret-value-16")
    entered = threading.Barrier(2)
    first_left = threading.Event()
    seen: dict[str, object] = {}

    def run_first() -> None:
        with quiet_driver_loggers(first):
            entered.wait()
        first_left.set()

    def run_second() -> None:
        with quiet_driver_loggers(second):
            entered.wait()
            first_left.wait()
            logger = logging.getLogger("psycopg")
            seen["level"] = logger.level
            seen["factory"] = logging.getLogRecordFactory()
            seen["text"] = second.clean("second-secret-value-16 first-secret-value-16")

    threads = [threading.Thread(target=run_first), threading.Thread(target=run_second)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(timeout=10)

    assert seen["level"] == logging.CRITICAL
    assert seen["factory"] is redact._redacting_factory
    # Each redactor holds only its own secret; neither removed the other's.
    assert seen["text"] == "*** first-secret-value-16"
    assert first.clean("first-secret-value-16") == MASK
    assert logging.getLogger("psycopg").level == logging.NOTSET
    assert logging.getLogRecordFactory() is original_factory


def test_clean_all_uses_every_live_redactor_and_forgets_dropped_ones() -> None:
    kept = Redactor()
    kept.register("kept-secret-value-16")
    dropped = Redactor()
    dropped.register("dropped-secret-value")
    del dropped
    gc.collect()

    assert clean_all("kept-secret-value-16 password=abc") == "*** password=***"
    assert kept in active_redactors()
    assert clean_all("dropped-secret-value") == "dropped-secret-value"


CHILD_LOGGERS = (
    "snowflake.connector.connection",
    "databricks.sql.thrift_backend",
    "psycopg.pool",
    "mssql_python.x",
)


class _Collect(logging.Handler):
    """A root handler that keeps what it would emit, formatted with tracebacks."""

    def __init__(self) -> None:
        super().__init__(logging.DEBUG)
        self.setFormatter(logging.Formatter("%(name)s %(levelname)s %(message)s"))
        self.lines: list[str] = []
        self.records: list[logging.LogRecord] = []

    def emit(self, record: logging.LogRecord) -> None:
        self.records.append(record)
        self.lines.append(self.format(record))

    @property
    def text(self) -> str:
        return "\n".join(self.lines)


@pytest.fixture
def root_handler() -> Iterator[_Collect]:
    """A root handler; driver loggers that stop propagation (mssql_python does) propagate here."""
    root = logging.getLogger()
    handler = _Collect()
    level = root.level
    drivers = [logging.getLogger(name) for name in DRIVER_LOGGERS]
    propagate = [logger.propagate for logger in drivers]
    for logger in drivers:
        logger.propagate = True
    root.addHandler(handler)
    root.setLevel(logging.DEBUG)
    try:
        yield handler
    finally:
        root.removeHandler(handler)
        root.setLevel(level)
        for logger, value in zip(drivers, propagate, strict=True):
            logger.propagate = value


@pytest.mark.parametrize("name", CHILD_LOGGERS)
def test_a_critical_record_of_a_child_driver_logger_is_masked_at_the_root(
    name: str, root_handler: _Collect, assert_no_secret: Callable[..., None]
) -> None:
    redactor = Redactor()
    redactor.register(CANARY)
    child = logging.getLogger(name)

    with quiet_driver_loggers(redactor):
        child.critical("connect %s", CANARY)

    assert [record.name for record in root_handler.records] == [name]
    assert_no_secret(root_handler.text, CANARY)
    assert "connect ***" in root_handler.text


@pytest.mark.parametrize("level", [logging.DEBUG, logging.INFO])
def test_a_child_with_its_own_low_level_is_masked(
    level: int, root_handler: _Collect, assert_no_secret: Callable[..., None]
) -> None:
    redactor = Redactor()
    redactor.register(CANARY)
    child = logging.getLogger("snowflake.connector.network")
    child.setLevel(level)
    try:
        with quiet_driver_loggers(redactor):
            child.log(level, "dsn user:%s@host", CANARY)
            child.info("password=plain-text-value")
    finally:
        child.setLevel(logging.NOTSET)

    assert root_handler.records, "the child's own level lets its records through"
    assert_no_secret(root_handler.text, CANARY, "plain-text-value")


def test_a_child_logger_created_during_the_call_is_masked(
    root_handler: _Collect, assert_no_secret: Callable[..., None]
) -> None:
    redactor = Redactor()
    redactor.register(CANARY)
    name = f"databricks.sql.created_{id(redactor)}"
    assert name not in logging.Logger.manager.loggerDict

    with quiet_driver_loggers(redactor):
        child = logging.getLogger(name)
        child.setLevel(logging.DEBUG)
        child.debug("token %s", CANARY)
    child.setLevel(logging.NOTSET)

    assert [record.name for record in root_handler.records] == [name]
    assert_no_secret(root_handler.text, CANARY)


def test_a_traceback_of_a_child_record_is_masked(
    root_handler: _Collect, assert_no_secret: Callable[..., None]
) -> None:
    redactor = Redactor()
    redactor.register(CANARY)
    child = logging.getLogger("psycopg.pool")
    own_level = logging.getLogger("mssql_python.connection")
    own_level.setLevel(logging.DEBUG)
    try:
        with quiet_driver_loggers(redactor):
            try:
                raise ValueError(f"login {CANARY}")
            except ValueError:
                child.critical("failed", exc_info=True)
                own_level.exception("failed again")
    finally:
        own_level.setLevel(logging.NOTSET)

    assert len(root_handler.records) == 2
    assert all(record.exc_info is None for record in root_handler.records)
    assert "ValueError: login ***" in root_handler.text
    assert_no_secret(root_handler.text, CANARY)


def test_a_record_of_another_logger_is_masked_only_when_it_holds_a_secret(
    root_handler: _Collect, assert_no_secret: Callable[..., None]
) -> None:
    redactor = Redactor()
    redactor.register(CANARY)
    app = logging.getLogger("my_pipeline")

    with quiet_driver_loggers(redactor):
        app.warning("rows %d password=kept", 3)
        try:
            raise KeyError("boom")
        except KeyError:
            app.error("leak %s", CANARY, exc_info=True)

    kept, masked = root_handler.records
    assert kept.args == (3,)
    assert kept.getMessage() == "rows 3 password=kept"
    assert masked.args is None
    assert masked.exc_info is None
    assert "KeyError: 'boom'" in masked.getMessage()
    assert_no_secret(root_handler.text, CANARY)


def test_a_record_with_bad_arguments_is_still_masked(root_handler: _Collect) -> None:
    redactor = Redactor()
    redactor.register(CANARY)

    with quiet_driver_loggers(redactor):
        logging.getLogger("psycopg.x").critical(f"bad {CANARY} %d", "not-a-number")

    assert root_handler.lines == ["psycopg.x CRITICAL bad *** %d"]


def test_overlapping_calls_mask_both_secrets_and_restore_the_factory(
    root_handler: _Collect, assert_no_secret: Callable[..., None]
) -> None:
    original = logging.getLogRecordFactory()
    filters = [list(logging.getLogger(name).filters) for name in DRIVER_LOGGERS]
    first, second = Redactor(), Redactor()
    first.register("first-secret-value-16")
    second.register("second-secret-value-16")
    both_in = threading.Barrier(2)
    first_left = threading.Event()
    second_logged = threading.Event()
    seen: dict[str, object] = {}

    def run_first() -> None:
        with quiet_driver_loggers(first):
            both_in.wait()
            logging.getLogger("snowflake.connector.a").critical(
                "first-secret-value-16 second-secret-value-16"
            )
            second_logged.wait()
        first_left.set()

    def run_second() -> None:
        with quiet_driver_loggers(second):
            both_in.wait()
            logging.getLogger("databricks.sql.b").critical(
                "second-secret-value-16 first-secret-value-16"
            )
            second_logged.set()
            first_left.wait()
            seen["factory"] = logging.getLogRecordFactory()
            logging.getLogger("databricks.sql.b").critical("after second-secret-value-16")

    threads = [threading.Thread(target=run_first), threading.Thread(target=run_second)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(timeout=10)

    assert_no_secret(root_handler.text, "first-secret-value-16", "second-secret-value-16")
    assert seen["factory"] is redact._redacting_factory
    assert len(root_handler.records) == 3
    assert logging.getLogRecordFactory() is original
    assert redact._active == ()
    assert [logging.getLogger(name).filters for name in DRIVER_LOGGERS] == filters
    logging.getLogger("psycopg.after").critical("first-secret-value-16")
    assert "first-secret-value-16" in root_handler.lines[-1]


def test_nested_calls_restore_the_previous_factory_only_at_the_end() -> None:
    original = logging.getLogRecordFactory()
    outer, inner = Redactor(), Redactor()
    with quiet_driver_loggers(outer):
        with quiet_driver_loggers(inner):
            assert redact._active == (outer, inner)
        assert logging.getLogRecordFactory() is redact._redacting_factory
        assert redact._active == (outer,)
    assert logging.getLogRecordFactory() is original


def test_a_factory_installed_during_the_call_is_kept_and_ours_passes_through(
    root_handler: _Collect, monkeypatch: pytest.MonkeyPatch
) -> None:
    original = logging.getLogRecordFactory()
    redactor = Redactor()
    redactor.register(CANARY)
    # Our factory stays in the chain this test builds; restore the module state afterwards.
    monkeypatch.setattr(redact, "_previous_factory", None)
    monkeypatch.setattr(redact, "_factory_in_chain", False)
    try:
        with quiet_driver_loggers(redactor):
            ours = logging.getLogRecordFactory()

            def theirs(*args: Any, **kwargs: Any) -> logging.LogRecord:
                return ours(*args, **kwargs)

            logging.setLogRecordFactory(theirs)
        assert logging.getLogRecordFactory() is theirs
        logging.getLogger("psycopg.x").critical("after %s", "plain")
        assert root_handler.lines[-1] == "psycopg.x CRITICAL after plain"
        # The next call reuses ours inside their chain instead of wrapping it again.
        with quiet_driver_loggers(redactor):
            assert logging.getLogRecordFactory() is theirs
            logging.getLogger("psycopg.x").critical("again %s", CANARY)
        assert root_handler.lines[-1] == "psycopg.x CRITICAL again ***"
    finally:
        logging.setLogRecordFactory(original)
