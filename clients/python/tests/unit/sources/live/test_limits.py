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
    assert deadline.fired
    assert deadline.expired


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

    assert deadline.fired
    assert deadline.cancel_failed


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


def test_a_hung_cancel_lets_the_block_end_after_the_grace(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(limits, "CANCEL_GRACE", 0.2)
    started = threading.Event()
    release = threading.Event()
    # Frees the hung cancel later, so a watchdog that waits for it fails on time, not by hanging.
    rescue = threading.Timer(3, release.set)
    rescue.start()

    def cancel() -> None:
        started.set()
        release.wait()

    deadline = Deadline(0.01)
    try:
        with deadline.watchdog(cancel):
            assert started.wait(2)
            began = time.monotonic()
        ended = time.monotonic() - began

        assert ended < 0.2 + 1.0
        assert deadline.fired
        assert deadline.expired
        assert deadline.cancel_stalled
        assert not deadline.cancel_failed
        assert not deadline.wait_for_cancel(0)
    finally:
        release.set()
        rescue.cancel()
    assert deadline.wait_for_cancel(2)


def test_the_block_end_waits_for_a_running_cancel_within_the_grace() -> None:
    started = threading.Event()

    def cancel() -> None:
        started.set()
        time.sleep(0.1)
        raise RuntimeError("cancel request refused")

    deadline = Deadline(0.01)
    with deadline.watchdog(cancel):
        assert started.wait(2)

    assert deadline.cancel_failed
    assert not deadline.cancel_stalled
    assert deadline.wait_for_cancel(0)


def test_a_timer_racing_the_block_end_never_starts_a_cancel_after_it() -> None:
    late: list[int] = []
    for _ in range(200):
        ended = threading.Event()
        calls: list[bool] = []

        def cancel(ended: threading.Event = ended, calls: list[bool] = calls) -> None:
            calls.append(ended.is_set())

        deadline = Deadline(0.0005)
        with deadline.watchdog(cancel):
            time.sleep(0.0005)
        ended.set()
        fired = deadline.fired
        time.sleep(0.002)

        assert calls == ([False] if fired else [])
        assert deadline.fired == fired
        assert not deadline.cancel_stalled
        late.extend(1 for called_after in calls if called_after)
    assert late == []


class _SilentTimer:
    """A timer that never fires: the block end alone decides about the cancel."""

    def __init__(self, interval: float, function: object, args: object = ()) -> None:
        self.daemon = False

    def start(self) -> None:
        pass

    def cancel(self) -> None:
        pass


def _no_timer(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(limits.threading, "Timer", _SilentTimer)


def test_a_block_that_ends_after_the_time_is_up_cancels_once_itself(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _no_timer(monkeypatch)
    calls: list[str] = []
    deadline = Deadline(0.01)

    with deadline.watchdog(lambda: calls.append(threading.current_thread().name)):
        time.sleep(0.02)
        assert deadline.expired
        assert not deadline.fired

    assert len(calls) == 1
    assert calls[0] != threading.current_thread().name
    assert deadline.fired
    assert not deadline.cancel_stalled
    assert not deadline.cancel_failed
    deadline._fire(lambda: calls.append("late timer"))
    assert len(calls) == 1


def test_a_block_that_ends_before_the_time_is_up_never_cancels(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _no_timer(monkeypatch)
    calls: list[int] = []
    deadline = Deadline(30)

    with pytest.raises(ValueError), deadline.watchdog(lambda: calls.append(1)):
        raise ValueError("driver error")

    assert calls == []
    assert not deadline.fired


def test_a_block_that_fails_after_the_time_is_up_still_cancels(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _no_timer(monkeypatch)
    calls: list[int] = []
    deadline = Deadline(0.01)

    def fail_late() -> None:
        with deadline.watchdog(lambda: calls.append(1)):
            time.sleep(0.02)
            raise ValueError("driver error")

    with pytest.raises(ValueError):
        fail_late()

    assert calls == [1]
    assert deadline.fired


def test_ctrl_c_after_the_time_is_up_leaves_the_cancel_to_the_caller(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _no_timer(monkeypatch)
    calls: list[int] = []
    deadline = Deadline(0.01)

    with pytest.raises(KeyboardInterrupt), deadline.watchdog(lambda: calls.append(1)):
        time.sleep(0.02)
        raise KeyboardInterrupt

    assert calls == []
    assert not deadline.fired


def test_a_hung_cancel_at_the_block_end_is_bounded_by_the_grace(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _no_timer(monkeypatch)
    monkeypatch.setattr(limits, "CANCEL_GRACE", 0.2)
    release = threading.Event()
    deadline = Deadline(0.01)
    try:
        with deadline.watchdog(lambda: release.wait() and None):
            time.sleep(0.02)
            began = time.monotonic()

        assert time.monotonic() - began < 0.2 + 1.0
        assert deadline.fired
        assert deadline.cancel_stalled
    finally:
        release.set()
    assert deadline.wait_for_cancel(2)


def test_a_failing_cancel_at_the_block_end_is_recorded(monkeypatch: pytest.MonkeyPatch) -> None:
    _no_timer(monkeypatch)

    def cancel() -> None:
        raise RuntimeError("cancel request refused")

    deadline = Deadline(0.01)
    with deadline.watchdog(cancel):
        time.sleep(0.02)

    assert deadline.fired
    assert deadline.cancel_failed
    assert not deadline.cancel_stalled
