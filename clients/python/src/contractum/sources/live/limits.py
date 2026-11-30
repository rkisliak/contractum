"""How much a live read may take: rows, bytes and wall-clock time.

A sample reads at most ``--limit`` rows (``DEFAULT_ROWS`` when none is given, at most
``MAX_ROWS``), stops once it holds ``MAX_BYTES`` of Arrow data, and is bounded by a wall-clock
deadline of ``--timeout`` seconds (``DEFAULT_TIMEOUT``, at most ``MAX_TIMEOUT``). A value outside
a range is a ``UsageError``, never clamped. Connecting is bounded by ``CONNECT_TIMEOUT``.

Server statement timeouts do not bound a streamed read (each fetch is its own statement), so the
deadline is kept here, on the client: ``Deadline.watchdog(cancel)`` runs one timer thread for the
read and calls the engine's cancel when the time is up. The timer is always stopped when the
read ends, cancels at most once, and nothing is retried after a timeout. A read that leaves the
block after the time is up, before the timer claimed the cancel, has the cancel run by the block
end instead, so the statement still running on the server is stopped. The cancel runs outside
the deadline's lock, and the read waits at most ``CANCEL_GRACE`` seconds for a cancel that is
still running when the read ends; a cancel that takes longer is ``cancel_stalled`` and the read
goes on without it.
"""

from __future__ import annotations

import threading
import time
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from dataclasses import dataclass

from contractum.errors import UsageError

DEFAULT_ROWS = 10_000
"""Rows a sample reads when no ``--limit`` is given."""
MAX_ROWS = 1_000_000
"""The largest ``--limit`` of a live read."""
MAX_BYTES = 256 * 1024 * 1024
"""A read stops once it holds this many bytes of Arrow data (256 MiB)."""
CONNECT_TIMEOUT = 30
"""Seconds to open the connection and sign in."""
DEFAULT_TIMEOUT = 60
"""Seconds a read may take when no ``--timeout`` is given."""
MAX_TIMEOUT = 600
"""The largest ``--timeout``, in seconds."""
CANCEL_GRACE = 5.0
"""Seconds the end of a read waits for a running cancel before it gives up on it."""


@dataclass(frozen=True)
class SampleLimits:
    """The checked bounds of one read: at most ``rows`` rows within ``timeout`` seconds."""

    rows: int
    timeout: int


def checked_limits(limit: int | None, timeout: int | None) -> SampleLimits:
    """The bounds of a live read; None takes the default, a value out of range is refused."""
    rows = DEFAULT_ROWS if limit is None else _checked("--limit", limit, MAX_ROWS, "rows")
    seconds = (
        DEFAULT_TIMEOUT if timeout is None else _checked("--timeout", timeout, MAX_TIMEOUT, "s")
    )
    return SampleLimits(rows, seconds)


def _checked(option: str, value: int, most: int, unit: str) -> int:
    if isinstance(value, bool) or not isinstance(value, int) or not 1 <= value <= most:
        raise UsageError(
            f"{option} for a live source must be a whole number from 1 to {most:,}",
            hint=f"the largest {option} is {most:,} {unit}",
        )
    return value


class Deadline:
    """A wall-clock deadline ``seconds`` from now (``time.monotonic``).

    The lock guards only the state changes: a block opens and closes the watchdog, and the timer
    claims the one cancel (``fired``) while the block is open. The cancel itself runs after the
    lock is released, so a cancel that hangs (a network abort or close) never holds the lock the
    end of the block needs.
    """

    def __init__(self, seconds: float) -> None:
        self.seconds = seconds
        self._ends = time.monotonic() + seconds
        self._lock = threading.Lock()
        self._fired = False
        self._open = False
        self._cancel_done = threading.Event()
        self.cancel_failed = False
        self.cancel_stalled = False

    def remaining(self) -> float:
        """Seconds left, never below zero."""
        return max(0.0, self._ends - time.monotonic())

    @property
    def expired(self) -> bool:
        """The time is up, or the watchdog already cancelled the running statement."""
        return self._fired or time.monotonic() >= self._ends

    @property
    def fired(self) -> bool:
        """The watchdog called the cancel callback."""
        return self._fired

    def wait_for_cancel(self, timeout: float | None = None) -> bool:
        """Wait until the cancel returned or raised; False when it is still running."""
        return self._cancel_done.wait(timeout)

    @contextmanager
    def watchdog(self, cancel: Callable[[], None]) -> Iterator[None]:
        """Call ``cancel`` once if the deadline passes while the block runs.

        One timer thread per block; it is stopped when the block ends, and ``cancel`` is never
        started after that. A ``cancel`` that fails is not raised in the timer thread (nothing
        would see it there): the read then ends when the running statement returns, and the
        deadline still reports expired. A block that ends after the time is up (not by Ctrl-C)
        while the timer has not claimed the cancel yet claims it itself: the statement may still
        run on the server. A ``cancel`` still running when the block ends gets at most
        ``CANCEL_GRACE`` seconds; after that the block ends anyway and ``cancel_stalled`` tells
        the caller that the connection may be unusable.
        """
        timer = threading.Timer(self.remaining(), self._fire, args=(cancel,))
        timer.daemon = True
        with self._lock:
            self._open = True
        timer.start()
        interrupted = False
        try:
            yield
        except BaseException as exc:
            interrupted = not isinstance(exc, Exception)
            raise
        finally:
            timer.cancel()
            with self._lock:
                self._open = False
                late = not self._fired and not interrupted and time.monotonic() >= self._ends
                if late:
                    self._fired = True
                firing = self._fired
            if late:
                # Run where a hang cannot hold the reader: the grace below bounds the wait.
                threading.Thread(target=self._run, args=(cancel,), daemon=True).start()
            if firing and not self._cancel_done.wait(CANCEL_GRACE):
                self.cancel_stalled = True

    def _fire(self, cancel: Callable[[], None]) -> None:
        with self._lock:
            if not self._open or self._fired:
                return
            self._fired = True
        self._run(cancel)

    def _run(self, cancel: Callable[[], None]) -> None:
        """Call the claimed ``cancel`` outside the lock and record how it ended."""
        try:
            cancel()
        except Exception:
            # The timer thread has no caller to raise to; the reader sees ``cancel_failed``.
            self.cancel_failed = True
        finally:
            self._cancel_done.set()


__all__ = [
    "CANCEL_GRACE",
    "CONNECT_TIMEOUT",
    "DEFAULT_ROWS",
    "DEFAULT_TIMEOUT",
    "MAX_BYTES",
    "MAX_ROWS",
    "MAX_TIMEOUT",
    "Deadline",
    "SampleLimits",
    "checked_limits",
]
