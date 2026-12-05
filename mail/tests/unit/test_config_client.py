"""The mail config pull: conditional GET, the hard stale bound and the refusals."""

from __future__ import annotations

import asyncio
from collections.abc import Callable
from typing import Any

import httpx
import pytest
from dc_mail.config_client import ConfigRefused, ConfigUnavailable, MailConfigClient

pytestmark = pytest.mark.unit

GOOD = {"revision": 1, "provider": None}


class _Clock:
    def __init__(self) -> None:
        self.now = 0.0

    def __call__(self) -> float:
        return self.now


class _Identity:
    """A scripted identity: ``mode`` is ``ok`` (200 or 304 on a matching ETag), an HTTP status,
    ``timeout`` or ``down``."""

    def __init__(self) -> None:
        self.mode: str | int = "ok"
        self.etag = '"r1"'
        self.seen: list[dict[str, str]] = []
        self.body: bytes = b'{"revision": 1, "provider": null}'

    def __call__(self, request: httpx.Request) -> httpx.Response:
        self.seen.append(dict(request.headers))
        if self.mode == "timeout":
            raise httpx.ReadTimeout("slow", request=request)
        if self.mode == "down":
            raise httpx.ConnectError("down", request=request)
        if isinstance(self.mode, int):
            return httpx.Response(self.mode)
        if request.headers.get("if-none-match") == self.etag:
            return httpx.Response(304, headers={"ETag": self.etag})
        return httpx.Response(200, content=self.body, headers={"ETag": self.etag})


def _client(
    identity: Callable[[httpx.Request], httpx.Response], clock: _Clock, **kwargs: Any
) -> MailConfigClient:
    http = httpx.AsyncClient(transport=httpx.MockTransport(identity))
    return MailConfigClient("http://identity.test", http, clock=clock, **kwargs)


async def test_the_cached_answer_is_used_up_to_the_bound_and_not_after() -> None:
    clock, identity = _Clock(), _Identity()
    client = _client(identity, clock, max_stale_s=900)
    first = await client.get("tok")
    identity.mode = 500
    clock.now = 899
    assert await client.get("tok") == first
    clock.now = 901
    with pytest.raises(ConfigUnavailable) as caught:
        await client.get("tok")
    assert not isinstance(caught.value, ConfigRefused)


async def test_a_failure_does_not_extend_the_bound() -> None:
    clock, identity = _Clock(), _Identity()
    client = _client(identity, clock, max_stale_s=900)
    await client.get("tok")
    identity.mode = "timeout"
    clock.now = 899
    await client.get("tok")  # served from the cache, and says nothing about identity's health
    clock.now = 1000
    with pytest.raises(ConfigUnavailable):
        await client.get("tok")


async def test_a_304_refreshes_the_bound() -> None:
    clock, identity = _Clock(), _Identity()
    client = _client(identity, clock, max_stale_s=900)
    await client.get("tok")
    clock.now = 500
    await client.get("tok")  # 304: identity confirmed the answer at t=500
    assert identity.seen[1]["if-none-match"] == '"r1"'
    identity.mode = "down"
    clock.now = 1399
    await client.get("tok")  # 899 s after the 304
    clock.now = 1401
    with pytest.raises(ConfigUnavailable):
        await client.get("tok")


async def test_a_fresh_client_whose_first_call_fails_has_nothing_to_use() -> None:
    for mode in ("down", "timeout", 500, 503):
        identity = _Identity()
        identity.mode = mode
        client = _client(identity, _Clock())
        with pytest.raises(ConfigUnavailable):
            await client.get("tok")


async def test_a_smaller_bound_from_the_settings_applies() -> None:
    clock, identity = _Clock(), _Identity()
    client = _client(identity, clock, max_stale_s=60)
    await client.get("tok")
    identity.mode = "down"
    clock.now = 59
    await client.get("tok")
    clock.now = 61
    with pytest.raises(ConfigUnavailable):
        await client.get("tok")


async def test_a_bound_above_the_ceiling_is_the_ceiling() -> None:
    clock, identity = _Clock(), _Identity()
    client = _client(identity, clock, max_stale_s=10_000)
    await client.get("tok")
    identity.mode = "down"
    clock.now = 901
    with pytest.raises(ConfigUnavailable):
        await client.get("tok")


@pytest.mark.parametrize("status", [401, 403, 409, 404, 400, 429])
async def test_a_refusal_is_never_served_from_the_cache(status: int) -> None:
    clock, identity = _Clock(), _Identity()
    client = _client(identity, clock)
    await client.get("tok")
    identity.mode = status
    clock.now = 10
    with pytest.raises(ConfigRefused):
        await client.get("tok")


async def test_a_refusal_drops_the_held_answer_so_a_later_outage_cannot_bring_it_back() -> None:
    clock, identity = _Clock(), _Identity()
    client = _client(identity, clock)
    await client.get("tok")
    identity.mode = 403
    with pytest.raises(ConfigRefused):
        await client.get("tok")
    identity.mode = "down"
    clock.now = 20
    with pytest.raises(ConfigUnavailable):
        await client.get("tok")


async def test_a_304_without_a_held_answer_is_refused() -> None:
    http = httpx.AsyncClient(transport=httpx.MockTransport(lambda r: httpx.Response(304)))
    client = MailConfigClient("http://identity.test", http)
    with pytest.raises(ConfigRefused):
        await client.get("tok")


async def test_an_unusable_body_is_refused_and_drops_the_held_answer() -> None:
    clock, identity = _Clock(), _Identity()
    client = _client(identity, clock)
    good = await client.get("tok")
    identity.body, identity.etag = b'{"revision": "x"}', '"r2"'
    with pytest.raises(ConfigRefused):
        await client.get("tok")
    # A later outage cannot bring the dropped answer back.
    identity.mode = 500
    clock.now = 10
    with pytest.raises(ConfigUnavailable) as caught:
        await client.get("tok")
    assert not isinstance(caught.value, ConfigRefused)
    identity.mode = "ok"
    identity.body, identity.etag = b'{"revision": 1, "provider": null}', '"r1"'
    assert await client.get("tok") == good


async def test_force_sends_no_if_none_match_and_the_answer_carries_its_etag() -> None:
    clock, identity = _Clock(), _Identity()
    client = _client(identity, clock)
    first = await client.fetch("tok")
    second = await client.fetch("tok", force=True)
    assert "if-none-match" not in identity.seen[1]
    assert (first.etag, second.etag) == ('"r1"', '"r1"')
    identity.etag = '"r2"'
    third = await client.fetch("tok")  # conditional on "r1": a new setup comes back whole
    assert third.etag == '"r2"'


async def test_an_answer_without_an_etag_is_cached_but_never_asked_for_conditionally() -> None:
    clock = _Clock()
    seen: list[str | None] = []
    state = {"up": True}

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request.headers.get("if-none-match"))
        if not state["up"]:
            raise httpx.ConnectError("down", request=request)
        return httpx.Response(200, json=GOOD)

    client = _client(handler, clock)
    first = await client.fetch("tok")
    assert first.etag is None
    state["up"] = False
    assert await client.fetch("tok") == first
    assert seen == [None, None]


async def test_the_bearer_is_the_callers_own() -> None:
    identity = _Identity()
    await _client(identity, _Clock()).get("caller-token")
    assert identity.seen[0]["authorization"] == "Bearer caller-token"


async def test_overlapping_fetches_never_replace_a_newer_answer_with_an_older_one() -> None:
    # The first request is slow and answers revision 1; the second answers revision 2. Run one at
    # a time, the second starts only after the first finished, so revision 2 is what stays cached.
    clock = _Clock()
    release = asyncio.Event()
    calls: list[int] = []

    async def identity(request: httpx.Request) -> httpx.Response:
        calls.append(len(calls) + 1)
        if len(calls) == 1:
            await release.wait()
            return httpx.Response(
                200, content=b'{"revision": 1, "provider": null}', headers={"ETag": '"r1"'}
            )
        return httpx.Response(
            200, content=b'{"revision": 2, "provider": null}', headers={"ETag": '"r2"'}
        )

    http = httpx.AsyncClient(transport=httpx.MockTransport(identity))
    client = MailConfigClient("http://identity.test", http, clock=clock)
    first = asyncio.create_task(client.get("tok"))
    second = asyncio.create_task(client.get("tok"))
    await asyncio.sleep(0.05)
    assert calls == [1]  # the second fetch waits for the first
    release.set()
    assert (await first).revision == 1
    assert (await second).revision == 2

    async def down(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("down", request=request)

    client._http = httpx.AsyncClient(transport=httpx.MockTransport(down))
    clock.now = 10
    assert (await client.get("tok")).revision == 2
