"""The write-back of the last send: mail tells identity the outcome code, in the background.

Identity shows it on the Mail tab ("last send"). The report carries one code of the closed
``MailOutcome`` set and nothing else, with the caller's own bearer. It never delays or fails a
send: ``report`` only puts a small item on a bounded queue and one background task posts it.

- At most one report per 60 s for the same outcome; a different outcome is reported at once.
- A full queue drops the report (counted, logged by reason).
- A failed post is logged with the exception class only and is never retried: the next send
  reports again.
"""

from __future__ import annotations

import asyncio
import contextlib
import time
from collections.abc import Callable
from typing import Final

import httpx
import structlog
from dc_core.mail import MAIL_STATUS_PATH, MailOutcome, MailStatusIn

_log = structlog.get_logger("dc_mail")

THROTTLE_S: Final = 60.0
QUEUE_SIZE: Final = 64


class StatusReporter:
    """Bounded, throttled, background reporter of the last send outcome."""

    def __init__(
        self,
        base_url: str,
        client: httpx.AsyncClient,
        *,
        clock: Callable[[], float] = time.monotonic,
        timeout_s: float = 2.0,
        queue_size: int = QUEUE_SIZE,
    ) -> None:
        self._url = f"{base_url.rstrip('/')}{MAIL_STATUS_PATH}"
        self._http = client
        self._clock = clock
        self._timeout = timeout_s
        self._queue: asyncio.Queue[tuple[str, MailOutcome]] = asyncio.Queue(maxsize=queue_size)
        self._task: asyncio.Task[None] | None = None
        self._last: tuple[MailOutcome, float] | None = None
        self.dropped = 0

    def start(self) -> None:
        """Start the background task (the lifespan does this)."""
        if self._task is None:
            self._task = asyncio.create_task(self._run(), name="mail-status-reporter")

    async def stop(self) -> None:
        """Stop the background task; reports still queued are dropped."""
        task, self._task = self._task, None
        if task is not None:
            task.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await task

    def report(self, bearer: str, outcome: MailOutcome) -> None:
        """Queue ``outcome`` for identity unless the same outcome was reported under 60 s ago.

        Never blocks and never raises.
        """
        now = self._clock()
        last = self._last
        if last is not None and last[0] == outcome and now - last[1] < THROTTLE_S:
            return
        try:
            self._queue.put_nowait((bearer, outcome))
        except asyncio.QueueFull:
            self.dropped += 1
            _log.warning("mail_status_dropped", reason="queue-full", dropped=self.dropped)
            return
        self._last = (outcome, now)

    async def join(self) -> None:
        """Wait until every queued report was posted or failed (for tests and shutdown checks)."""
        await self._queue.join()

    async def _run(self) -> None:
        while True:
            bearer, outcome = await self._queue.get()
            try:
                await self._post(bearer, outcome)
            finally:
                self._queue.task_done()

    async def _post(self, bearer: str, outcome: MailOutcome) -> None:
        try:
            response = await self._http.post(
                self._url,
                content=MailStatusIn(outcome=outcome).model_dump_json(),
                headers={"Authorization": f"Bearer {bearer}", "Content-Type": "application/json"},
                timeout=self._timeout,
            )
        except Exception as exc:  # noqa: BLE001 - nothing may stop the reporter; class name only
            _log.warning("mail_status_failed", reason=type(exc).__name__)
            return
        if response.status_code >= 300:
            _log.warning("mail_status_failed", reason=f"status-{response.status_code}")
