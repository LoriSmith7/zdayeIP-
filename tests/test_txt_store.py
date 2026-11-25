from __future__ import annotations

import pytest

from proxy_pool.txt_store import TxtProxyStore, parse_endpoint


def test_parse_endpoint_accepts_plain_and_scheme_forms() -> None:
    assert parse_endpoint("1.2.3.4:8080") == ("1.2.3.4", 8080)
    assert parse_endpoint("http://5.6.7.8:3128") == ("5.6.7.8", 3128)
    assert parse_endpoint("https://9.9.9.9:443/") == ("9.9.9.9", 443)


@pytest.mark.parametrize(
    "value",
    ["1.2.3.4", "999.1.1.1:80", "1.2.3.4:0", "1.2.3.4:70000"],
)
def test_parse_endpoint_rejects_invalid_values(value: str) -> None:
    with pytest.raises(ValueError):
        parse_endpoint(value)


def test_read_deduplicates_and_counts_invalid_lines(tmp_path) -> None:
    path = tmp_path / "proxies.txt"
    path.write_text(
        "\ufeff# comment\n"
        "1.2.3.4:8080\n"
        "1.2.3.4:8080\n"
        "bad line\n"
        "5.6.7.8:3128 # inline comment\n",
        encoding="utf-8",
    )

    state = TxtProxyStore(path).read()

    assert state.entries == [("1.2.3.4", 8080), ("5.6.7.8", 3128)]
    assert state.invalid_lines == 1
    assert state.duplicate_lines == 1


def test_atomic_write_is_normalized_and_backup_is_created(tmp_path) -> None:
    path = tmp_path / "proxies.txt"
    path.write_text("old content\n", encoding="utf-8")
    store = TxtProxyStore(path)

    store.write([("1.2.3.4", 8080), ("1.2.3.4", 8080)])

    assert path.read_text(encoding="utf-8") == "1.2.3.4:8080\n"
    backup = store.backup()
    assert backup is not None
    assert backup.read_text(encoding="utf-8") == "1.2.3.4:8080\n"
