"""The Microsoft Graph transport of the dispatch: a token provider and ``sendMail``.

Graph is reached with plain HTTP through the shared ``dc_core.http`` client (no Microsoft SDK).
The only credential is the stored client secret; it is passed per call, kept in memory only and
never logged. Retries are limited to what cannot create a duplicate message: a 429 (waiting as
long as Graph asks, within a bound), a connection that never started, and one 401 after one forced
token refresh. A 5xx or a read timeout after the request went out is never retried. Every failure
leaves as a :class:`DeliveryFailed` carrying one closed code and nothing else.
"""

from __future__ import annotations

import asyncio
import hashlib
import time
from collections.abc import Awaitable, Callable
from datetime import UTC, datetime
from email.utils import parsedate_to_datetime
from typing import Any, Literal
from urllib.parse import quote, urlsplit
from weakref import WeakValueDictionary

import httpx
import structlog
from dc_core.mail import MailGraphConfig, MailOutcome, MailSendOut

from dc_mail.settings import MailSettings
from dc_mail.transport import DeliveryFailed, MailMessage

_log = structlog.get_logger("dc_mail")

# Send the sender's display name next to the mailbox address. A real tenant may ignore or refuse a
# name that differs from the mailbox owner's; turning this off sends the address only.
SEND_DISPLAY_NAME = True


def graph_scope(base_url: str) -> str:
    """The client-credentials scope for the Graph at ``base_url``: its origin plus ``/.default``.

    The token must be issued for the Graph the mail is sent to, so a national cloud's base URL
    (for example ``https://graph.microsoft.us/v1.0``) asks for that cloud's scope.
    """
    parts = urlsplit(base_url)
    return f"{parts.scheme}://{parts.netloc}/.default"


# A token is refreshed this long before Microsoft says it expires.
TOKEN_REFRESH_MARGIN_S = 300.0
_MAX_TOKEN_LIFETIME_S = 86400.0
_MAX_CACHED_TOKENS = 16
# A 429 is retried only while the total wait stays inside this bound and for this many sends.
MAX_THROTTLE_WAIT_S = 30.0
MAX_THROTTLE_SENDS = 3
DEFAULT_RETRY_AFTER_S = 2.0
# A connection that never started is retried this many more times.
MAX_CONNECT_RETRIES = 2

Stage = Literal["token", "send"]
_TokenKey = tuple[str, str, str]


def classify_graph(result: int | BaseException, *, stage: Stage = "send") -> MailOutcome:
    """The one mapping from a Graph status or transport exception to a closed failure code."""
    if isinstance(result, BaseException):
        return "graph-unreachable" if isinstance(result, httpx.HTTPError) else "graph-error"
    if result == 429:
        return "graph-throttled"
    if stage == "token":
        if 400 <= result < 500:
            return "graph-token-refused"
        return "graph-unreachable" if result >= 500 else "graph-error"
    if result == 401:
        return "graph-token-refused"
    if result in (403, 404):
        return "graph-forbidden"
    return "graph-error"


def _fail(result: int | BaseException, *, stage: Stage = "send") -> DeliveryFailed:
    """The failure for ``result``, logged by class name and code only (never the response)."""
    code = classify_graph(result, stage=stage)
    _log.warning(
        "mail_graph_failed",
        stage=stage,
        outcome=code,
        error=type(result).__name__ if isinstance(result, BaseException) else None,
        status=None if isinstance(result, BaseException) else result,
    )
    return DeliveryFailed(code)


def _retry_after_s(response: httpx.Response) -> float:
    """Seconds Graph asks to wait (a number or an HTTP date); a default when absent or unusable."""
    value = response.headers.get("retry-after", "").strip()
    if not value:
        return DEFAULT_RETRY_AFTER_S
    if value.isascii() and value.isdigit():
        return float(value)
    try:
        when = parsedate_to_datetime(value)
    except TypeError, ValueError:
        return DEFAULT_RETRY_AFTER_S
    if when.tzinfo is None:
        when = when.replace(tzinfo=UTC)
    return max((when - datetime.now(UTC)).total_seconds(), 0.0)


class GraphTokenProvider:
    """Client-credentials tokens for Microsoft Graph, cached and refreshed single-flight.

    The cache key is the tenant, the client id and a SHA-256 fingerprint of the secret that lives
    only in this process, so a changed secret never reuses an old token and the secret itself is
    never a key.
    """

    def __init__(
        self,
        settings: MailSettings,
        http: httpx.AsyncClient,
        *,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self._settings = settings
        self._http = http
        self._clock = clock
        # key -> (token, usable until, generation)
        self._cache: dict[_TokenKey, tuple[str, float, int]] = {}
        self._locks: WeakValueDictionary[_TokenKey, asyncio.Lock] = WeakValueDictionary()
        self._generation = 0

    async def token(
        self, tenant_id: str, client_id: str, secret: str, *, force: bool = False
    ) -> str:
        """A usable access token; ``force`` fetches a new one (after Graph refused the last)."""
        key: _TokenKey = (tenant_id, client_id, hashlib.sha256(secret.encode()).hexdigest())
        seen = self._cache.get(key)
        seen_generation = seen[2] if seen else -1
        if not force and (token := self._fresh(key)) is not None:
            return token
        lock = self._locks.get(key)
        if lock is None:
            lock = self._locks.setdefault(key, asyncio.Lock())
        async with lock:
            current = self._cache.get(key)
            if current is not None and self._clock() < current[1]:
                # Another caller refreshed while this one waited: its token is the new one.
                if not force or current[2] != seen_generation:
                    return current[0]
            token, lifetime = await self._fetch(tenant_id, client_id, secret)
            self._store(key, token, lifetime)
            return token

    def _fresh(self, key: _TokenKey) -> str | None:
        entry = self._cache.get(key)
        if entry is None or self._clock() >= entry[1]:
            return None
        return entry[0]

    def _store(self, key: _TokenKey, token: str, lifetime_s: float) -> None:
        now = self._clock()
        for stale in [k for k, (_, until, _) in self._cache.items() if now >= until]:
            del self._cache[stale]
        while len(self._cache) >= _MAX_CACHED_TOKENS:
            del self._cache[next(iter(self._cache))]
        self._generation += 1
        self._cache[key] = (token, now + lifetime_s - TOKEN_REFRESH_MARGIN_S, self._generation)

    async def _fetch(self, tenant_id: str, client_id: str, secret: str) -> tuple[str, float]:
        url = self._settings.mail_graph_token_url_template.replace(
            "{tenant_id}", quote(tenant_id, safe="")
        )
        try:
            response = await self._http.post(
                url,
                data={
                    "grant_type": "client_credentials",
                    "client_id": client_id,
                    "client_secret": secret,
                    "scope": graph_scope(self._settings.mail_graph_base_url),
                },
                timeout=self._settings.mail_graph_timeout_s,
            )
        except httpx.HTTPError as exc:
            raise _fail(exc, stage="token") from None
        if response.status_code != 200:
            raise _fail(response.status_code, stage="token")
        try:
            body: Any = response.json()
            token = body["access_token"]
            lifetime = float(body["expires_in"])
        except ValueError, KeyError, TypeError:
            raise _fail(ValueError("malformed token response"), stage="token") from None
        if not isinstance(token, str) or not token:
            raise _fail(ValueError("malformed token response"), stage="token")
        return token, min(max(lifetime, 0.0), _MAX_TOKEN_LIFETIME_S)


class _ConnectBudget:
    """The connection retries of one send."""

    def __init__(self) -> None:
        self._retries = 0

    def take(self) -> bool:
        if self._retries >= MAX_CONNECT_RETRIES:
            return False
        self._retries += 1
        return True


class _Throttle:
    """The 429 budget of one send: how often it was throttled and how long it has waited."""

    def __init__(self) -> None:
        self._sends = 0
        self._waited_s = 0.0

    def next_wait_s(self, response: httpx.Response) -> float | None:
        """The wait Graph asks for, or ``None`` when the budget does not cover it."""
        self._sends += 1
        wait_s = _retry_after_s(response)
        if self._sends >= MAX_THROTTLE_SENDS or self._waited_s + wait_s > MAX_THROTTLE_WAIT_S:
            return None
        self._waited_s += wait_s
        return wait_s


class GraphTransport:
    """Sends through Microsoft Graph as the stored mailbox, with the stored client secret."""

    def __init__(
        self,
        settings: MailSettings,
        http: httpx.AsyncClient,
        *,
        sleep: Callable[[float], Awaitable[None]] = asyncio.sleep,
        tokens: GraphTokenProvider | None = None,
    ) -> None:
        self._settings = settings
        self._http = http
        self._sleep = sleep
        self._tokens = tokens or GraphTokenProvider(settings, http)
        # At most four sendMail requests are in flight in one mail process.
        self._slots = asyncio.Semaphore(4)

    async def _post_once(
        self, url: str, body: dict[str, Any], token: str, connects: _ConnectBudget
    ) -> httpx.Response | None:
        """One ``sendMail`` call; ``None`` when no connection was made and a retry is allowed."""
        try:
            async with self._slots:
                return await self._http.post(
                    url,
                    json=body,
                    headers={"Authorization": f"Bearer {token}"},
                    timeout=self._settings.mail_graph_timeout_s,
                )
        except (httpx.ConnectError, httpx.ConnectTimeout) as exc:
            # Nothing reached Graph, so a retry cannot duplicate the message.
            if not connects.take():
                raise _fail(exc) from None
            return None
        except httpx.HTTPError as exc:
            # The request may have been sent: never retried.
            raise _fail(exc) from None

    async def send(self, target: MailGraphConfig, secret: str, message: MailMessage) -> MailSendOut:
        """Send ``message`` as ``target.mailbox`` (the caller's from address is never used).

        Graph answers 202 for an accepted message: acceptance, not delivery, and with no
        per-recipient result, so every recipient counts as accepted.
        """
        base = self._settings.mail_graph_base_url
        url = f"{base}/users/{quote(target.mailbox, safe='')}/sendMail"
        body = _body(target.mailbox, message)
        token = await self._tokens.token(target.tenant_id, target.client_id, secret)
        refreshed = False
        connects = _ConnectBudget()
        throttle = _Throttle()
        while True:
            response = await self._post_once(url, body, token, connects)
            if response is None:
                continue
            status = response.status_code
            if status == 202:
                return MailSendOut(accepted=len(message.to), refused=0, deferred=0)
            if status == 401 and not refreshed:
                # Refused before processing: one retry with a fresh token cannot duplicate.
                refreshed = True
                token = await self._tokens.token(
                    target.tenant_id, target.client_id, secret, force=True
                )
                continue
            wait_s = throttle.next_wait_s(response) if status == 429 else None
            if wait_s is None:
                raise _fail(status)
            await self._sleep(wait_s)


def _body(mailbox: str, message: MailMessage) -> dict[str, Any]:
    sender: dict[str, str] = {"address": mailbox}
    if SEND_DISPLAY_NAME and message.from_name:
        sender["name"] = message.from_name
    return {
        "message": {
            "subject": message.subject,
            "body": {"contentType": "Text", "content": message.text},
            "toRecipients": [{"emailAddress": {"address": address}} for address in message.to],
            "from": {"emailAddress": sender},
        },
        "saveToSentItems": True,
    }
