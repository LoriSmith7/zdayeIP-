from __future__ import annotations

from proxy_pool.config import Settings
from proxy_pool.models import ProxyCandidate, ValidationResult
from proxy_pool.service import ProxyPoolService
from proxy_pool.source import SourceBlockedError, SourceFetchResult
from proxy_pool.storage import ProxyRepository
from proxy_pool.validator import ValidationOutcome


class FakeSource:
    def __init__(self, result: SourceFetchResult | Exception) -> None:
        self.result = result
        self.close_called = False

    async def fetch(self) -> SourceFetchResult:
        if isinstance(self.result, Exception):
            raise self.result
        return self.result

    async def close(self) -> None:
        self.close_called = True


class FakeValidator:
    def __init__(self, success: bool = True) -> None:
        self.success = success

    async def validate_many(self, proxies):
        return [
            ValidationOutcome(
                proxy.host,
                proxy.port,
                "https" if proxy.protocol == "https" else "http",
                ValidationResult(
                    self.success,
                    42 if self.success else None,
                    None if self.success else "timeout",
                ),
            )
            for proxy in proxies
        ]

    def configuration_warnings(self) -> list[str]:
        return []


def make_service(
    tmp_path,
    source_result: SourceFetchResult | Exception,
    *,
    success: bool = True,
) -> tuple[ProxyPoolService, ProxyRepository]:
    settings = Settings(
        database_path=tmp_path / "pool.sqlite3",
        background_enabled=False,
        max_validation_targets=100,
        failure_threshold=3,
    )
    repository = ProxyRepository(settings.database_path)
    service = ProxyPoolService(
        settings,
        repository,
        FakeSource(source_result),
        FakeValidator(success),
    )
    return service, repository


def source_result() -> SourceFetchResult:
    return SourceFetchResult(
        candidates=[
            ProxyCandidate(
                host="1.2.3.4",
                port=8080,
                protocol="https",
                source_url="https://www.zdaye.com/free/",
            )
        ],
        pages_fetched=1,
        page_urls=["https://www.zdaye.com/free/"],
    )


async def test_refresh_populates_pool(tmp_path) -> None:
    service, repository = make_service(tmp_path, source_result())

    outcome = await service.refresh_and_validate("manual")

    assert outcome.status == "success"
    assert outcome.healthy == 1
    assert repository.count_healthy(protocol="https", ttl_seconds=600) == 1
    latest = repository.latest_refresh()
    assert latest is not None
    assert latest["candidates_seen"] == 1


async def test_source_block_keeps_existing_healthy_proxy(tmp_path) -> None:
    service, repository = make_service(tmp_path, SourceBlockedError("WAF blocked"))
    repository.upsert_candidates(source_result().candidates)
    repository.apply_validations(
        [
            (
                "1.2.3.4",
                8080,
                "https",
                ValidationResult(True, 10),
            )
        ],
        failure_threshold=3,
    )

    outcome = await service.refresh_and_validate("sync")

    assert outcome.status == "source_blocked"
    assert repository.count_healthy(protocol="https", ttl_seconds=600) == 1
    latest = repository.latest_refresh()
    assert latest is not None
    assert latest["source_blocked"] is True


async def test_health_snapshot_reports_degraded_source(tmp_path) -> None:
    service, _ = make_service(tmp_path, SourceBlockedError("WAF blocked"))
    await service.refresh_and_validate("startup")

    health = await service.health_snapshot()

    assert health["status"] == "degraded"
    assert health["source_blocked"] is True


async def test_stop_closes_source_when_background_is_disabled(tmp_path) -> None:
    service, _ = make_service(tmp_path, source_result())

    await service.stop()

    assert service.source.close_called is True
