from __future__ import annotations

import httpx
import pytest

from proxy_pool.config import Settings
from proxy_pool.source import SourceBlockedError, ZdayeSource


def settings(max_pages: int = 2) -> Settings:
    return Settings(
        source_url="https://example.test/free/",
        source_max_pages=max_pages,
        source_request_interval_seconds=0,
        source_timeout_seconds=2,
        source_retries=1,
    )


def page(rows: str, pagination: str = "") -> str:
    return (
        "<html><body><table>"
        "<tr><th>IP</th><th>端口</th><th>协议</th></tr>"
        f"{rows}</table>{pagination}</body></html>"
    )


@pytest.mark.asyncio
async def test_source_fetches_discovered_pages_and_deduplicates() -> None:
    first = page(
        "<tr><td>1.2.3.4</td><td>80</td><td>HTTP</td></tr>",
        '<nav><a href="/free/?page=2">2</a></nav>',
    )
    second = page(
        "<tr><td>1.2.3.4</td><td>80</td><td>HTTP</td></tr>"
        "<tr><td>5.6.7.8</td><td>443</td><td>HTTPS</td></tr>"
    )

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.query == b"page=2":
            return httpx.Response(200, text=second)
        return httpx.Response(200, text=first)

    client = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    source = ZdayeSource(settings(), client=client)
    result = await source.fetch()
    await client.aclose()

    assert result.pages_fetched == 2
    assert len(result.candidates) == 2


@pytest.mark.asyncio
async def test_source_surfaces_waf_block() -> None:
    client = httpx.AsyncClient(
        transport=httpx.MockTransport(
            lambda request: httpx.Response(405, text="blocked")
        )
    )
    source = ZdayeSource(settings(), client=client)

    with pytest.raises(SourceBlockedError):
        await source.fetch()
    await client.aclose()
