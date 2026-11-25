from __future__ import annotations

from datetime import timedelta

from proxy_pool.models import ProxyCandidate, ValidationResult
from proxy_pool.storage import ProxyRepository, utc_now


def candidate(
    host: str = "1.2.3.4",
    port: int = 8080,
    protocol: str = "https",
) -> ProxyCandidate:
    return ProxyCandidate(
        host=host,
        port=port,
        protocol=protocol,
        source_url="https://www.zdaye.com/free/",
        location="上海",
    )


def test_upsert_deduplicates_and_survives_reopen(tmp_path) -> None:
    database = tmp_path / "pool.sqlite3"
    repository = ProxyRepository(database)
    repository.upsert_candidates([candidate(), candidate()])
    repository.upsert_candidates([candidate()])

    reopened = ProxyRepository(database)
    assert reopened.stats(ttl_seconds=600)["total"] == 1
    assert reopened.stats(ttl_seconds=600)["candidate"] == 1


def test_validation_marks_alive_and_dead_after_threshold(tmp_path) -> None:
    repository = ProxyRepository(tmp_path / "pool.sqlite3")
    repository.upsert_candidates([candidate()])

    repository.apply_validations(
        [
            (
                "1.2.3.4",
                8080,
                "https",
                ValidationResult(True, 125.5),
            )
        ],
        failure_threshold=3,
    )
    assert repository.count_healthy(protocol="https", ttl_seconds=600) == 1

    repository.apply_validations(
        [
            (
                "1.2.3.4",
                8080,
                "https",
                ValidationResult(False, None, "timeout"),
            )
        ],
        failure_threshold=3,
    )
    assert repository.count_healthy(protocol="https", ttl_seconds=600) == 1

    repository.apply_validations(
        [
            (
                "1.2.3.4",
                8080,
                "https",
                ValidationResult(False, None, "timeout"),
            ),
            (
                "1.2.3.4",
                8080,
                "https",
                ValidationResult(False, None, "timeout"),
            ),
        ],
        failure_threshold=3,
    )
    assert repository.count_healthy(protocol="https", ttl_seconds=600) == 0
    assert repository.stats(ttl_seconds=600)["dead"] == 1


def test_ttl_hides_old_success_but_preserves_record(tmp_path) -> None:
    repository = ProxyRepository(tmp_path / "pool.sqlite3")
    repository.upsert_candidates([candidate()])
    old_time = utc_now() - timedelta(hours=2)
    repository.apply_validations(
        [
            (
                "1.2.3.4",
                8080,
                "https",
                ValidationResult(True, 100),
            )
        ],
        failure_threshold=3,
        checked_at=old_time,
    )

    assert repository.count_healthy(protocol=None, ttl_seconds=600) == 0
    stats = repository.stats(ttl_seconds=600)
    assert stats["alive"] == 1
    assert stats["stale"] == 1


def test_filters_by_protocol_and_random_selection(tmp_path) -> None:
    repository = ProxyRepository(tmp_path / "pool.sqlite3")
    repository.upsert_candidates(
        [
            candidate(host="1.1.1.1", protocol="http"),
            candidate(host="2.2.2.2", protocol="https"),
        ]
    )
    repository.apply_validations(
        [
            ("1.1.1.1", 8080, "http", ValidationResult(True, 80)),
            ("2.2.2.2", 8080, "https", ValidationResult(True, 90)),
        ],
        failure_threshold=3,
    )

    http_proxies = repository.get_healthy(
        protocol="http", limit=10, offset=0, ttl_seconds=600
    )
    assert [(item.host, item.protocol) for item in http_proxies] == [
        ("1.1.1.1", "http")
    ]
    random_proxy = repository.random_healthy(protocol="https", ttl_seconds=600)
    assert random_proxy is not None
    assert random_proxy.host == "2.2.2.2"
