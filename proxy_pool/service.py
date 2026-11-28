from __future__ import annotations

import asyncio
import logging
from dataclasses import dataclass
from datetime import timedelta

from .config import Settings
from .source import SourceBlockedError, SourceError, ZdayeSource
from .storage import ProxyRepository, utc_now
from .validator import ProxyValidator

logger = logging.getLogger(__name__)


@dataclass(frozen=True, slots=True)
class RefreshOutcome:
    started: bool
    status: str
    candidates_seen: int = 0
    validated: int = 0
    healthy: int = 0
    error: str | None = None


class ProxyPoolService:
    def __init__(
        self,
        settings: Settings,
        repository: ProxyRepository,
        source: ZdayeSource,
        validator: ProxyValidator,
    ) -> None:
        self.settings = settings
        self.repository = repository
        self.source = source
        self.validator = validator
        self._refresh_lock = asyncio.Lock()
        self._stop_event = asyncio.Event()
        self._background_tasks: list[asyncio.Task[object]] = []
        self._manual_task: asyncio.Task[RefreshOutcome] | None = None
        self._started = False

    async def start(self) -> None:
        if self._started:
            return
        self._started = True
        self._stop_event.clear()
        self._background_tasks = [
            asyncio.create_task(self._run_initial_refresh(), name="proxy-pool-startup"),
            asyncio.create_task(self._run_source_loop(), name="proxy-pool-source-loop"),
            asyncio.create_task(self._run_health_loop(), name="proxy-pool-health-loop"),
        ]
        for warning in self.validator.configuration_warnings():
            logger.warning(warning)
        logger.info("Proxy pool background workers started")

    async def stop(self) -> None:
        was_started = self._started
        if was_started:
            self._started = False
            self._stop_event.set()
            tasks = list(self._background_tasks)
            if self._manual_task is not None and not self._manual_task.done():
                tasks.append(self._manual_task)
            for task in tasks:
                task.cancel()
            if tasks:
                await asyncio.gather(*tasks, return_exceptions=True)
            self._background_tasks.clear()
            self._manual_task = None
        await self.source.close()
        if was_started:
            logger.info("Proxy pool background workers stopped")

    async def _wait_or_stop(self, seconds: float) -> bool:
        try:
            await asyncio.wait_for(self._stop_event.wait(), timeout=seconds)
            return True
        except TimeoutError:
            return False

    async def _run_initial_refresh(self) -> None:
        await self.refresh_and_validate("startup")

    async def _run_source_loop(self) -> None:
        while not self._stop_event.is_set():
            if await self._wait_or_stop(self.settings.source_refresh_interval_seconds):
                return
            await self.refresh_and_validate("sync")

    async def _run_health_loop(self) -> None:
        while not self._stop_event.is_set():
            if await self._wait_or_stop(self.settings.health_check_interval_seconds):
                return
            await self.validate_due()

    def request_refresh(self) -> bool:
        if self._refresh_lock.locked():
            return False
        if self._manual_task is not None and not self._manual_task.done():
            return False
        self._manual_task = asyncio.create_task(
            self.refresh_and_validate("manual"),
            name="proxy-pool-manual-refresh",
        )
        return True

    async def refresh_and_validate(self, kind: str) -> RefreshOutcome:
        if self._refresh_lock.locked():
            return RefreshOutcome(
                started=False,
                status="already_running",
                error="another refresh is already running",
            )

        async with self._refresh_lock:
            started_at = utc_now()
            run_id = await asyncio.to_thread(
                self.repository.record_refresh_start, kind, started_at
            )
            logger.info("Starting %s refresh", kind)
            try:
                source_result = await self.source.fetch()
                if not source_result.candidates:
                    raise SourceError("source page contained no proxy candidates")
                await asyncio.to_thread(
                    self.repository.upsert_candidates,
                    source_result.candidates,
                    observed_at=started_at,
                )
                targets = await asyncio.to_thread(
                    self.repository.validation_targets,
                    limit=self.settings.max_validation_targets,
                )
                outcomes = await self.validator.validate_many(targets)
                await asyncio.to_thread(
                    self.repository.apply_validations,
                    [
                        (
                            outcome.host,
                            outcome.port,
                            outcome.protocol,
                            outcome.result,
                        )
                        for outcome in outcomes
                    ],
                    failure_threshold=self.settings.failure_threshold,
                )
                healthy = await asyncio.to_thread(
                    self.repository.count_healthy,
                    protocol=None,
                    ttl_seconds=self.settings.proxy_ttl_seconds,
                )
                await asyncio.to_thread(
                    self.repository.record_refresh_finish,
                    run_id,
                    status="success",
                    finished_at=utc_now(),
                    pages_fetched=source_result.pages_fetched,
                    candidates_seen=len(source_result.candidates),
                    validated=len(outcomes),
                    healthy=healthy,
                )
                logger.info(
                    "%s refresh complete: %s candidates, %s validated, %s healthy",
                    kind,
                    len(source_result.candidates),
                    len(outcomes),
                    healthy,
                )
                return RefreshOutcome(
                    started=True,
                    status="success",
                    candidates_seen=len(source_result.candidates),
                    validated=len(outcomes),
                    healthy=healthy,
                )
            except asyncio.CancelledError:
                await asyncio.to_thread(
                    self.repository.record_refresh_finish,
                    run_id,
                    status="cancelled",
                    finished_at=utc_now(),
                    error="refresh cancelled",
                )
                raise
            except (SourceBlockedError, SourceError) as exc:
                logger.warning("%s refresh failed: %s", kind, exc)
                await asyncio.to_thread(
                    self.repository.record_refresh_finish,
                    run_id,
                    status="blocked"
                    if isinstance(exc, SourceBlockedError)
                    else "failed",
                    finished_at=utc_now(),
                    source_blocked=isinstance(exc, SourceBlockedError),
                    error=str(exc)[:1000],
                )
                return RefreshOutcome(
                    started=True,
                    status="source_blocked"
                    if isinstance(exc, SourceBlockedError)
                    else "source_failed",
                    error=str(exc),
                )
            except Exception as exc:
                logger.exception("%s refresh crashed", kind)
                await asyncio.to_thread(
                    self.repository.record_refresh_finish,
                    run_id,
                    status="failed",
                    finished_at=utc_now(),
                    error=str(exc)[:1000],
                )
                return RefreshOutcome(
                    started=True,
                    status="failed",
                    error=f"{type(exc).__name__}: {exc}",
                )

    async def validate_due(self) -> int:
        due_before = utc_now() - timedelta(
            seconds=self.settings.health_check_interval_seconds
        )
        targets = await asyncio.to_thread(
            self.repository.validation_targets,
            limit=self.settings.max_validation_targets,
            due_before=due_before,
        )
        if not targets:
            return 0
        outcomes = await self.validator.validate_many(targets)
        await asyncio.to_thread(
            self.repository.apply_validations,
            [
                (
                    outcome.host,
                    outcome.port,
                    outcome.protocol,
                    outcome.result,
                )
                for outcome in outcomes
            ],
            failure_threshold=self.settings.failure_threshold,
        )
        logger.info("Health check completed for %s proxies", len(outcomes))
        return len(outcomes)

    async def health_snapshot(self) -> dict[str, object]:
        stats = await asyncio.to_thread(
            self.repository.stats,
            ttl_seconds=self.settings.proxy_ttl_seconds,
        )
        latest = await asyncio.to_thread(self.repository.latest_refresh)
        if latest is None:
            status = "starting"
        elif latest["status"] == "success" and int(stats["available"]) > 0:
            status = "ok"
        elif latest["status"] == "running":
            status = "starting"
        else:
            status = "degraded"
        return {
            "status": status,
            "available": stats["available"],
            "source_blocked": bool(latest and latest.get("source_blocked", False)),
            "latest_refresh": latest,
            "refresh_running": self._refresh_lock.locked(),
        }

    async def stats_snapshot(self) -> dict[str, object]:
        snapshot = await asyncio.to_thread(
            self.repository.stats,
            ttl_seconds=self.settings.proxy_ttl_seconds,
        )
        latest = await asyncio.to_thread(self.repository.latest_refresh)
        snapshot["latest_refresh"] = latest
        snapshot["refresh_running"] = self._refresh_lock.locked()
        return snapshot
