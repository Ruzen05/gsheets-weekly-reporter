"""End-to-end weekly reporting pipeline and `croniter`-based daemon scheduler."""

from __future__ import annotations

import asyncio
import json
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from datetime import UTC, datetime

import httpx
from croniter import croniter

from gsheets_reporter.config import Settings
from gsheets_reporter.db import Database
from gsheets_reporter.models import (
    EmailDeliveryResult,
    ReportRunRecord,
    RunStatus,
    SheetSyncResult,
    SourceType,
    WeeklySummary,
)
from gsheets_reporter.services.mailer import MailerService
from gsheets_reporter.services.sheets_client import (
    GSpreadSheetsBackend,
    LocalWorkbookBackend,
    SheetsBackend,
)
from gsheets_reporter.services.sources import aggregate_weekly_kpis, collect_metrics


@dataclass(slots=True)
class PipelineResult:
    """Result object returned by a single pipeline execution."""

    week_key: str
    status: RunStatus
    summary: WeeklySummary
    sheet_result: SheetSyncResult | None = None
    email_result: EmailDeliveryResult | None = None
    run_record: ReportRunRecord | None = None
    skipped_reason: str | None = None


class ReporterPipeline:
    """Coordinates collection, KPI aggregation, sheet sync, email delivery, and SQLite logging."""

    def __init__(
        self,
        settings: Settings,
        *,
        db: Database | None = None,
        sheets_backend: SheetsBackend | None = None,
        mailer: MailerService | None = None,
        transport: httpx.AsyncBaseTransport | None = None,
    ) -> None:
        self.settings = settings
        self._external_db = db
        self._sheets_backend = sheets_backend
        self._mailer = mailer
        self._transport = transport

    def _build_sheets_backend(self, *, dry_run: bool) -> SheetsBackend:
        if self._sheets_backend is not None:
            return self._sheets_backend
        if dry_run:
            return LocalWorkbookBackend(self.settings.dry_run_output_dir)
        return GSpreadSheetsBackend(
            service_account_file=self.settings.google_service_account_file,
            service_account_json=self.settings.google_service_account_json,
            spreadsheet_id=self.settings.spreadsheet_id,
            spreadsheet_name=self.settings.spreadsheet_name,
        )

    def _build_mailer(self) -> MailerService:
        if self._mailer is not None:
            return self._mailer
        return MailerService(
            sender=self.settings.email_from,
            recipients=self.settings.email_recipients,
            smtp_host=self.settings.smtp_host,
            smtp_port=self.settings.smtp_port,
            smtp_username=self.settings.smtp_username,
            smtp_password=self.settings.smtp_password,
            smtp_use_tls=self.settings.smtp_use_tls,
        )

    async def collect_summary(
        self,
        *,
        source: str | None = None,
        source_type: str | SourceType | None = None,
        target_week: str | None = None,
    ) -> tuple[SourceType, WeeklySummary, list]:
        """Collect source records and compute the weekly summary without side effects."""
        location = source or self.settings.source_location
        explicit_type = source_type if source_type is not None else None
        resolved_type, records = await collect_metrics(
            location,
            source_type=explicit_type,
            allow_private_urls=self.settings.allow_private_urls,
            github_token=self.settings.github_token,
            http_timeout=self.settings.http_timeout_seconds,
            transport=self._transport,
        )
        summary, week_records = aggregate_weekly_kpis(
            records,
            target_week=target_week,
            source_type=resolved_type.value,
            source_location=location,
            max_top_rows=self.settings.max_top_rows,
        )
        return resolved_type, summary, week_records

    async def run_once(
        self,
        *,
        source: str | None = None,
        source_type: str | SourceType | None = None,
        target_week: str | None = None,
        dry_run: bool = False,
        force: bool = False,
    ) -> PipelineResult:
        """Execute one full reporting cycle with idempotent `week_key` protection."""
        resolved_type, summary, week_records = await self.collect_summary(
            source=source,
            source_type=source_type,
            target_week=target_week,
        )

        owns_db = self._external_db is None
        db = self._external_db or Database(self.settings.db_path)
        if owns_db:
            await db.connect()

        try:
            existing = await db.get_run_by_week(summary.week_key)
            if existing is not None and not force:
                already_done = existing.status == RunStatus.SUCCESS.value or (
                    dry_run and existing.status == RunStatus.DRY_RUN.value
                )
                if already_done:
                    return PipelineResult(
                        week_key=summary.week_key,
                        status=RunStatus.SKIPPED,
                        summary=summary,
                        run_record=existing,
                        skipped_reason=(
                            f"Week '{summary.week_key}' already recorded with status "
                            f"'{existing.status}' (pass --force to re-run)."
                        ),
                    )

            backend = self._build_sheets_backend(dry_run=dry_run)
            sheet_result = await backend.sync(summary, week_records)

            mailer = self._build_mailer()
            email_result = await mailer.deliver(
                summary,
                dry_run=dry_run,
                eml_output_dir=self.settings.dry_run_output_dir,
            )

            run_status = RunStatus.DRY_RUN if dry_run else RunStatus.SUCCESS
            record = await db.record_run(
                week_key=summary.week_key,
                source_type=resolved_type.value,
                rows_synced=len(week_records),
                sheet_target=sheet_result.target,
                email_recipients=email_result.recipients,
                status=run_status.value,
                summary_json=json.dumps(summary.to_dict()),
            )
            return PipelineResult(
                week_key=summary.week_key,
                status=run_status,
                summary=summary,
                sheet_result=sheet_result,
                email_result=email_result,
                run_record=record,
            )
        finally:
            if owns_db:
                await db.close()

    async def run_daemon(
        self,
        *,
        cron_expr: str | None = None,
        source: str | None = None,
        source_type: str | SourceType | None = None,
        dry_run: bool = False,
        force: bool = False,
        max_runs: int | None = None,
        sleep_fn: Callable[[float], Awaitable[None]] = asyncio.sleep,
        now_fn: Callable[[], datetime] | None = None,
        on_run: Callable[[PipelineResult], Awaitable[None] | None] | None = None,
    ) -> list[PipelineResult]:
        """Run the weekly reporting loop according to a `croniter` schedule."""
        schedule = cron_expr or self.settings.cron_schedule
        if not croniter.is_valid(schedule):
            raise ValueError(f"Invalid cron expression: '{schedule}'")

        clock = now_fn or (lambda: datetime.now(UTC))
        results: list[PipelineResult] = []
        completed = 0

        while max_runs is None or completed < max_runs:
            now = clock()
            next_run = croniter(schedule, now).get_next(datetime)
            delay = max(0.0, (next_run - now).total_seconds())
            if delay > 0:
                await sleep_fn(delay)

            result = await self.run_once(
                source=source,
                source_type=source_type,
                dry_run=dry_run,
                force=force,
            )
            results.append(result)
            completed += 1
            if on_run is not None:
                maybe_coro = on_run(result)
                if maybe_coro is not None:
                    await maybe_coro

        return results
