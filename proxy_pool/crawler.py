from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import Protocol as TypingProtocol

from .config import Settings
from .source import SourceError, SourceFetchResult, ZdayeSource
from .txt_store import TxtProxyStore
from .validator import EndpointValidationOutcome, ProxyValidator


class SourceLike(TypingProtocol):
    async def fetch(self) -> SourceFetchResult: ...

    async def close(self) -> None: ...


class ValidatorLike(TypingProtocol):
    async def validate_endpoints(
        self,
        endpoints: list[tuple[str, int]],
        *,
        target_url: str | None = None,
    ) -> list[EndpointValidationOutcome]: ...

    async def target_reachable(self, target_url: str | None = None) -> bool: ...


@dataclass(frozen=True, slots=True)
class CrawlSummary:
    file_path: Path
    source_candidates: int
    unique_endpoints: int
    validated: int
    usable: int
    added: int
    file_entries: int


@dataclass(frozen=True, slots=True)
class CleanSummary:
    file_path: Path
    before: int
    after: int
    removed: int
    invalid_format_lines: int
    duplicate_lines: int
    backup_path: Path | None


class ProxyFileCrawler:
    def __init__(
        self,
        settings: Settings,
        *,
        source: SourceLike | None = None,
        validator: ValidatorLike | None = None,
    ) -> None:
        self.settings = settings
        self.source = source
        self.validator = validator or ProxyValidator(settings)
        self._owns_source = source is None

    async def close(self) -> None:
        if self._owns_source and self.source is not None:
            await self.source.close()

    async def crawl(
        self,
        file_path: str | Path | None = None,
        *,
        merge: bool = True,
    ) -> CrawlSummary:
        path = Path(file_path) if file_path is not None else self.settings.proxy_file
        store = TxtProxyStore(path)
        if self.source is None:
            self.source = ZdayeSource(self.settings)
        try:
            source_result = await self.source.fetch()
            if not source_result.candidates:
                raise SourceError("source page contained no proxy candidates")

            endpoints = list(
                dict.fromkeys(
                    (candidate.host, candidate.port)
                    for candidate in source_result.candidates
                )
            )
            outcomes = await self.validator.validate_endpoints(endpoints)
            usable = [
                (outcome.host, outcome.port)
                for outcome in outcomes
                if outcome.result.success
            ]
            if not usable:
                raise SourceError(
                    "no proxy passed validation; proxy file was not modified"
                )

            existing: list[tuple[str, int]] = []
            if merge and store.path.exists():
                existing = store.read().entries
            merged = list(dict.fromkeys([*existing, *usable]))
            store.write(merged)
            return CrawlSummary(
                file_path=path,
                source_candidates=len(source_result.candidates),
                unique_endpoints=len(endpoints),
                validated=len(outcomes),
                usable=len(usable),
                added=len(set(usable) - set(existing)),
                file_entries=len(merged),
            )
        finally:
            await self.close()

    async def clean(
        self,
        file_path: str | Path | None = None,
        *,
        create_backup: bool = True,
    ) -> CleanSummary:
        path = Path(file_path) if file_path is not None else self.settings.proxy_file
        store = TxtProxyStore(path)
        state = store.read()
        if state.entries and not await self.validator.target_reachable():
            raise RuntimeError(
                "validation target is unreachable; proxy file was not modified"
            )

        outcomes = await self.validator.validate_endpoints(state.entries)
        usable = [
            (outcome.host, outcome.port)
            for outcome in outcomes
            if outcome.result.success
        ]
        if state.entries and not usable and not await self.validator.target_reachable():
            raise RuntimeError(
                "validation target became unreachable; proxy file was not modified"
            )
        removed = len(state.entries) - len(usable) + state.invalid_lines
        backup_path = None
        if (removed > 0 or state.duplicate_lines > 0) and create_backup:
            backup_path = store.backup()
        store.write(usable)
        return CleanSummary(
            file_path=path,
            before=len(state.entries),
            after=len(usable),
            removed=removed,
            invalid_format_lines=state.invalid_lines,
            duplicate_lines=state.duplicate_lines,
            backup_path=backup_path,
        )
