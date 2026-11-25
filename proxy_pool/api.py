from __future__ import annotations

import asyncio
import logging
from contextlib import asynccontextmanager
from typing import Literal

from fastapi import FastAPI, HTTPException, Query, Request, Response, status
from pydantic import BaseModel

from .config import Settings
from .service import ProxyPoolService
from .source import ZdayeSource
from .storage import ProxyRepository
from .validator import ProxyValidator

logger = logging.getLogger(__name__)
ProtocolQuery = Literal["http", "https"]


class ProxyResponse(BaseModel):
    host: str
    port: int
    protocol: ProtocolQuery
    proxy_url: str
    latency_ms: float | None
    location: str | None
    last_checked_at: str | None


class ProxyListResponse(BaseModel):
    items: list[ProxyResponse]
    total: int
    limit: int
    offset: int


class RefreshResponse(BaseModel):
    accepted: bool
    message: str


class ErrorDetail(BaseModel):
    code: str
    message: str


class HealthResponse(BaseModel):
    status: str
    available: int
    source_blocked: bool
    latest_refresh: dict[str, object] | None
    refresh_running: bool


class StatsResponse(BaseModel):
    total: int
    available: int
    candidate: int
    alive: int
    dead: int
    stale: int
    protocols: dict[str, int]
    last_validation_at: str | None
    latest_refresh: dict[str, object] | None
    refresh_running: bool


def create_app(settings: Settings | None = None) -> FastAPI:
    app_settings = settings or Settings.from_env()
    repository = ProxyRepository(app_settings.database_path)
    source = ZdayeSource(app_settings)
    validator = ProxyValidator(app_settings)
    service = ProxyPoolService(app_settings, repository, source, validator)

    @asynccontextmanager
    async def lifespan(app: FastAPI):
        app.state.service = service
        if app_settings.background_enabled:
            await service.start()
        try:
            yield
        finally:
            await service.stop()

    app = FastAPI(
        title="Zdaye Proxy Pool",
        version="0.2.0",
        description=(
            "A locally hosted pool of validated HTTP/HTTPS proxies sourced "
            "from the public zdaye.com free proxy page."
        ),
        lifespan=lifespan,
    )
    app.state.service = service

    def get_service(request: Request) -> ProxyPoolService:
        return request.app.state.service

    @app.get("/health", response_model=HealthResponse)
    async def health(request: Request) -> dict[str, object]:
        return await get_service(request).health_snapshot()

    @app.get("/proxies", response_model=ProxyListResponse)
    async def list_proxies(
        request: Request,
        protocol: ProtocolQuery | None = None,
        limit: int = Query(default=20, ge=1, le=100),
        offset: int = Query(default=0, ge=0),
    ) -> dict[str, object]:
        pool = get_service(request)
        records, total = await asyncio.gather(
            asyncio.to_thread(
                pool.repository.get_healthy,
                protocol=protocol,
                limit=limit,
                offset=offset,
                ttl_seconds=app_settings.proxy_ttl_seconds,
            ),
            asyncio.to_thread(
                pool.repository.count_healthy,
                protocol=protocol,
                ttl_seconds=app_settings.proxy_ttl_seconds,
            ),
        )
        return {
            "items": [record.as_public_dict() for record in records],
            "total": total,
            "limit": limit,
            "offset": offset,
        }

    @app.get(
        "/proxies/random",
        response_model=ProxyResponse,
        responses={
            503: {
                "model": ErrorDetail,
                "description": "No healthy proxy is currently available",
            }
        },
    )
    async def random_proxy(
        request: Request,
        response: Response,
        protocol: ProtocolQuery | None = None,
    ) -> dict[str, object]:
        pool = get_service(request)
        record = await asyncio.to_thread(
            pool.repository.random_healthy,
            protocol=protocol,
            ttl_seconds=app_settings.proxy_ttl_seconds,
        )
        if record is None:
            raise HTTPException(
                status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
                detail=ErrorDetail(
                    code="NO_HEALTHY_PROXY",
                    message="No healthy proxy matches the requested protocol",
                ).model_dump(),
            )
        response.headers["Cache-Control"] = "no-store"
        return record.as_public_dict()

    @app.get("/stats", response_model=StatsResponse)
    async def stats(request: Request) -> dict[str, object]:
        return await get_service(request).stats_snapshot()

    @app.post(
        "/refresh",
        response_model=RefreshResponse,
        status_code=status.HTTP_202_ACCEPTED,
    )
    async def refresh(request: Request) -> dict[str, object]:
        started = get_service(request).request_refresh()
        return {
            "accepted": started,
            "message": (
                "Refresh started in the background"
                if started
                else "A refresh is already running"
            ),
        }

    return app
