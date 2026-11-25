from __future__ import annotations

import re
from collections.abc import Iterable
from urllib.parse import urljoin, urlparse

from bs4 import BeautifulSoup, Tag

from .models import Protocol, ProxyCandidate

IPV4_RE = re.compile(r"(?<![\d.])(?:\d{1,3}\.){3}\d{1,3}(?![\d.])")
ENDPOINT_RE = re.compile(
    r"(?<![\d.])(?P<ip>(?:\d{1,3}\.){3}\d{1,3})"
    r"(?:\s*[:：]\s*|\s+)(?P<port>\d{1,5})(?!\d)"
)
WAF_MARKERS = (
    "request_blocked",
    "waf_agent_protection_triggered",
    "web application firewall",
    "您的访问被阻断",
    "请求被阻断",
)

PROTOCOL_RE = re.compile(r"\b(HTTPS?|SOCKS[45]?)\b", re.IGNORECASE)
LATENCY_RE = re.compile(
    r"(?P<value>\d+(?:\.\d+)?)\s*(?P<unit>毫秒|ms|秒|s)\b", re.IGNORECASE
)

HEADER_ALIASES = {
    "ip": ("ip", "ip地址", "代理ip", "地址"),
    "port": ("port", "端口", "代理端口"),
    "protocol": ("protocol", "协议", "类型", "支持协议"),
    "location": ("location", "地区", "位置", "归属地", "省市", "所在地"),
    "carrier": ("carrier", "运营商", "isp", "网络"),
    "anonymity": ("anonymity", "匿名度", "匿名等级", "透明度"),
    "latency": ("latency", "延迟", "响应时间", "响应速度", "耗时"),
}


def is_waf_page(html: str) -> bool:
    lowered = html.lower()
    return any(marker in lowered for marker in WAF_MARKERS)


def _clean_text(value: str | None) -> str | None:
    if value is None:
        return None
    cleaned = re.sub(r"\s+", " ", value).strip()
    return cleaned or None


def _normalize_header(value: str) -> str:
    return re.sub(r"[\s_\-/]+", "", value).lower()


def _header_map(cells: Iterable[str]) -> dict[str, int]:
    result: dict[str, int] = {}
    for index, cell in enumerate(cells):
        normalized = _normalize_header(cell)
        for field, aliases in HEADER_ALIASES.items():
            if any(_normalize_header(alias) in normalized for alias in aliases):
                result.setdefault(field, index)
                break
    return result


def _cell(cells: list[str], mapping: dict[str, int], field: str) -> str | None:
    index = mapping.get(field)
    if index is None or index >= len(cells):
        return None
    return _clean_text(cells[index])


def _valid_ip_candidate(value: str) -> bool:
    return all(0 <= int(part) <= 255 for part in value.split("."))


def _parse_protocols(value: str | None) -> list[Protocol]:
    if not value:
        return ["http", "https"]
    labels = {match.group(1).upper() for match in PROTOCOL_RE.finditer(value)}
    if any(label.startswith("SOCKS") for label in labels):
        labels = {label for label in labels if label.startswith("HTTP")}
    protocols: list[Protocol] = []
    if "HTTP" in labels:
        protocols.append("http")
    if "HTTPS" in labels:
        protocols.append("https")
    return protocols


def _parse_latency(value: str | None) -> float | None:
    if not value:
        return None
    match = LATENCY_RE.search(value)
    if not match:
        return None
    number = float(match.group("value"))
    return number * 1000 if match.group("unit").lower() in {"秒", "s"} else number


def _extract_endpoint(
    cells: list[str], headers: dict[str, int]
) -> tuple[str, int] | None:
    ip_value = _cell(cells, headers, "ip")
    port_value = _cell(cells, headers, "port")

    if ip_value:
        endpoint_match = ENDPOINT_RE.search(ip_value)
        if endpoint_match:
            ip_value = endpoint_match.group("ip")
            port_value = port_value or endpoint_match.group("port")
        else:
            ip_match = IPV4_RE.search(ip_value)
            ip_value = ip_match.group(0) if ip_match else None

    if not ip_value:
        for text in cells:
            match = ENDPOINT_RE.search(text)
            if match:
                ip_value = match.group("ip")
                port_value = port_value or match.group("port")
                break

    if not ip_value or not port_value:
        return None
    port_match = re.search(r"\d{1,5}", port_value)
    if not port_match or not _valid_ip_candidate(ip_value):
        return None
    port = int(port_match.group(0))
    if not 1 <= port <= 65535:
        return None
    return ip_value, port


def _candidate_from_row(
    cells: list[str],
    headers: dict[str, int],
    page_url: str,
) -> list[ProxyCandidate]:
    endpoint = _extract_endpoint(cells, headers)
    if endpoint is None:
        return []
    host, port = endpoint
    protocol_value = _cell(cells, headers, "protocol")
    if protocol_value is None:
        protocol_value = next(
            (text for text in cells if PROTOCOL_RE.search(text)), None
        )
    protocols = _parse_protocols(protocol_value)
    return [
        ProxyCandidate(
            host=host,
            port=port,
            protocol=protocol,
            source_url=page_url,
            location=_cell(cells, headers, "location"),
            carrier=_cell(cells, headers, "carrier"),
            anonymity=_cell(cells, headers, "anonymity"),
            source_latency_ms=_parse_latency(_cell(cells, headers, "latency")),
        )
        for protocol in protocols
    ]


def _positive_int(value: str | None) -> int | None:
    if value is None or not value.isdigit():
        return None
    parsed = int(value)
    return parsed if 1 <= parsed <= 65535 else None


def _endpoint_from_attributes(tag: Tag) -> tuple[str, int] | None:
    for ip_attr in ("data-ip", "data-address", "ip"):
        if tag.has_attr(ip_attr):
            ip_match = IPV4_RE.search(str(tag[ip_attr]))
            if not ip_match:
                continue
            for port_attr in ("data-port", "port"):
                if tag.has_attr(port_attr):
                    port = _positive_int(str(tag[port_attr]).strip())
                    if port:
                        return ip_match.group(0), port
    return None


def parse_proxy_page(html: str, page_url: str) -> list[ProxyCandidate]:
    if is_waf_page(html):
        raise ValueError("source returned a WAF challenge page")

    soup = BeautifulSoup(html, "lxml")
    candidates: dict[tuple[str, int, Protocol], ProxyCandidate] = {}

    for table in soup.find_all("table"):
        rows = table.find_all("tr")
        headers: dict[str, int] = {}
        for row in rows:
            header_cells = row.find_all("th")
            if header_cells:
                headers = _header_map(
                    [
                        _clean_text(cell.get_text(" ", strip=True)) or ""
                        for cell in header_cells
                    ]
                )
                continue
            cell_texts = [
                _clean_text(cell.get_text(" ", strip=True)) or ""
                for cell in row.find_all(["td", "th"])
            ]
            if not cell_texts:
                continue
            for candidate in _candidate_from_row(cell_texts, headers, page_url):
                candidates.setdefault(candidate.key, candidate)

    for tag in soup.find_all(attrs={"data-ip": True}):
        endpoint = _endpoint_from_attributes(tag)
        if endpoint is None:
            continue
        row = tag.find_parent("tr") or tag
        row_text = _clean_text(row.get_text(" ", strip=True))
        for candidate in _candidate_from_row([row_text or ""], {}, page_url):
            candidates.setdefault(candidate.key, candidate)

    if not candidates:
        # Last-resort parsing handles list/card layouts that still expose
        # literal IP:port pairs in their visible text.
        visible_text = soup.get_text(" ", strip=True)
        for match in ENDPOINT_RE.finditer(visible_text):
            host = match.group("ip")
            port = int(match.group("port"))
            if not _valid_ip_candidate(host) or not 1 <= port <= 65535:
                continue
            context = visible_text[match.start() : match.start() + 80]
            for protocol in _parse_protocols(context):
                candidate = ProxyCandidate(
                    host=host,
                    port=port,
                    protocol=protocol,
                    source_url=page_url,
                )
                candidates.setdefault(candidate.key, candidate)

    return list(candidates.values())


def discover_pagination_urls(html: str, page_url: str) -> list[str]:
    soup = BeautifulSoup(html, "lxml")
    base_url = urlparse(page_url)
    base_path = base_url.path.rstrip("/") + "/"
    discovered: list[str] = []
    seen: set[str] = set()
    for anchor in soup.find_all("a", href=True):
        href = str(anchor["href"]).strip()
        absolute = urljoin(page_url, href)
        parsed = urlparse(absolute)
        if parsed.scheme not in {"http", "https"} or parsed.netloc != base_url.netloc:
            continue
        if not parsed.path.startswith(base_path):
            continue
        label = _clean_text(anchor.get_text(" ", strip=True)) or ""
        is_page_link = bool(
            re.fullmatch(r"\d+", label)
            or re.search(
                r"(?:[?&](?:page|p)=\d+|/page/\d+/?|/\d+\.html?$)",
                absolute,
                re.IGNORECASE,
            )
            or label in {"下一页", "下页", "末页", "Next", "next"}
        )
        if not is_page_link or absolute in seen:
            continue
        seen.add(absolute)
        discovered.append(absolute)
        if len(discovered) >= 20:
            break
    return discovered
