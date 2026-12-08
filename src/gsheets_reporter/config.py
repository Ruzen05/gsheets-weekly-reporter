"""Environment-backed configuration for gsheets-weekly-reporter."""

from __future__ import annotations

import os
from dataclasses import dataclass, field
from pathlib import Path

from dotenv import load_dotenv


def _parse_bool(raw: str | None, default: bool) -> bool:
    if raw is None or raw.strip() == "":
        return default
    return raw.strip().lower() in {"1", "true", "yes", "on"}


def _parse_int(raw: str | None, default: int) -> int:
    if raw is None or raw.strip() == "":
        return default
    return int(raw.strip())


def _parse_float(raw: str | None, default: float) -> float:
    if raw is None or raw.strip() == "":
        return default
    return float(raw.strip())


def _parse_csv_list(raw: str | None) -> list[str]:
    if not raw:
        return []
    return [item.strip() for item in raw.split(",") if item.strip()]


def _optional_str(raw: str | None) -> str | None:
    if raw is None:
        return None
    stripped = raw.strip()
    return stripped if stripped else None


@dataclass(slots=True)
class Settings:
    """Application settings loaded from environment variables and optional `.env` file."""

    db_path: Path = Path("data/gsheets_reporter.db")
    source_type: str = "csv"
    source_location: str = "samples/weekly_sales.csv"
    allow_private_urls: bool = False
    github_token: str | None = None
    http_timeout_seconds: float = 15.0

    google_service_account_file: Path | None = None
    google_service_account_json: str | None = None
    spreadsheet_id: str | None = None
    spreadsheet_name: str | None = "Weekly KPI Report"

    dry_run_output_dir: Path = Path("output")

    smtp_host: str | None = None
    smtp_port: int = 587
    smtp_username: str | None = None
    smtp_password: str | None = None
    smtp_use_tls: bool = True
    email_from: str = "reports@example.com"
    email_recipients: list[str] = field(default_factory=lambda: ["ops@example.com"])

    cron_schedule: str = "0 9 * * 1"
    max_top_rows: int = 15

    @classmethod
    def from_env(cls, env_file: Path | None = None) -> Settings:
        """Load configuration from environment variables and an optional `.env` file."""
        if env_file is not None:
            load_dotenv(dotenv_path=env_file, override=False)
        else:
            load_dotenv(override=False)

        sa_file_raw = _optional_str(os.getenv("GOOGLE_SERVICE_ACCOUNT_FILE"))
        recipients = _parse_csv_list(os.getenv("EMAIL_RECIPIENTS"))
        if not recipients:
            recipients = ["ops@example.com"]

        return cls(
            db_path=Path(_optional_str(os.getenv("GSHEETS_DB_PATH")) or "data/gsheets_reporter.db"),
            source_type=(_optional_str(os.getenv("SOURCE_TYPE")) or "csv").lower(),
            source_location=(
                _optional_str(os.getenv("SOURCE_LOCATION")) or "samples/weekly_sales.csv"
            ),
            allow_private_urls=_parse_bool(os.getenv("ALLOW_PRIVATE_URLS"), False),
            github_token=_optional_str(os.getenv("GITHUB_TOKEN")),
            http_timeout_seconds=_parse_float(os.getenv("HTTP_TIMEOUT_SECONDS"), 15.0),
            google_service_account_file=Path(sa_file_raw) if sa_file_raw else None,
            google_service_account_json=_optional_str(os.getenv("GOOGLE_SERVICE_ACCOUNT_JSON")),
            spreadsheet_id=_optional_str(os.getenv("GOOGLE_SPREADSHEET_ID")),
            spreadsheet_name=_optional_str(os.getenv("GOOGLE_SPREADSHEET_NAME"))
            or "Weekly KPI Report",
            dry_run_output_dir=Path(_optional_str(os.getenv("DRY_RUN_OUTPUT_DIR")) or "output"),
            smtp_host=_optional_str(os.getenv("SMTP_HOST")),
            smtp_port=_parse_int(os.getenv("SMTP_PORT"), 587),
            smtp_username=_optional_str(os.getenv("SMTP_USERNAME")),
            smtp_password=_optional_str(os.getenv("SMTP_PASSWORD")),
            smtp_use_tls=_parse_bool(os.getenv("SMTP_USE_TLS"), True),
            email_from=_optional_str(os.getenv("EMAIL_FROM")) or "reports@example.com",
            email_recipients=recipients,
            cron_schedule=_optional_str(os.getenv("REPORT_CRON")) or "0 9 * * 1",
            max_top_rows=_parse_int(os.getenv("MAX_TOP_ROWS"), 15),
        )
