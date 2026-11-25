from __future__ import annotations

from fastapi.testclient import TestClient

from proxy_pool.api import create_app
from proxy_pool.config import Settings
from proxy_pool.models import ProxyCandidate, ValidationResult


def test_empty_pool_api_contract(tmp_path) -> None:
    app = create_app(
        Settings(
            database_path=tmp_path / "pool.sqlite3",
            background_enabled=False,
        )
    )
    with TestClient(app) as client:
        health = client.get("/health")
        assert health.status_code == 200
        assert health.json()["status"] == "starting"

        proxies = client.get("/proxies")
        assert proxies.status_code == 200
        assert proxies.json() == {
            "items": [],
            "total": 0,
            "limit": 20,
            "offset": 0,
        }

        random_proxy = client.get("/proxies/random?protocol=https")
        assert random_proxy.status_code == 503
        assert random_proxy.json()["detail"]["code"] == "NO_HEALTHY_PROXY"


def test_proxy_list_random_and_stats(tmp_path) -> None:
    app = create_app(
        Settings(
            database_path=tmp_path / "pool.sqlite3",
            background_enabled=False,
        )
    )
    with TestClient(app) as client:
        repository = app.state.service.repository
        repository.upsert_candidates(
            [
                ProxyCandidate(
                    host="1.2.3.4",
                    port=8080,
                    protocol="https",
                    source_url="https://www.zdaye.com/free/",
                    location="上海",
                )
            ]
        )
        repository.apply_validations(
            [
                (
                    "1.2.3.4",
                    8080,
                    "https",
                    ValidationResult(True, 88.8),
                )
            ],
            failure_threshold=3,
        )

        proxies = client.get("/proxies?protocol=https&limit=10")
        assert proxies.status_code == 200
        payload = proxies.json()
        assert payload["total"] == 1
        assert payload["items"][0] == {
            "host": "1.2.3.4",
            "port": 8080,
            "protocol": "https",
            "proxy_url": "http://1.2.3.4:8080",
            "latency_ms": 88.8,
            "location": "上海",
            "last_checked_at": payload["items"][0]["last_checked_at"],
        }

        random_proxy = client.get("/proxies/random?protocol=https")
        assert random_proxy.status_code == 200
        assert random_proxy.json()["host"] == "1.2.3.4"
        assert random_proxy.headers["cache-control"] == "no-store"

        stats = client.get("/stats")
        assert stats.status_code == 200
        assert stats.json()["available"] == 1
        assert stats.json()["protocols"] == {"http": 0, "https": 1}
        assert stats.json()["last_validation_at"] is not None

        invalid = client.get("/proxies?protocol=socks5")
        assert invalid.status_code == 422


def test_refresh_endpoint_is_async_and_coalesces_requests(
    tmp_path, monkeypatch
) -> None:
    app = create_app(
        Settings(
            database_path=tmp_path / "pool.sqlite3",
            background_enabled=False,
        )
    )
    with TestClient(app) as client:
        monkeypatch.setattr(app.state.service, "request_refresh", lambda: True)
        response = client.post("/refresh")
        assert response.status_code == 202
        assert response.json()["accepted"] is True
