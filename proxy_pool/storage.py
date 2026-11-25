from __future__ import annotations

import sqlite3
from collections.abc import Iterable, Iterator
from contextlib import contextmanager
from datetime import UTC, datetime, timedelta
from pathlib import Path

from .models import ProxyCandidate, ProxyRecord, ValidationResult


def utc_now() -> datetime:
    return datetime.now(UTC)


def isoformat(value: datetime) -> str:
    return value.isoformat(timespec="seconds")


class ProxyRepository:
    def __init__(self, database_path: str | Path) -> None:
        self.database_path = Path(database_path)
        self.database_path.parent.mkdir(parents=True, exist_ok=True)
        self._initialize()

    def _connect(self) -> sqlite3.Connection:
        connection = sqlite3.connect(self.database_path, timeout=15)
        connection.row_factory = sqlite3.Row
        connection.execute("PRAGMA busy_timeout = 15000")
        return connection

    @contextmanager
    def _connection(self) -> Iterator[sqlite3.Connection]:
        connection = self._connect()
        try:
            with connection:
                yield connection
        finally:
            connection.close()

    def _initialize(self) -> None:
        with self._connection() as connection:
            connection.execute("PRAGMA journal_mode = WAL")
            connection.executescript(
                """
                CREATE TABLE IF NOT EXISTS proxies (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    host TEXT NOT NULL,
                    port INTEGER NOT NULL,
                    protocol TEXT NOT NULL,
                    source_url TEXT NOT NULL,
                    location TEXT,
                    carrier TEXT,
                    anonymity TEXT,
                    latency_ms REAL,
                    first_seen_at TEXT NOT NULL,
                    last_seen_at TEXT NOT NULL,
                    last_checked_at TEXT,
                    last_success_at TEXT,
                    consecutive_failures INTEGER NOT NULL DEFAULT 0,
                    status TEXT NOT NULL DEFAULT 'candidate',
                    updated_at TEXT NOT NULL,
                    UNIQUE(host, port, protocol)
                );

                CREATE INDEX IF NOT EXISTS idx_proxies_healthy
                    ON proxies(status, protocol, last_success_at, latency_ms);

                CREATE INDEX IF NOT EXISTS idx_proxies_check_order
                    ON proxies(status, last_checked_at);

                CREATE TABLE IF NOT EXISTS refresh_runs (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    kind TEXT NOT NULL,
                    started_at TEXT NOT NULL,
                    finished_at TEXT,
                    status TEXT NOT NULL,
                    pages_fetched INTEGER NOT NULL DEFAULT 0,
                    candidates_seen INTEGER NOT NULL DEFAULT 0,
                    validated INTEGER NOT NULL DEFAULT 0,
                    healthy INTEGER NOT NULL DEFAULT 0,
                    source_blocked INTEGER NOT NULL DEFAULT 0,
                    error TEXT
                );
                """
            )

    def upsert_candidates(
        self,
        candidates: Iterable[ProxyCandidate],
        *,
        observed_at: datetime | None = None,
    ) -> int:
        now = isoformat(observed_at or utc_now())
        records = list(candidates)
        if not records:
            return 0
        with self._connection() as connection:
            connection.executemany(
                """
                INSERT INTO proxies (
                    host, port, protocol, source_url, location, carrier,
                    anonymity, first_seen_at, last_seen_at, updated_at
                )
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(host, port, protocol) DO UPDATE SET
                    source_url = excluded.source_url,
                    location = COALESCE(excluded.location, proxies.location),
                    carrier = COALESCE(excluded.carrier, proxies.carrier),
                    anonymity = COALESCE(excluded.anonymity, proxies.anonymity),
                    last_seen_at = excluded.last_seen_at,
                    updated_at = excluded.updated_at
                """,
                [
                    (
                        record.host,
                        record.port,
                        record.protocol,
                        record.source_url,
                        record.location,
                        record.carrier,
                        record.anonymity,
                        now,
                        now,
                        now,
                    )
                    for record in records
                ],
            )
        return len(records)

    def apply_validations(
        self,
        validations: Iterable[tuple[str, int, str, ValidationResult]],
        *,
        failure_threshold: int,
        checked_at: datetime | None = None,
    ) -> int:
        now = isoformat(checked_at or utc_now())
        results = list(validations)
        if not results:
            return 0

        with self._connection() as connection:
            for host, port, protocol, result in results:
                row = connection.execute(
                    """
                    SELECT status, consecutive_failures
                    FROM proxies
                    WHERE host = ? AND port = ? AND protocol = ?
                    """,
                    (host, port, protocol),
                ).fetchone()
                if row is None:
                    continue
                if result.success:
                    connection.execute(
                        """
                        UPDATE proxies SET
                            status = 'alive',
                            latency_ms = ?,
                            last_checked_at = ?,
                            last_success_at = ?,
                            consecutive_failures = 0,
                            updated_at = ?
                        WHERE host = ? AND port = ? AND protocol = ?
                        """,
                        (
                            result.latency_ms,
                            now,
                            now,
                            now,
                            host,
                            port,
                            protocol,
                        ),
                    )
                else:
                    failures = int(row["consecutive_failures"]) + 1
                    status = (
                        "dead" if failures >= failure_threshold else str(row["status"])
                    )
                    connection.execute(
                        """
                        UPDATE proxies SET
                            status = ?,
                            last_checked_at = ?,
                            consecutive_failures = ?,
                            updated_at = ?
                        WHERE host = ? AND port = ? AND protocol = ?
                        """,
                        (
                            status,
                            now,
                            failures,
                            now,
                            host,
                            port,
                            protocol,
                        ),
                    )
        return len(results)

    def validation_targets(
        self,
        *,
        limit: int,
        due_before: datetime | None = None,
    ) -> list[ProxyRecord]:
        parameters: list[object] = []
        due_clause = ""
        if due_before is not None:
            due_clause = "AND (last_checked_at IS NULL OR last_checked_at <= ?)"
            parameters.append(isoformat(due_before))
        parameters.append(limit)
        with self._connection() as connection:
            rows = connection.execute(
                f"""
                SELECT *
                FROM proxies
                WHERE status IN ('candidate', 'alive')
                {due_clause}
                ORDER BY
                    CASE WHEN last_checked_at IS NULL THEN 0 ELSE 1 END,
                    last_checked_at ASC,
                    last_success_at ASC
                LIMIT ?
                """,
                parameters,
            ).fetchall()
        return [self._row_to_record(row) for row in rows]

    def get_healthy(
        self,
        *,
        protocol: str | None,
        limit: int,
        offset: int,
        ttl_seconds: int,
        now: datetime | None = None,
    ) -> list[ProxyRecord]:
        cutoff = isoformat((now or utc_now()) - timedelta(seconds=ttl_seconds))
        parameters: list[object] = [cutoff]
        protocol_clause = ""
        if protocol is not None:
            protocol_clause = "AND protocol = ?"
            parameters.append(protocol)
        parameters.extend([limit, offset])
        with self._connection() as connection:
            rows = connection.execute(
                f"""
                SELECT *
                FROM proxies
                WHERE status = 'alive'
                  AND last_success_at IS NOT NULL
                  AND last_success_at >= ?
                  {protocol_clause}
                ORDER BY latency_ms IS NULL, latency_ms ASC, last_success_at DESC
                LIMIT ? OFFSET ?
                """,
                parameters,
            ).fetchall()
        return [self._row_to_record(row) for row in rows]

    def count_healthy(
        self,
        *,
        protocol: str | None,
        ttl_seconds: int,
        now: datetime | None = None,
    ) -> int:
        cutoff = isoformat((now or utc_now()) - timedelta(seconds=ttl_seconds))
        parameters: list[object] = [cutoff]
        protocol_clause = ""
        if protocol is not None:
            protocol_clause = "AND protocol = ?"
            parameters.append(protocol)
        with self._connection() as connection:
            row = connection.execute(
                f"""
                SELECT COUNT(*) AS count
                FROM proxies
                WHERE status = 'alive'
                  AND last_success_at IS NOT NULL
                  AND last_success_at >= ?
                  {protocol_clause}
                """,
                parameters,
            ).fetchone()
        return int(row["count"])

    def random_healthy(
        self,
        *,
        protocol: str | None,
        ttl_seconds: int,
        now: datetime | None = None,
    ) -> ProxyRecord | None:
        cutoff = isoformat((now or utc_now()) - timedelta(seconds=ttl_seconds))
        parameters: list[object] = [cutoff]
        protocol_clause = ""
        if protocol is not None:
            protocol_clause = "AND protocol = ?"
            parameters.append(protocol)
        with self._connection() as connection:
            row = connection.execute(
                f"""
                SELECT *
                FROM proxies
                WHERE status = 'alive'
                  AND last_success_at IS NOT NULL
                  AND last_success_at >= ?
                  {protocol_clause}
                ORDER BY RANDOM()
                LIMIT 1
                """,
                parameters,
            ).fetchone()
        return self._row_to_record(row) if row else None

    def stats(
        self, *, ttl_seconds: int, now: datetime | None = None
    ) -> dict[str, object]:
        current = now or utc_now()
        cutoff = isoformat(current - timedelta(seconds=ttl_seconds))
        with self._connection() as connection:
            status_rows = connection.execute(
                "SELECT status, COUNT(*) AS count FROM proxies GROUP BY status"
            ).fetchall()
            protocol_rows = connection.execute(
                """
                SELECT protocol, COUNT(*) AS count
                FROM proxies
                WHERE status = 'alive'
                  AND last_success_at IS NOT NULL
                  AND last_success_at >= ?
                GROUP BY protocol
                """,
                (cutoff,),
            ).fetchall()
            stale_row = connection.execute(
                """
                SELECT COUNT(*) AS count
                FROM proxies
                WHERE status = 'alive'
                  AND (last_success_at IS NULL OR last_success_at < ?)
                """,
                (cutoff,),
            ).fetchone()
            validation_row = connection.execute(
                "SELECT MAX(last_checked_at) AS last_validation_at FROM proxies"
            ).fetchone()
        statuses = {str(row["status"]): int(row["count"]) for row in status_rows}
        protocols = {str(row["protocol"]): int(row["count"]) for row in protocol_rows}
        return {
            "total": sum(statuses.values()),
            "available": sum(protocols.values()),
            "candidate": statuses.get("candidate", 0),
            "alive": statuses.get("alive", 0),
            "dead": statuses.get("dead", 0),
            "stale": int(stale_row["count"]),
            "protocols": {"http": 0, "https": 0, **protocols},
            "last_validation_at": validation_row["last_validation_at"],
        }

    def record_refresh_start(self, kind: str, started_at: datetime) -> int:
        with self._connection() as connection:
            cursor = connection.execute(
                """
                INSERT INTO refresh_runs (kind, started_at, status)
                VALUES (?, ?, 'running')
                """,
                (kind, isoformat(started_at)),
            )
            return int(cursor.lastrowid)

    def record_refresh_finish(
        self,
        run_id: int,
        *,
        status: str,
        finished_at: datetime,
        pages_fetched: int = 0,
        candidates_seen: int = 0,
        validated: int = 0,
        healthy: int = 0,
        source_blocked: bool = False,
        error: str | None = None,
    ) -> None:
        with self._connection() as connection:
            connection.execute(
                """
                UPDATE refresh_runs SET
                    finished_at = ?,
                    status = ?,
                    pages_fetched = ?,
                    candidates_seen = ?,
                    validated = ?,
                    healthy = ?,
                    source_blocked = ?,
                    error = ?
                WHERE id = ?
                """,
                (
                    isoformat(finished_at),
                    status,
                    pages_fetched,
                    candidates_seen,
                    validated,
                    healthy,
                    int(source_blocked),
                    error,
                    run_id,
                ),
            )

    def latest_refresh(self) -> dict[str, object] | None:
        with self._connection() as connection:
            row = connection.execute(
                """
                SELECT *
                FROM refresh_runs
                WHERE kind IN ('startup', 'sync', 'manual')
                ORDER BY id DESC
                LIMIT 1
                """
            ).fetchone()
        if row is None:
            return None
        return {
            "kind": str(row["kind"]),
            "started_at": str(row["started_at"]),
            "finished_at": row["finished_at"],
            "status": str(row["status"]),
            "pages_fetched": int(row["pages_fetched"]),
            "candidates_seen": int(row["candidates_seen"]),
            "validated": int(row["validated"]),
            "healthy": int(row["healthy"]),
            "source_blocked": bool(row["source_blocked"]),
            "error": row["error"],
        }

    @staticmethod
    def _row_to_record(row: sqlite3.Row) -> ProxyRecord:
        return ProxyRecord(
            host=str(row["host"]),
            port=int(row["port"]),
            protocol=str(row["protocol"]),
            location=row["location"],
            carrier=row["carrier"],
            anonymity=row["anonymity"],
            latency_ms=(
                float(row["latency_ms"]) if row["latency_ms"] is not None else None
            ),
            first_seen_at=str(row["first_seen_at"]),
            last_seen_at=str(row["last_seen_at"]),
            last_checked_at=row["last_checked_at"],
            last_success_at=row["last_success_at"],
            consecutive_failures=int(row["consecutive_failures"]),
            status=str(row["status"]),
        )
