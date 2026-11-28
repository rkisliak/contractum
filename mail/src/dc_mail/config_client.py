"""The mail service's pull of the stored mail setup from identity (one conditional GET per send).

Not ``RuntimeSettingsClient``: that one caches for 30 s and answers ``None`` when it cannot read.
Here every send asks identity with the caller's own bearer and ``If-None-Match`` of the last
answer; ``304`` keeps the cached answer. When identity cannot answer, the last answer is reused
only after a connection error, a timeout or a 5xx; with no earlier answer, or after a refusal
(401, 403, 409) or an unusable body, :class:`ConfigUnavailable` is raised and the caller sends
nothing. The caller never falls back to ``DC_SMTP_*`` on that error.
"""

from __future__ import annotations

import httpx
import structlog
from dc_core.mail import MAIL_CONFIG_PATH, MailTransportConfigOut
from pydantic import ValidationError

_log = structlog.get_logger("dc_mail")


class ConfigUnavailable(Exception):  # noqa: N818 - name fixed by the plan interface
    """The stored mail setup cannot be read right now and there is no earlier answer to use."""


class MailConfigClient:
    """Conditional GET of identity's mail config; keeps the last ``(etag, body)``."""

    def __init__(self, base_url: str, client: httpx.AsyncClient, *, timeout_s: float = 2.0) -> None:
        self._url = f"{base_url.rstrip('/')}{MAIL_CONFIG_PATH}"
        self._http = client
        self._timeout = timeout_s
        self._last: tuple[str, MailTransportConfigOut] | None = None

    async def get(self, bearer: str) -> MailTransportConfigOut:
        last = self._last
        headers = {"Authorization": f"Bearer {bearer}"}
        if last is not None:
            headers["If-None-Match"] = last[0]
        try:
            response = await self._http.get(self._url, headers=headers, timeout=self._timeout)
        except httpx.HTTPError as exc:
            return self._reuse(last, type(exc).__name__)
        status = response.status_code
        if status == 304 and last is not None:
            return last[1]
        if status == 200:
            etag = response.headers.get("etag")
            try:
                body = MailTransportConfigOut.model_validate_json(response.content)
            except ValidationError:
                _log.warning("mail_config_unusable", reason="invalid-body")
                raise ConfigUnavailable from None
            if etag:
                self._last = (etag, body)
            return body
        if status >= 500:
            return self._reuse(last, f"status-{status}")
        # 401, 403, 409, a 304 without a held answer or anything else: never served from cache.
        _log.warning("mail_config_unusable", reason=f"status-{status}")
        raise ConfigUnavailable

    @staticmethod
    def _reuse(
        last: tuple[str, MailTransportConfigOut] | None, reason: str
    ) -> MailTransportConfigOut:
        _log.warning("mail_config_unusable", reason=reason, cached=last is not None)
        if last is None:
            raise ConfigUnavailable
        return last[1]
