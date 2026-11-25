from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path
from urllib.parse import urlparse

from dotenv import load_dotenv

PROJECT_ROOT = Path(__file__).resolve().parent.parent


def _env_int(
    name: str,
    default: int,
    *,
    minimum: int | None = None,
    maximum: int | None = None,
) -> int:
    raw = os.getenv(name)
    if raw is None or raw.strip() == "":
        value = default
    else:
        try:
            value = int(raw)
        except ValueError as exc:
            raise ValueError(f"{name} must be an integer") from exc
    if minimum is not None and value < minimum:
        raise ValueError(f"{name} must be at least {minimum}")
    if maximum is not None and value > maximum:
        raise ValueError(f"{name} must be at most {maximum}")
    return value


def _env_bool(name: str, default: bool) -> bool:
    raw = os.getenv(name)
    if raw is None:
        return default
    normalized = raw.strip().lower()
    if normalized in {"1", "true", "yes", "on"}:
        return True
    if normalized in {"0", "false", "no", "off"}:
        return False
    raise ValueError(f"{name} must be a boolean")


def _env_url(name: str, default: str) -> str:
    value = os.getenv(name, default).strip()
    parsed = urlparse(value)
    if parsed.scheme not in {"http", "https"} or not parsed.netloc:
        raise ValueError(f"{name} must be an absolute HTTP(S) URL")
    return value


def _env_project_path(name: str, default: str) -> Path:
    value = Path(os.getenv(name, default)).expanduser()
    if not value.is_absolute():
        value = PROJECT_ROOT / value
    return value.resolve()


@dataclass(frozen=True, slots=True)
class Settings:
    source_url: str = "https://www.zdaye.com/free/"
    source_max_pages: int = 3
    source_request_interval_seconds: float = 2.0
    source_timeout_seconds: float = 15.0
    source_retries: int = 3

    source_refresh_interval_seconds: int = 600
    health_check_interval_seconds: int = 180
    proxy_ttl_seconds: int = 1200
    validation_target_url: str = "https://httpbin.org/ip"
    validation_http_url: str = "http://httpbin.org/ip"
    validation_timeout_seconds: float = 5.0
    validation_concurrency: int = 20
    validation_attempts: int = 2
    failure_threshold: int = 3
    max_validation_targets: int = 500

    host: str = "127.0.0.1"
    port: int = 8000
    proxy_file: Path = PROJECT_ROOT / "proxies.txt"
    database_path: Path = Path("data/proxies.sqlite3")
    background_enabled: bool = True
    log_level: str = "INFO"

    @classmethod
    def from_env(cls, env_file: str | Path | None = ".env") -> Settings:
        if env_file is not None:
            load_dotenv(env_file, override=False)

        database_path = Path(os.getenv("DATABASE_PATH", "data/proxies.sqlite3"))
        proxy_file = _env_project_path("PROXY_FILE", "proxies.txt")
        source_interval = float(os.getenv("SOURCE_REQUEST_INTERVAL_SECONDS", "2"))
        source_timeout = float(os.getenv("SOURCE_TIMEOUT_SECONDS", "15"))
        validation_timeout = float(os.getenv("VALIDATION_TIMEOUT_SECONDS", "5"))
        if source_interval < 2:
            raise ValueError("SOURCE_REQUEST_INTERVAL_SECONDS must be at least 2")
        if source_timeout <= 0 or validation_timeout <= 0:
            raise ValueError("request timeouts must be positive")

        return cls(
            source_url=_env_url("SOURCE_URL", "https://www.zdaye.com/free/"),
            source_max_pages=_env_int("SOURCE_MAX_PAGES", 3, minimum=1, maximum=10),
            source_request_interval_seconds=source_interval,
            source_timeout_seconds=source_timeout,
            source_retries=_env_int("SOURCE_RETRIES", 3, minimum=1, maximum=5),
            source_refresh_interval_seconds=_env_int(
                "SOURCE_REFRESH_INTERVAL_SECONDS", 600, minimum=60
            ),
            health_check_interval_seconds=_env_int(
                "HEALTH_CHECK_INTERVAL_SECONDS", 180, minimum=30
            ),
            proxy_ttl_seconds=_env_int("PROXY_TTL_SECONDS", 1200, minimum=60),
            validation_target_url=_env_url(
                "VALIDATION_TARGET_URL", "https://httpbin.org/ip"
            ),
            validation_http_url=_env_url(
                "VALIDATION_HTTP_URL", "http://httpbin.org/ip"
            ),
            validation_timeout_seconds=validation_timeout,
            validation_concurrency=_env_int(
                "VALIDATION_CONCURRENCY", 20, minimum=1, maximum=50
            ),
            validation_attempts=_env_int(
                "VALIDATION_ATTEMPTS", 2, minimum=1, maximum=3
            ),
            failure_threshold=_env_int("FAILURE_THRESHOLD", 3, minimum=1, maximum=10),
            max_validation_targets=_env_int(
                "MAX_VALIDATION_TARGETS", 500, minimum=1, maximum=2000
            ),
            host=os.getenv("HOST", "127.0.0.1").strip() or "127.0.0.1",
            port=_env_int("PORT", 8000, minimum=1, maximum=65535),
            proxy_file=proxy_file,
            database_path=database_path,
            background_enabled=_env_bool("BACKGROUND_ENABLED", True),
            log_level=os.getenv("LOG_LEVEL", "INFO").strip().upper() or "INFO",
        )
