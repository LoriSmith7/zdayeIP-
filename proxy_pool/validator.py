from __future__ import annotations

import asyncio
import logging
import time
from dataclasses import dataclass
from urllib.parse import urlparse

import httpx

from .config import Settings
from .models import Protocol, ProxyRecord, ValidationResult
from .parser import is_waf_page

logger = logging.getLogger(__name__)


@dataclass(frozen=True, slots=True)
class ValidationOutcome:
    host: str
    port: int
    protocol: Protocol
    result: ValidationResult


@dataclass(frozen=True, slots=True)
class EndpointValidationOutcome:
    host: str
    port: int
    result: ValidationResult


class ProxyValidator:
    def __init__(
        self,
        settings: Settings,
        *,
        transport: httpx.AsyncBaseTransport | None = None,
    ) -> None:
        self.settings = settings
        self.transport = transport

    def target_for(self, protocol: Protocol) -> str:
        if protocol == "http":
            return self.settings.validation_http_url
        return self.settings.validation_target_url

    async def _validate_via_proxy(
        self, host: str, port: int, target: str
    ) -> ValidationResult:
        last_error = "validation failed"
        for attempt in range(1, self.settings.validation_attempts + 1):
            started = time.monotonic()
            try:
                client_options: dict[str, object] = {
                    "trust_env": False,
                    "follow_redirects": False,
                    "timeout": self.settings.validation_timeout_seconds,
                }
                # An injected transport is used by tests to exercise response
                # semantics without opening a real CONNECT tunnel.
                if self.transport is None:
                    client_options["proxy"] = f"http://{host}:{port}"
                else:
                    client_options["transport"] = self.transport
                async with (
                    httpx.AsyncClient(**client_options) as client,
                    client.stream("GET", target) as response,
                ):
                    body = bytearray()
                    async for chunk in response.aiter_bytes():
                        remaining = 65536 - len(body)
                        if remaining <= 0:
                            break
                        body.extend(chunk[:remaining])
                    status = response.status_code
                    encoding = response.encoding or "utf-8"
                text = body.decode(encoding, errors="replace")
                if status < 200 or status >= 300:
                    last_error = f"target returned HTTP {status}"
                elif is_waf_page(text):
                    last_error = "target returned a WAF page"
                elif not body:
                    last_error = "target returned an empty response"
                else:
                    latency = (time.monotonic() - started) * 1000
                    return ValidationResult(True, latency)
            except httpx.TimeoutException:
                last_error = "validation timed out"
            except httpx.ConnectError:
                last_error = "proxy connection failed"
            except httpx.HTTPError as exc:
                last_error = f"proxy HTTP error: {type(exc).__name__}"
            except (UnicodeError, ValueError) as exc:
                last_error = f"invalid target response: {type(exc).__name__}"

            if attempt < self.settings.validation_attempts:
                await asyncio.sleep(0.1 * attempt)

        return ValidationResult(False, None, last_error)

    async def validate(self, proxy: ProxyRecord) -> ValidationOutcome:
        protocol: Protocol = "https" if proxy.protocol == "https" else "http"
        target = self.target_for(protocol)
        result = await self._validate_via_proxy(proxy.host, proxy.port, target)
        return ValidationOutcome(proxy.host, proxy.port, protocol, result)

    async def validate_endpoint(
        self,
        host: str,
        port: int,
        *,
        target_url: str | None = None,
    ) -> EndpointValidationOutcome:
        target = target_url or self.settings.validation_target_url
        result = await self._validate_via_proxy(host, port, target)
        return EndpointValidationOutcome(host, port, result)

    async def validate_endpoints(
        self,
        endpoints: list[tuple[str, int]],
        *,
        target_url: str | None = None,
    ) -> list[EndpointValidationOutcome]:
        semaphore = asyncio.Semaphore(self.settings.validation_concurrency)

        async def run(host: str, port: int) -> EndpointValidationOutcome:
            async with semaphore:
                try:
                    return await self.validate_endpoint(
                        host, port, target_url=target_url
                    )
                except Exception as exc:
                    logger.exception(
                        "Unexpected endpoint validation failure for %s:%s",
                        host,
                        port,
                    )
                    return EndpointValidationOutcome(
                        host,
                        port,
                        ValidationResult(
                            False,
                            None,
                            f"unexpected validator error: {type(exc).__name__}",
                        ),
                    )

        return await asyncio.gather(*(run(host, port) for host, port in endpoints))

    async def target_reachable(self, target_url: str | None = None) -> bool:
        target = target_url or self.settings.validation_target_url
        client_options: dict[str, object] = {
            "trust_env": False,
            "follow_redirects": True,
            "timeout": self.settings.validation_timeout_seconds,
        }
        if self.transport is not None:
            client_options["transport"] = self.transport
        try:
            async with httpx.AsyncClient(**client_options) as client:
                response = await client.get(target)
            return (
                200 <= response.status_code < 300
                and bool(response.content)
                and not is_waf_page(response.text)
            )
        except httpx.HTTPError:
            return False

    async def validate_many(
        self, proxies: list[ProxyRecord]
    ) -> list[ValidationOutcome]:
        semaphore = asyncio.Semaphore(self.settings.validation_concurrency)

        async def run(proxy: ProxyRecord) -> ValidationOutcome:
            async with semaphore:
                try:
                    return await self.validate(proxy)
                except Exception as exc:
                    logger.exception(
                        "Unexpected validation failure for %s:%s",
                        proxy.host,
                        proxy.port,
                    )
                    protocol: Protocol = (
                        "https" if proxy.protocol == "https" else "http"
                    )
                    return ValidationOutcome(
                        proxy.host,
                        proxy.port,
                        protocol,
                        ValidationResult(
                            False,
                            None,
                            f"unexpected validator error: {type(exc).__name__}",
                        ),
                    )

        return await asyncio.gather(*(run(proxy) for proxy in proxies))

    def configuration_warnings(self) -> list[str]:
        warnings: list[str] = []
        if urlparse(self.settings.validation_target_url).scheme != "https":
            warnings.append(
                "VALIDATION_TARGET_URL is not HTTPS; HTTPS proxy validation "
                "will not prove CONNECT support."
            )
        return warnings
