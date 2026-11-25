from __future__ import annotations

import asyncio
import logging
import time
from dataclasses import dataclass
from typing import Self

import httpx

from .config import Settings
from .models import ProxyCandidate
from .parser import (
    discover_pagination_urls,
    is_waf_page,
    parse_proxy_page,
)

logger = logging.getLogger(__name__)


class SourceError(RuntimeError):
    pass


class SourceBlockedError(SourceError):
    pass


@dataclass(frozen=True, slots=True)
class SourceFetchResult:
    candidates: list[ProxyCandidate]
    pages_fetched: int
    page_urls: list[str]


class ZdayeSource:
    def __init__(
        self,
        settings: Settings,
        *,
        client: httpx.AsyncClient | None = None,
    ) -> None:
        self.settings = settings
        self._client = client
        self._owns_client = client is None
        self._last_request_at: float | None = None

    async def __aenter__(self) -> Self:
        if self._client is None:
            self._client = httpx.AsyncClient(
                follow_redirects=True,
                timeout=self.settings.source_timeout_seconds,
                headers={
                    "User-Agent": (
                        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
                        "AppleWebKit/537.36 (KHTML, like Gecko) "
                        "Chrome/131.0.0.0 Safari/537.36"
                    ),
                    "Accept": (
                        "text/html,application/xhtml+xml,application/xml;q=0.9,"
                        "image/avif,image/webp,*/*;q=0.8"
                    ),
                    "Accept-Language": "zh-CN,zh;q=0.9,en;q=0.8",
                    "Cache-Control": "no-cache",
                },
            )
        return self

    async def __aexit__(self, *args: object) -> None:
        if self._owns_client and self._client is not None:
            await self._client.aclose()
            self._client = None

    async def close(self) -> None:
        await self.__aexit__()

    async def _pace(self) -> None:
        if self._last_request_at is None:
            return
        elapsed = time.monotonic() - self._last_request_at
        remaining = self.settings.source_request_interval_seconds - elapsed
        if remaining > 0:
            await asyncio.sleep(remaining)

    async def _get_page(self, url: str) -> str:
        if self._client is None:
            await self.__aenter__()
        assert self._client is not None

        last_error: Exception | None = None
        for attempt in range(1, self.settings.source_retries + 1):
            await self._pace()
            try:
                response = await self._client.get(url)
                self._last_request_at = time.monotonic()
                if response.status_code in {405} or is_waf_page(response.text):
                    raise SourceBlockedError(
                        f"source WAF blocked the request (HTTP {response.status_code})"
                    )
                if response.status_code == 429:
                    raise SourceError("source rate-limited the request (HTTP 429)")
                if response.status_code >= 500:
                    raise SourceError(f"source returned HTTP {response.status_code}")
                if response.status_code >= 400:
                    raise SourceError(f"source returned HTTP {response.status_code}")
                return response.text
            except SourceBlockedError:
                raise
            except (httpx.HTTPError, SourceError) as exc:
                last_error = exc
                if attempt >= self.settings.source_retries:
                    break
                backoff = min(2**attempt, 30)
                logger.warning(
                    "Source request failed (attempt %s/%s): %s; retrying in %ss",
                    attempt,
                    self.settings.source_retries,
                    exc,
                    backoff,
                )
                await asyncio.sleep(backoff)
        raise SourceError(f"unable to fetch source after retries: {last_error}")

    async def fetch(self) -> SourceFetchResult:
        if self._client is None:
            await self.__aenter__()

        queue = [self.settings.source_url]
        visited: set[str] = set()
        page_urls: list[str] = []
        candidates: dict[tuple[str, int, str], ProxyCandidate] = {}

        while queue and len(page_urls) < self.settings.source_max_pages:
            url = queue.pop(0)
            if url in visited:
                continue
            visited.add(url)
            html = await self._get_page(url)
            page_urls.append(url)
            try:
                page_candidates = parse_proxy_page(html, url)
            except ValueError as exc:
                raise SourceBlockedError(str(exc)) from exc
            for candidate in page_candidates:
                candidates.setdefault(candidate.key, candidate)
            for next_url in discover_pagination_urls(html, url):
                if next_url not in visited and next_url not in queue:
                    queue.append(next_url)

        if not page_urls:
            raise SourceError("source returned no pages")
        return SourceFetchResult(
            candidates=list(candidates.values()),
            pages_fetched=len(page_urls),
            page_urls=page_urls,
        )
