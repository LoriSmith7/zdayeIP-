from __future__ import annotations

import httpx
import pytest

from proxy_pool.config import Settings
from proxy_pool.models import ProxyRecord
from proxy_pool.validator import ProxyValidator


def record(protocol: str = "https") -> ProxyRecord:
    return ProxyRecord(
        host="1.2.3.4",
        port=8080,
        protocol=protocol,
        location=None,
        carrier=None,
        anonymity=None,
        latency_ms=None,
        first_seen_at="2026-01-01T00:00:00+00:00",
        last_seen_at="2026-01-01T00:00:00+00:00",
        last_checked_at=None,
        last_success_at=None,
        consecutive_failures=0,
        status="candidate",
    )


def settings(attempts: int = 1) -> Settings:
    return Settings(
        validation_attempts=attempts,
        validation_timeout_seconds=1,
        validation_concurrency=2,
    )


@pytest.mark.asyncio
async def test_validator_accepts_non_empty_2xx_response() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, text='{"ip":"8.8.8.8"}')

    validator = ProxyValidator(settings(), transport=httpx.MockTransport(handler))
    outcome = await validator.validate(record())

    assert outcome.result.success is True
    assert outcome.result.latency_ms is not None


@pytest.mark.asyncio
async def test_validator_rejects_http_error() -> None:
    validator = ProxyValidator(
        settings(),
        transport=httpx.MockTransport(
            lambda request: httpx.Response(403, text="blocked")
        ),
    )
    outcome = await validator.validate(record())

    assert outcome.result.success is False
    assert outcome.result.error == "target returned HTTP 403"


@pytest.mark.asyncio
async def test_validator_rejects_empty_response() -> None:
    validator = ProxyValidator(
        settings(),
        transport=httpx.MockTransport(lambda request: httpx.Response(200, content=b"")),
    )
    outcome = await validator.validate(record("http"))

    assert outcome.result.success is False
    assert outcome.result.error == "target returned an empty response"


@pytest.mark.asyncio
async def test_validator_retries_timeout() -> None:
    calls = 0

    def handler(request: httpx.Request) -> httpx.Response:
        nonlocal calls
        calls += 1
        if calls == 1:
            raise httpx.ConnectTimeout("timed out", request=request)
        return httpx.Response(200, text="ok")

    validator = ProxyValidator(
        settings(attempts=2), transport=httpx.MockTransport(handler)
    )
    outcome = await validator.validate(record())

    assert outcome.result.success is True
    assert calls == 2


@pytest.mark.asyncio
async def test_validator_checks_explicit_txt_endpoints() -> None:
    validator = ProxyValidator(
        settings(),
        transport=httpx.MockTransport(
            lambda request: httpx.Response(200, text="connected")
        ),
    )

    outcomes = await validator.validate_endpoints(
        [("1.2.3.4", 8080), ("5.6.7.8", 3128)]
    )

    assert [(item.host, item.result.success) for item in outcomes] == [
        ("1.2.3.4", True),
        ("5.6.7.8", True),
    ]


@pytest.mark.asyncio
async def test_target_reachability_check() -> None:
    healthy = ProxyValidator(
        settings(),
        transport=httpx.MockTransport(lambda request: httpx.Response(200, text="ok")),
    )
    broken = ProxyValidator(
        settings(),
        transport=httpx.MockTransport(lambda request: httpx.Response(503, text="down")),
    )

    assert await healthy.target_reachable() is True
    assert await broken.target_reachable() is False
