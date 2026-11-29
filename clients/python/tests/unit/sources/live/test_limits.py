"""The bounds of a live read: ranges, defaults and the wall-clock watchdog."""

from __future__ import annotations

import threading
import time

import pytest

from contractum.errors import UsageError
from contractum.report.text import STOP_TEXT
from contractum.sources.live import limits
from contractum.sources.live.limits import (
    DEFAULT_ROWS,
    DEFAULT_TIMEOUT,
    MAX_BYTES,
    MAX_ROWS,
    MAX_TIMEOUT,
    Deadline,
    SampleLimits,
    checked_limits,
)


def test_the_constants_are_the_decided_values() -> None:
    assert (DEFAULT_ROWS, MAX_ROWS) == (10_000, 1_000_000)
    assert MAX_BYTES == 256 * 1024 * 1024
    assert (limits.CONNECT_TIMEOUT, DEFAULT_TIMEOUT, MAX_TIMEOUT) == (30, 60, 600)


def test_the_report_names_the_byte_cap_of_this_module() -> None:
    assert STOP_TEXT["bytes"] == f"{MAX_BYTES // (1024 * 1024)} MiB limit"


def test_none_takes_the_defaults() -> None:
    assert checked_limits(None, None) == SampleLimits(DEFAULT_ROWS, DEFAULT_TIMEOUT)


@pytest.mark.parametrize("limit", [1, 1_000_000])
def test_the_row_range_ends_are_accepted(limit: int) -> None:
    assert checked_limits(limit, None).rows == limit


@pytest.mark.parametrize("timeout", [1, 600])
def test_the_timeout_range_ends_are_accepted(timeout: int) -> None:
    assert checked_limits(None, timeout).timeout == timeout


@pytest.mark.parametrize(
    ("limit", "timeout", "option"),
    [
        (0, None, "--limit"),
        (1_000_001, None, "--limit"),
        (-1, None, "--limit"),
        (None, 0, "--timeout"),
        (None, 601, "--timeout"),
        (True, None, "--limit"),
    ],
)
def test_a_value_out_of_range_is_a_usage_error_never_clamped(
    limit: int | None, timeout: int | None, option: str
) -> None:
    with pytest.raises(UsageError) as raised:
        checked_limits(limit, timeout)

    assert option in str(raised.value)
    assert "from 1 to" in str(raised.value)


def test_a_deadline_counts_down_and_expires() -> None:
    deadline = Deadline(0.05)

    assert 0 < deadline.remaining() <= 0.05
    assert not deadline.expired
    time.sleep(0.06)
    assert deadline.expired
    assert deadline.remaining() == 0.0
    assert not deadline.fired


def test_the_watchdog_cancels_once_when_the_time_is_up() -> None:
    calls: list[str] = []
    fired = threading.Event()

    def cancel() -> None:
        calls.append(threading.current_thread().name)
        fired.set()

    deadline = Deadline(0.05)
    with deadline.watchdog(cancel):
        assert fired.wait(2)
        time.sleep(0.05)

    assert len(calls) == 1
    assert calls[0] != threading.current_thread().name
    assert deadline.fired and deadline.expired


def test_the_watchdog_never_cancels_after_the_block_ended() -> None:
    calls: list[int] = []
    deadline = Deadline(0.05)

    with deadline.watchdog(lambda: calls.append(1)):
        pass
    time.sleep(0.1)

    assert calls == []
    assert not deadline.fired


def test_a_cancel_that_fails_is_recorded_not_raised_in_the_timer() -> None:
    fired = threading.Event()

    def cancel() -> None:
        fired.set()
        raise RuntimeError("cancel request refused")

    deadline = Deadline(0.01)
    with deadline.watchdog(cancel):
        assert fired.wait(2)
        time.sleep(0.02)

    assert deadline.fired and deadline.cancel_failed


def test_the_watchdog_stops_its_timer_when_the_block_raises() -> None:
    deadline = Deadline(30)
    before = threading.active_count()

    with pytest.raises(KeyboardInterrupt), deadline.watchdog(lambda: None):
        raise KeyboardInterrupt

    time.sleep(0.05)
    assert threading.active_count() <= before


def test_a_late_timer_after_the_block_never_cancels() -> None:
    calls: list[int] = []
    deadline = Deadline(30)

    with deadline.watchdog(lambda: calls.append(1)):
        pass
    deadline._fire(lambda: calls.append(2))

    assert calls == []
    assert not deadline.fired
