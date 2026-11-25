from __future__ import annotations

from pathlib import Path

import pytest

from proxy_pool.parser import (
    discover_pagination_urls,
    parse_proxy_page,
)

FIXTURES = Path(__file__).parent / "fixtures"


def fixture(name: str) -> str:
    return (FIXTURES / name).read_text(encoding="utf-8")


def test_parses_table_fields_and_deduplicates() -> None:
    candidates = parse_proxy_page(
        fixture("normal_page.html"), "https://www.zdaye.com/free/"
    )

    assert len(candidates) == 2
    https_proxy = next(item for item in candidates if item.protocol == "https")
    assert (https_proxy.host, https_proxy.port) == ("1.2.3.4", 8080)
    assert https_proxy.location == "上海"
    assert https_proxy.carrier == "电信"
    assert https_proxy.anonymity == "高匿"
    assert https_proxy.source_latency_ms == 320

    http_proxy = next(item for item in candidates if item.protocol == "http")
    assert http_proxy.source_latency_ms == 1200


def test_splits_http_and_https_but_ignores_unsupported_socks() -> None:
    candidates = parse_proxy_page(
        fixture("mixed_protocols.html"), "https://www.zdaye.com/free/"
    )

    assert {(candidate.host, candidate.protocol) for candidate in candidates} == {
        ("10.20.30.40", "http"),
        ("10.20.30.40", "https"),
    }


def test_parses_data_attributes() -> None:
    candidates = parse_proxy_page(
        fixture("attribute_page.html"), "https://www.zdaye.com/free/"
    )

    assert len(candidates) == 1
    assert candidates[0].host == "5.6.7.8"
    assert candidates[0].port == 3128
    assert candidates[0].protocol == "http"


def test_empty_page_returns_no_candidates() -> None:
    assert (
        parse_proxy_page(fixture("empty_page.html"), "https://www.zdaye.com/free/")
        == []
    )


def test_waf_page_is_rejected() -> None:
    with pytest.raises(ValueError, match="WAF"):
        parse_proxy_page(fixture("waf_page.html"), "https://www.zdaye.com/free/")


def test_pagination_only_keeps_same_site_free_section() -> None:
    urls = discover_pagination_urls(
        fixture("normal_page.html"), "https://www.zdaye.com/free/"
    )

    assert urls == ["https://www.zdaye.com/free/?page=2"]
