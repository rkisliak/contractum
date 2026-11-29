"""The redactor: registered secrets, secret patterns, exception chains, driver loggers, threads."""

from __future__ import annotations

import gc
import logging
import threading
import urllib.parse
from collections.abc import Callable

import pytest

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
            seen["filters"] = len(logger.filters)
            seen["text"] = second.clean("second-secret-value-16 first-secret-value-16")

    threads = [threading.Thread(target=run_first), threading.Thread(target=run_second)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(timeout=10)

    assert seen["level"] == logging.CRITICAL
    assert seen["filters"] == 1
    # Each redactor holds only its own secret; neither removed the other's.
    assert seen["text"] == "*** first-secret-value-16"
    assert first.clean("first-secret-value-16") == MASK
    assert logging.getLogger("psycopg").level == logging.NOTSET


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


def test_a_record_with_formatted_traceback_text_is_masked_too() -> None:
    redactor = Redactor()
    redactor.register(CANARY)
    record = logging.LogRecord("psycopg", logging.CRITICAL, __file__, 1, "msg", None, None)
    record.exc_text = f"Traceback: {CANARY}"
    with quiet_driver_loggers(redactor):
        filter_ = logging.getLogger("psycopg").filters[0]
        assert filter_.filter(record) is True
    assert record.msg == "msg\nTraceback: ***"
    assert record.exc_text is None
