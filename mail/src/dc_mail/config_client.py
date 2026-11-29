"""The mail service's pull of the stored mail setup from identity (one conditional GET per send).

Not ``RuntimeSettingsClient``: that one caches for 30 s and answers ``None`` when it cannot read.
Here every send asks identity with the caller's own bearer and ``If-None-Match`` of the last
answer; ``304`` keeps the cached answer. Identity's last ``200`` or ``304`` is the only thing that
makes the cached answer fresh. When identity cannot be reached (connection error, timeout, 5xx),
the cached answer is used for at most ``max_stale_s`` after that last ``200`` or ``304``; later,
or with no earlier answer (a fresh pod), :class:`ConfigUnavailable` is raised and the caller sends
nothing. A refusal (401, 403, 409, any other status) is never served from the cache and drops it:
:class:`ConfigRefused` is raised at once. The caller never falls back to ``DC_SMTP_*`` on either.
"""

from __future__ import annotations

import asyncio
import time
from collections.abc import Callable
from dataclasses import dataclass

import httpx
import structlog
from dc_core.mail import MAIL_CONFIG_PATH, MailTransportConfigOut
from pydantic import ValidationError

_log = structlog.get_logger("dc_mail")

MAX_STALE_CEILING_S = 900.0


class ConfigUnavailable(Exception):  # noqa: N818 - name fixed by the plan interface
    """The stored mail setup cannot be read right now and no answer young enough can be used."""


class ConfigRefused(ConfigUnavailable):
    """Identity refused or did not understand the request (401, 403, 409, another status, a
    body that is not a mail setup). The cached answer is never used for it."""


@dataclass(frozen=True)
class FetchedConfig:
    """One answer of identity: the setup and the ETag it came with (None when it sent none)."""

    config: MailTransportConfigOut
    etag: str | None


class MailConfigClient:
    """Conditional GET of identity's mail config; keeps the last ``(etag, body)`` and when it was
    last confirmed."""

    def __init__(
        self,
        base_url: str,
        client: httpx.AsyncClient,
        *,
        max_stale_s: float = MAX_STALE_CEILING_S,
        clock: Callable[[], float] = time.monotonic,
        timeout_s: float = 2.0,
    ) -> None:
        self._url = f"{base_url.rstrip('/')}{MAIL_CONFIG_PATH}"
        self._http = client
        self._max_stale_s = min(max_stale_s, MAX_STALE_CEILING_S)
        self._clock = clock
        self._timeout = timeout_s
        self._last: FetchedConfig | None = None
        self._last_ok_at: float | None = None
        # One fetch at a time: an older answer that arrives late can never replace a newer one.
        self._lock = asyncio.Lock()

    async def get(self, bearer: str, *, force: bool = False) -> MailTransportConfigOut:
        """The stored setup. ``force=True`` sends no ``If-None-Match``."""
        return (await self.fetch(bearer, force=force)).config

    async def fetch(self, bearer: str, *, force: bool = False) -> FetchedConfig:
        """Like :meth:`get`, with the ETag of the answer (to tell whether a setup changed).

        Fetches run one at a time, so the request and every cache update of one fetch finish
        before the next fetch reads the cache."""
        async with self._lock:
            return await self._fetch(bearer, force=force)

    async def _fetch(self, bearer: str, *, force: bool) -> FetchedConfig:
        last = self._last
        headers = {"Authorization": f"Bearer {bearer}"}
        if last is not None and last.etag is not None and not force:
            headers["If-None-Match"] = last.etag
        try:
            response = await self._http.get(self._url, headers=headers, timeout=self._timeout)
        except httpx.HTTPError as exc:
            return self._reuse(type(exc).__name__)
        status = response.status_code
        if status == 304 and last is not None:
            self._last_ok_at = self._clock()
            return last
        if status == 200:
            try:
                body = MailTransportConfigOut.model_validate_json(response.content)
            except ValidationError:
                # A refusal like any other: the held answer is dropped so a later outage cannot
                # bring it back.
                _log.warning("mail_config_unusable", reason="invalid-body")
                self._last = self._last_ok_at = None
                raise ConfigRefused from None
            fetched = FetchedConfig(body, response.headers.get("etag"))
            self._last = fetched
            self._last_ok_at = self._clock()
            return fetched
        if status >= 500:
            return self._reuse(f"status-{status}")
        # 401, 403, 409, a 304 without a held answer or anything else: never served from cache,
        # and the held answer is dropped so a later outage cannot bring it back.
        _log.warning("mail_config_unusable", reason=f"status-{status}")
        self._last = self._last_ok_at = None
        raise ConfigRefused

    def _reuse(self, reason: str) -> FetchedConfig:
        """The last answer if identity confirmed it within the bound, else unavailable."""
        last, confirmed = self._last, self._last_ok_at
        if last is None or confirmed is None or self._clock() - confirmed > self._max_stale_s:
            _log.warning("mail_config_unusable", reason=reason, cached=False)
            raise ConfigUnavailable
        _log.warning("mail_config_unusable", reason=reason, cached=True)
        return last
