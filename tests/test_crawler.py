from __future__ import annotations

import pytest

from proxy_pool.config import Settings
from proxy_pool.crawler import ProxyFileCrawler
from proxy_pool.models import ProxyCandidate, ValidationResult
from proxy_pool.source import SourceBlockedError, SourceFetchResult
from proxy_pool.validator import EndpointValidationOutcome


class FakeSource:
    def __init__(self, result: SourceFetchResult | Exception) -> None:
        self.result = result
        self.closed = False

    async def fetch(self) -> SourceFetchResult:
        if isinstance(self.result, Exception):
            raise self.result
        return self.result

    async def close(self) -> None:
        self.closed = True


class FakeValidator:
    def __init__(
        self,
        *,
        valid_endpoints: set[tuple[str, int]],
        target_reachable: bool = True,
    ) -> None:
        self.valid_endpoints = valid_endpoints
        self.is_target_reachable = target_reachable

    async def validate_endpoints(
        self,
        endpoints: list[tuple[str, int]],
        *,
        target_url: str | None = None,
    ) -> list[EndpointValidationOutcome]:
        return [
            EndpointValidationOutcome(
                host,
                port,
                ValidationResult(
                    (host, port) in self.valid_endpoints,
                    25 if (host, port) in self.valid_endpoints else None,
                    None if (host, port) in self.valid_endpoints else "unreachable",
                ),
            )
            for host, port in endpoints
        ]

    async def target_reachable(self, target_url: str | None = None) -> bool:
        return self.is_target_reachable


def source_result() -> SourceFetchResult:
    return SourceFetchResult(
        candidates=[
            ProxyCandidate(
                host="1.2.3.4",
                port=8080,
                protocol="http",
                source_url="https://www.zdaye.com/free/",
            ),
            ProxyCandidate(
                host="1.2.3.4",
                port=8080,
                protocol="https",
                source_url="https://www.zdaye.com/free/",
            ),
            ProxyCandidate(
                host="5.6.7.8",
                port=3128,
                protocol="http",
                source_url="https://www.zdaye.com/free/",
            ),
        ],
        pages_fetched=1,
        page_urls=["https://www.zdaye.com/free/"],
    )


@pytest.mark.asyncio
async def test_crawl_writes_only_usable_unique_endpoints_and_merges(
    tmp_path,
) -> None:
    path = tmp_path / "proxies.txt"
    path.write_text("9.9.9.9:9000\n", encoding="utf-8")
    crawler = ProxyFileCrawler(
        Settings(),
        source=FakeSource(source_result()),
        validator=FakeValidator(valid_endpoints={("1.2.3.4", 8080)}),
    )

    summary = await crawler.crawl(path, merge=True)

    assert summary.source_candidates == 3
    assert summary.unique_endpoints == 2
    assert summary.usable == 1
    assert summary.added == 1
    assert path.read_text(encoding="utf-8") == ("9.9.9.9:9000\n1.2.3.4:8080\n")


@pytest.mark.asyncio
async def test_clean_removes_invalid_lines_and_creates_backup(tmp_path) -> None:
    path = tmp_path / "proxies.txt"
    path.write_text(
        "1.2.3.4:8080\n5.6.7.8:3128\ninvalid\n",
        encoding="utf-8",
    )
    crawler = ProxyFileCrawler(
        Settings(),
        validator=FakeValidator(valid_endpoints={("1.2.3.4", 8080)}),
    )

    summary = await crawler.clean(path)

    assert summary.before == 2
    assert summary.after == 1
    assert summary.removed == 2
    assert summary.backup_path is not None
    assert summary.backup_path.exists()
    assert path.read_text(encoding="utf-8") == "1.2.3.4:8080\n"


@pytest.mark.asyncio
async def test_clean_does_not_modify_file_when_target_is_down(tmp_path) -> None:
    path = tmp_path / "proxies.txt"
    original = "1.2.3.4:8080\n5.6.7.8:3128\n"
    path.write_text(original, encoding="utf-8")
    crawler = ProxyFileCrawler(
        Settings(),
        validator=FakeValidator(valid_endpoints=set(), target_reachable=False),
    )

    with pytest.raises(RuntimeError, match="not modified"):
        await crawler.clean(path)

    assert path.read_text(encoding="utf-8") == original


@pytest.mark.asyncio
async def test_clean_keeps_file_if_target_fails_during_validation(tmp_path) -> None:
    class TargetGoesDownValidator(FakeValidator):
        def __init__(self) -> None:
            super().__init__(valid_endpoints=set(), target_reachable=True)
            self.calls = 0

        async def target_reachable(self, target_url: str | None = None) -> bool:
            self.calls += 1
            return self.calls == 1

    path = tmp_path / "proxies.txt"
    original = "1.2.3.4:8080\n5.6.7.8:3128\n"
    path.write_text(original, encoding="utf-8")
    crawler = ProxyFileCrawler(
        Settings(),
        validator=TargetGoesDownValidator(),
    )

    with pytest.raises(RuntimeError, match="not modified"):
        await crawler.clean(path)

    assert path.read_text(encoding="utf-8") == original


@pytest.mark.asyncio
async def test_crawl_source_error_does_not_modify_existing_file(tmp_path) -> None:
    path = tmp_path / "proxies.txt"
    path.write_text("1.2.3.4:8080\n", encoding="utf-8")
    crawler = ProxyFileCrawler(
        Settings(),
        source=FakeSource(SourceBlockedError("WAF blocked")),
        validator=FakeValidator(valid_endpoints=set()),
    )

    with pytest.raises(SourceBlockedError):
        await crawler.crawl(path)

    assert path.read_text(encoding="utf-8") == "1.2.3.4:8080\n"
