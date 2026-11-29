"""The Graph token provider: client credentials, caching, single flight and closed failures."""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator
from urllib.parse import parse_qs

import httpx
import pytest
import respx
import structlog
from dc_mail.graph import GraphTokenProvider, graph_scope
from dc_mail.settings import MailSettings
from dc_mail.transport import DeliveryFailed

pytestmark = pytest.mark.unit

TENANT = "11111111-1111-4111-8111-111111111111"
CLIENT = "22222222-2222-4222-8222-222222222222"
SECRET = "client-secret-canary-7f3a"  # noqa: S105 - a test value
TOKEN_URL = f"https://login.microsoftonline.com/{TENANT}/oauth2/v2.0/token"


class _Clock:
    def __init__(self) -> None:
        self.now = 1000.0

    def __call__(self) -> float:
        return self.now


@pytest.fixture
async def http() -> AsyncIterator[httpx.AsyncClient]:
    async with httpx.AsyncClient() as client:
        yield client


def _ok(access: str = "tok-1", expires_in: int = 3600) -> httpx.Response:
    return httpx.Response(200, json={"access_token": access, "expires_in": expires_in})


async def test_one_client_credentials_post_with_the_graph_scope(http: httpx.AsyncClient) -> None:
    with respx.mock(assert_all_called=True) as router:
        route = router.post(TOKEN_URL).mock(return_value=_ok())
        token = await GraphTokenProvider(MailSettings(), http).token(TENANT, CLIENT, SECRET)
    assert token == "tok-1"
    form = parse_qs(route.calls.last.request.content.decode())
    assert form == {
        "grant_type": ["client_credentials"],
        "client_id": [CLIENT],
        "client_secret": [SECRET],
        "scope": ["https://graph.microsoft.com/.default"],
    }


async def test_a_national_cloud_base_url_asks_for_that_clouds_scope(
    http: httpx.AsyncClient,
) -> None:
    """The scope follows DC_MAIL_GRAPH_BASE_URL, so the token is issued for the Graph mail uses."""
    token_url = f"https://login.microsoftonline.us/{TENANT}/oauth2/v2.0/token"
    settings = MailSettings(
        mail_graph_base_url="https://graph.microsoft.us/v1.0",
        mail_graph_token_url_template=(
            "https://login.microsoftonline.us/{tenant_id}/oauth2/v2.0/token"
        ),
    )
    with respx.mock(assert_all_called=True) as router:
        route = router.post(token_url).mock(return_value=_ok())
        await GraphTokenProvider(settings, http).token(TENANT, CLIENT, SECRET)
    form = parse_qs(route.calls.last.request.content.decode())
    assert form["scope"] == ["https://graph.microsoft.us/.default"]


@pytest.mark.parametrize(
    ("base_url", "scope"),
    [
        ("https://graph.microsoft.com/v1.0", "https://graph.microsoft.com/.default"),
        (
            "https://microsoftgraph.chinacloudapi.cn/v1.0",
            "https://microsoftgraph.chinacloudapi.cn/.default",
        ),
        ("https://dod-graph.microsoft.us/v1.0/", "https://dod-graph.microsoft.us/.default"),
        ("http://fake-graph:8080/v1.0", "http://fake-graph:8080/.default"),
    ],
)
def test_the_scope_is_the_origin_of_the_graph_base_url(base_url: str, scope: str) -> None:
    assert graph_scope(base_url) == scope


async def test_the_token_is_reused_until_five_minutes_before_it_expires(
    http: httpx.AsyncClient,
) -> None:
    clock = _Clock()
    provider = GraphTokenProvider(MailSettings(), http, clock=clock)
    with respx.mock() as router:
        route = router.post(TOKEN_URL).mock(side_effect=[_ok("tok-1"), _ok("tok-2")])
        assert await provider.token(TENANT, CLIENT, SECRET) == "tok-1"
        clock.now += 3600 - 301
        assert await provider.token(TENANT, CLIENT, SECRET) == "tok-1"
        assert route.call_count == 1
        clock.now += 2
        assert await provider.token(TENANT, CLIENT, SECRET) == "tok-2"
        assert route.call_count == 2


async def test_a_changed_secret_or_client_never_reuses_a_token(http: httpx.AsyncClient) -> None:
    provider = GraphTokenProvider(MailSettings(), http)
    with respx.mock() as router:
        route = router.post(TOKEN_URL).mock(side_effect=[_ok("a"), _ok("b"), _ok("c")])
        assert await provider.token(TENANT, CLIENT, SECRET) == "a"
        assert await provider.token(TENANT, CLIENT, SECRET + "x") == "b"
        assert await provider.token(TENANT, CLIENT + "x", SECRET) == "c"
        assert route.call_count == 3


async def test_ten_concurrent_first_sends_make_one_token_call(http: httpx.AsyncClient) -> None:
    provider = GraphTokenProvider(MailSettings(), http)
    gate = asyncio.Event()

    async def slow(request: httpx.Request) -> httpx.Response:
        await gate.wait()
        return _ok()

    with respx.mock() as router:
        route = router.post(TOKEN_URL).mock(side_effect=slow)
        tasks = [asyncio.create_task(provider.token(TENANT, CLIENT, SECRET)) for _ in range(10)]
        await asyncio.sleep(0)
        await asyncio.sleep(0)
        gate.set()
        results = await asyncio.gather(*tasks)
    assert results == ["tok-1"] * 10
    assert route.call_count == 1


async def test_force_fetches_a_new_token_and_concurrent_forces_share_one(
    http: httpx.AsyncClient,
) -> None:
    provider = GraphTokenProvider(MailSettings(), http)
    with respx.mock() as router:
        answers = iter([_ok("old"), _ok("new"), _ok("newer")])

        async def slow(request: httpx.Request) -> httpx.Response:
            await asyncio.sleep(0)  # a real call yields; the mock must too
            return next(answers)

        route = router.post(TOKEN_URL).mock(side_effect=slow)
        assert await provider.token(TENANT, CLIENT, SECRET) == "old"
        forced = await asyncio.gather(
            *(provider.token(TENANT, CLIENT, SECRET, force=True) for _ in range(5))
        )
        assert forced == ["new"] * 5
        assert route.call_count == 2
        assert await provider.token(TENANT, CLIENT, SECRET, force=True) == "newer"


async def test_the_template_tenant_is_quoted_not_formatted(http: httpx.AsyncClient) -> None:
    provider = GraphTokenProvider(MailSettings(), http)
    with respx.mock() as router:
        route = router.post(url__regex=r"https://login\.microsoftonline\.com/.*").mock(
            return_value=_ok()
        )
        await provider.token("a/b?c", CLIENT, SECRET)
    assert route.calls.last.request.url.raw_path == b"/a%2Fb%3Fc/oauth2/v2.0/token"


@pytest.mark.parametrize(
    ("response", "code"),
    [
        (
            httpx.Response(
                400, json={"error": "invalid_client", "error_description": "AADSTS7000215"}
            ),
            "graph-token-refused",
        ),
        (httpx.Response(401, text="AADSTS7000215: Invalid client secret"), "graph-token-refused"),
        (httpx.Response(429), "graph-throttled"),
        (httpx.Response(500, text="AADSTS50000"), "graph-unreachable"),
        (httpx.Response(503), "graph-unreachable"),
        (httpx.ConnectError("refused AADSTS"), "graph-unreachable"),
        (httpx.ReadTimeout("slow"), "graph-unreachable"),
        (httpx.Response(200, text="not json"), "graph-error"),
        (httpx.Response(200, json={"expires_in": 3600}), "graph-error"),
        (httpx.Response(200, json={"access_token": "", "expires_in": 3600}), "graph-error"),
        (httpx.Response(200, json=[1]), "graph-error"),
    ],
    ids=lambda v: (
        v if isinstance(v, str) else type(v).__name__ + str(getattr(v, "status_code", ""))
    ),
)
async def test_a_token_failure_is_one_closed_code_and_leaks_nothing(
    http: httpx.AsyncClient, response: httpx.Response | Exception, code: str
) -> None:
    provider = GraphTokenProvider(MailSettings(), http)
    with respx.mock() as router, structlog.testing.capture_logs() as logs:
        router.post(TOKEN_URL).mock(
            side_effect=response if isinstance(response, Exception) else None,
            return_value=None if isinstance(response, Exception) else response,
        )
        with pytest.raises(DeliveryFailed) as caught:
            await provider.token(TENANT, CLIENT, SECRET)
    assert caught.value.code == code
    shown = repr(caught.value) + str(caught.value) + repr(logs)
    assert SECRET not in shown
    assert "AADSTS" not in shown
    assert logs
    assert all(entry.get("outcome") == code for entry in logs)


async def test_a_failed_fetch_is_not_cached(http: httpx.AsyncClient) -> None:
    provider = GraphTokenProvider(MailSettings(), http)
    with respx.mock() as router:
        router.post(TOKEN_URL).mock(side_effect=[httpx.Response(500), _ok("tok-2")])
        with pytest.raises(DeliveryFailed):
            await provider.token(TENANT, CLIENT, SECRET)
        assert await provider.token(TENANT, CLIENT, SECRET) == "tok-2"


async def test_the_cache_stays_bounded(http: httpx.AsyncClient) -> None:
    provider = GraphTokenProvider(MailSettings(), http)
    with respx.mock() as router:
        router.post(TOKEN_URL).mock(return_value=_ok())
        for i in range(40):
            await provider.token(TENANT, CLIENT, f"secret-{i}")
    assert len(provider._cache) <= 16


async def test_an_expiry_inside_the_margin_is_not_cached(http: httpx.AsyncClient) -> None:
    provider = GraphTokenProvider(MailSettings(), http)
    with respx.mock() as router:
        route = router.post(TOKEN_URL).mock(return_value=_ok(expires_in=60))
        await provider.token(TENANT, CLIENT, SECRET)
        await provider.token(TENANT, CLIENT, SECRET)
    assert route.call_count == 2
