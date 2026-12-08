"""Async SQLite persistence with WAL mode, migrations, and serialized writes."""

from __future__ import annotations

import asyncio
import json
from datetime import UTC, datetime
from pathlib import Path

import aiosqlite

from gsheets_reporter.models import ReportRunRecord

MIGRATIONS_DIR = Path(__file__).resolve().parent / "migrations"


class Database:
    """Async SQLite store managing migrations and weekly `report_runs` history."""

    def __init__(self, db_path: Path) -> None:
        self.db_path = db_path
        self._conn: aiosqlite.Connection | None = None
        self._write_lock = asyncio.Lock()

    async def __aenter__(self) -> Database:
        await self.connect()
        return self

    async def __aexit__(self, exc_type: object, exc: object, tb: object) -> None:
        await self.close()

    async def connect(self) -> None:
        """Open the SQLite connection, apply pragmas, and run pending migrations."""
        if self._conn is not None:
            return
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        conn = await aiosqlite.connect(self.db_path)
        conn.row_factory = aiosqlite.Row
        await conn.execute("PRAGMA journal_mode=WAL;")
        await conn.execute("PRAGMA foreign_keys=ON;")
        await conn.execute("PRAGMA busy_timeout=5000;")
        await conn.commit()
        self._conn = conn
        await self.apply_migrations()

    async def close(self) -> None:
        """Close the active SQLite connection."""
        if self._conn is not None:
            await self._conn.close()
            self._conn = None

    def _require_conn(self) -> aiosqlite.Connection:
        if self._conn is None:
            raise RuntimeError("Database is not connected; call connect() or use async with.")
        return self._conn

    async def apply_migrations(self) -> list[str]:
        """Apply ordered SQL migration files and record them in `schema_migrations`."""
        conn = self._require_conn()
        applied_now: list[str] = []
        migration_files = sorted(MIGRATIONS_DIR.glob("*.sql"))

        async with self._write_lock:
            await conn.execute(
                """
                CREATE TABLE IF NOT EXISTS schema_migrations (
                    version TEXT PRIMARY KEY,
                    applied_at TEXT NOT NULL
                )
                """
            )
            await conn.commit()

            cursor = await conn.execute("SELECT version FROM schema_migrations")
            rows = await cursor.fetchall()
            already_applied = {row["version"] for row in rows}

            for path in migration_files:
                version = path.name
                if version in already_applied:
                    continue
                sql = path.read_text(encoding="utf-8")
                await conn.executescript(sql)
                now_iso = datetime.now(UTC).isoformat()
                await conn.execute(
                    "INSERT INTO schema_migrations (version, applied_at) VALUES (?, ?)",
                    (version, now_iso),
                )
                await conn.commit()
                applied_now.append(version)

        return applied_now

    async def get_run_by_week(self, week_key: str) -> ReportRunRecord | None:
        """Return the recorded run for `week_key`, if one exists."""
        conn = self._require_conn()
        cursor = await conn.execute(
            """
            SELECT id, week_key, source_type, rows_synced, sheet_target,
                   email_recipients, status, summary_json, ran_at
            FROM report_runs
            WHERE week_key = ?
            """,
            (week_key,),
        )
        row = await cursor.fetchone()
        return self._row_to_record(row) if row is not None else None

    async def record_run(
        self,
        *,
        week_key: str,
        source_type: str,
        rows_synced: int,
        sheet_target: str,
        email_recipients: list[str],
        status: str,
        summary_json: str,
        ran_at: str | None = None,
    ) -> ReportRunRecord:
        """Insert or update a weekly report run record using a serialized write lock."""
        conn = self._require_conn()
        timestamp = ran_at or datetime.now(UTC).isoformat()
        recipients_json = json.dumps(email_recipients)

        async with self._write_lock:
            await conn.execute(
                """
                INSERT INTO report_runs (
                    week_key, source_type, rows_synced, sheet_target,
                    email_recipients, status, summary_json, ran_at
                )
                VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(week_key) DO UPDATE SET
                    source_type = excluded.source_type,
                    rows_synced = excluded.rows_synced,
                    sheet_target = excluded.sheet_target,
                    email_recipients = excluded.email_recipients,
                    status = excluded.status,
                    summary_json = excluded.summary_json,
                    ran_at = excluded.ran_at
                """,
                (
                    week_key,
                    source_type,
                    rows_synced,
                    sheet_target,
                    recipients_json,
                    status,
                    summary_json,
                    timestamp,
                ),
            )
            await conn.commit()

        record = await self.get_run_by_week(week_key)
        if record is None:
            raise RuntimeError(f"Failed to read back report_run for week_key={week_key}")
        return record

    async def list_runs(self, limit: int = 20) -> list[ReportRunRecord]:
        """List recent report runs ordered newest-first."""
        conn = self._require_conn()
        cursor = await conn.execute(
            """
            SELECT id, week_key, source_type, rows_synced, sheet_target,
                   email_recipients, status, summary_json, ran_at
            FROM report_runs
            ORDER BY ran_at DESC, id DESC
            LIMIT ?
            """,
            (limit,),
        )
        rows = await cursor.fetchall()
        return [self._row_to_record(row) for row in rows]

    @staticmethod
    def _row_to_record(row: aiosqlite.Row) -> ReportRunRecord:
        try:
            recipients = json.loads(row["email_recipients"])
            if not isinstance(recipients, list):
                recipients = [str(recipients)]
        except json.JSONDecodeError:
            recipients = [r.strip() for r in str(row["email_recipients"]).split(",") if r.strip()]

        return ReportRunRecord(
            id=int(row["id"]),
            week_key=str(row["week_key"]),
            source_type=str(row["source_type"]),
            rows_synced=int(row["rows_synced"]),
            sheet_target=str(row["sheet_target"]),
            email_recipients=[str(r) for r in recipients],
            status=str(row["status"]),
            summary_json=str(row["summary_json"]),
            ran_at=str(row["ran_at"]),
        )
