"""Service layer for ingestion, KPI aggregation, spreadsheets, email, and orchestration."""

from gsheets_reporter.services.mailer import MailerService, build_email_message, render_email_html
from gsheets_reporter.services.pipeline import PipelineResult, ReporterPipeline
from gsheets_reporter.services.sheets_client import (
    GSpreadSheetsBackend,
    LocalWorkbookBackend,
    SheetsBackend,
    build_sheet_tables,
)
from gsheets_reporter.services.sources import (
    SourceError,
    SSRFError,
    aggregate_weekly_kpis,
    collect_from_csv,
    collect_from_github,
    collect_from_http,
    collect_metrics,
    detect_source_type,
    iso_week_key,
    validate_url_safe,
)

__all__ = [
    "GSpreadSheetsBackend",
    "LocalWorkbookBackend",
    "MailerService",
    "PipelineResult",
    "ReporterPipeline",
    "SSRFError",
    "SheetsBackend",
    "SourceError",
    "aggregate_weekly_kpis",
    "build_email_message",
    "build_sheet_tables",
    "collect_from_csv",
    "collect_from_github",
    "collect_from_http",
    "collect_metrics",
    "detect_source_type",
    "iso_week_key",
    "render_email_html",
    "validate_url_safe",
]
