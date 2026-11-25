from __future__ import annotations

import ipaddress
from dataclasses import dataclass
from typing import Literal

Protocol = Literal["http", "https"]


@dataclass(frozen=True, slots=True)
class ProxyCandidate:
    host: str
    port: int
    protocol: Protocol
    source_url: str
    location: str | None = None
    carrier: str | None = None
    anonymity: str | None = None
    source_latency_ms: float | None = None

    def __post_init__(self) -> None:
        try:
            ipaddress.IPv4Address(self.host)
        except ipaddress.AddressValueError as exc:
            raise ValueError(f"invalid IPv4 address: {self.host}") from exc
        if not 1 <= self.port <= 65535:
            raise ValueError(f"invalid proxy port: {self.port}")
        if self.protocol not in {"http", "https"}:
            raise ValueError(f"unsupported proxy protocol: {self.protocol}")

    @property
    def key(self) -> tuple[str, int, Protocol]:
        return self.host, self.port, self.protocol


@dataclass(frozen=True, slots=True)
class ProxyRecord:
    host: str
    port: int
    protocol: Protocol
    location: str | None
    carrier: str | None
    anonymity: str | None
    latency_ms: float | None
    first_seen_at: str
    last_seen_at: str
    last_checked_at: str | None
    last_success_at: str | None
    consecutive_failures: int
    status: str

    @property
    def proxy_url(self) -> str:
        # HTTP CONNECT proxies use a plain HTTP transport even when they
        # support HTTPS destination URLs.
        return f"http://{self.host}:{self.port}"

    def as_public_dict(self) -> dict[str, object]:
        return {
            "host": self.host,
            "port": self.port,
            "protocol": self.protocol,
            "proxy_url": self.proxy_url,
            "latency_ms": (
                round(self.latency_ms, 2) if self.latency_ms is not None else None
            ),
            "location": self.location,
            "last_checked_at": self.last_checked_at,
        }


@dataclass(frozen=True, slots=True)
class ValidationResult:
    success: bool
    latency_ms: float | None
    error: str | None = None
