# gsheets-weekly-reporter

[![Python 3.11+](https://img.shields.io/badge/python-3.11%2B-blue.svg)](https://www.python.org/downloads/)
[![Code style: Ruff](https://img.shields.io/endpoint?url=https://raw.githubusercontent.com/astral-sh/ruff/main/assets/badge/v2.json)](https://github.com/astral-sh/ruff)
[![License: MIT](https://img.shields.io/badge/License-MIT-green.svg)](LICENSE)
[![CI](https://img.shields.io/badge/CI-GitHub%20Actions-2088FF.svg)](.github/workflows/ci.yml)

Automated weekly KPI reporter that collects sales, operations, or engineering metrics from **CSV files**, **SSRF-safe HTTP JSON endpoints**, or **GitHub repositories**, computes **week-over-week (WoW) deltas**, idempotently syncs **Google Sheets** (or local `.xlsx` workbooks in `--dry-run` mode), sends a dark-themed **HTML weekly email digest** (or `.eml` preview), and records every run in **async SQLite** (`WAL` mode + `week_key` idempotency guard).

---

## Architecture

```mermaid
flowchart LR
    subgraph Sources["Data Sources"]
        CSV["CSV Files"]
        HTTP["SSRF-Safe HTTP JSON"]
        GH["GitHub Repo API"]
    end

    AGG["KPI Aggregator<br/>(Weekly Totals + WoW % Deltas)"]
    GS["Google Sheets Backend<br/>(gspread / Local .xlsx)"]
    MAIL["Weekly Email Digest<br/>(XSS-Escaped HTML + SMTP / .eml)"]
    DB[("SQLite History<br/>(WAL + week_key guard)")]

    CSV --> AGG
    HTTP --> AGG
    GH --> AGG
    AGG --> GS
    AGG --> MAIL
    GS --> DB
    MAIL --> DB
```

---

## Features

- **Multi-Source Metric Ingestion**:
  - **CSV** (`samples/weekly_sales.csv` included for instant local runs).
  - **SSRF-Safe HTTP JSON** (`httpx.AsyncClient` blocking `localhost`, `.internal`/`.local`, private IPv4/IPv6 ranges, and cloud metadata `169.254.169.254` across redirects unless `ALLOW_PRIVATE_URLS=true`).
  - **GitHub Repository Metrics** (commits, issues, pull requests, unique contributors, and resolution rate grouped by ISO week).
- **Weekly KPI Aggregation & WoW % Deltas**: Computes Total Revenue, Total Orders, Average Order Value (AOV), Active Users, Avg Conversion Rate, category revenue share, and top performing rows.
- **Dual Spreadsheet Backends**:
  - `GSpreadSheetsBackend`: Idempotently updates and formats `Weekly Summary` and `Raw Metrics` worksheets via Google Service Account credentials.
  - `LocalWorkbookBackend`: Writes identical styled `Weekly Summary` and `Raw Metrics` tabs to a local `.xlsx` workbook via `openpyxl` during `--dry-run`.
- **XSS-Escaped HTML + Plain-Text Digest**: Renders a responsive dark-slate HTML email (`EmailMessage`) and sends via `smtplib` (`STARTTLS` + auth) or exports a `.eml` preview file.
- **Idempotent Async SQLite Run History**: Uses `aiosqlite` with `PRAGMA journal_mode=WAL`, `PRAGMA foreign_keys=ON`, SQL migrations (`schema_migrations`), serialized write locking, and a `UNIQUE(week_key)` (`YYYY-Www`) guard.
- **Cron Daemon Mode**: Built-in `croniter` scheduler (`sheets-report daemon`) for unattended weekly execution.

---

## Quickstart

### 1. Install with `uv`

```bash
uv sync --all-groups
```

### 2. Run immediately with the bundled sample dataset (no credentials required)

```bash
uv run sheets-report run-now --source samples/weekly_sales.csv --dry-run
```

This writes:
- `output/weekly_report_2026-W49.xlsx` (`Weekly Summary` and `Raw Metrics` tabs)
- `output/weekly_digest_2026-W49.eml` (multipart HTML + plain-text email preview)
- `data/gsheets_reporter.db` (SQLite run history entry for `2026-W49`)

Check recorded runs:

```bash
uv run sheets-report history
```

Re-running the same week without `--force` triggers the idempotent `week_key` guard and skips duplicate sync/email delivery. Pass `--force` to override:

```bash
uv run sheets-report run-now --source samples/weekly_sales.csv --dry-run --force
```

You can also run the package as a module:

```bash
uv run python -m gsheets_reporter --help
```

---

## Google Cloud Service Account Setup

1. Open the [Google Cloud Console](https://console.cloud.google.com/) and create or select a project.
2. Enable both **Google Sheets API** and **Google Drive API**.
3. Go to **IAM & Admin -> Service Accounts -> Create Service Account**, assign a name (e.g., `weekly-kpi-reporter`), and create a **JSON key**.
4. Save the downloaded JSON file securely (never commit it to git) and set either:
   - `GOOGLE_SERVICE_ACCOUNT_FILE=/path/to/service-account.json`, or
   - `GOOGLE_SERVICE_ACCOUNT_JSON='{"type":"service_account",...}'`
5. Create a Google Sheet in Google Drive, copy its **Spreadsheet ID** from the URL (`https://docs.google.com/spreadsheets/d/<SPREADSHEET_ID>/edit`), and share the sheet with the service account's `client_email` as **Editor**.
6. Configure `.env` from `.env.example`:

```bash
cp .env.example .env
```

---

## CLI Reference

| Command | Description | Key Options |
| --- | --- | --- |
| `sheets-report run-now` | Collect metrics, compute WoW KPIs, sync Sheets, send email, and record run | `--source`, `--source-type`, `--week`, `--dry-run`, `--force` |
| `sheets-report history` | Display recent runs from SQLite `report_runs` | `--limit` |
| `sheets-report preview-email` | Export local `.html` and `.eml` digest previews without syncing | `--source`, `--source-type`, `--week`, `--out` |
| `sheets-report daemon` | Start the `croniter` weekly scheduler loop | `--cron`, `--source`, `--source-type`, `--dry-run`, `--max-runs` |

---

## Environment Variables

| Variable | Default | Description |
| --- | --- | --- |
| `SOURCE_TYPE` | `csv` | Default source type (`csv`, `http`, `github`) |
| `SOURCE_LOCATION` | `samples/weekly_sales.csv` | Path, URL, or `owner/repo` |
| `ALLOW_PRIVATE_URLS` | `false` | Allow private/loopback/metadata IPs for HTTP sources |
| `GITHUB_TOKEN` | _(unset)_ | Optional GitHub PAT for higher rate limits / private repos |
| `GSHEETS_DB_PATH` | `data/gsheets_reporter.db` | SQLite database file path |
| `GOOGLE_SERVICE_ACCOUNT_FILE` | _(unset)_ | Path to Google Service Account JSON key |
| `GOOGLE_SERVICE_ACCOUNT_JSON` | _(unset)_ | Inline JSON string for Google Service Account |
| `GOOGLE_SPREADSHEET_ID` | _(unset)_ | Target Google Spreadsheet ID |
| `GOOGLE_SPREADSHEET_NAME` | `Weekly KPI Report` | Fallback spreadsheet title if ID is unset |
| `DRY_RUN_OUTPUT_DIR` | `output` | Directory for `.xlsx`, `.eml`, and `.html` dry-run exports |
| `SMTP_HOST` / `SMTP_PORT` | _(unset)_ / `587` | SMTP server host and port |
| `SMTP_USERNAME` / `SMTP_PASSWORD` | _(unset)_ | Optional SMTP authentication credentials |
| `SMTP_USE_TLS` | `true` | Enable `STARTTLS` before sending |
| `EMAIL_FROM` | `reports@example.com` | Sender address |
| `EMAIL_RECIPIENTS` | `ops@example.com` | Comma-separated list of recipient email addresses |
| `REPORT_CRON` | `0 9 * * 1` | Cron schedule for `daemon` (default: Mondays 09:00 UTC) |

---

## Docker

Build and run a dry-run container:

```bash
docker build -t gsheets-weekly-reporter .
docker run --rm -v "$(pwd)/output:/app/output" -v "$(pwd)/data:/app/data" gsheets-weekly-reporter
```

Run in daemon mode with environment file:

```bash
docker run --rm --env-file .env -v "$(pwd)/data:/app/data" gsheets-weekly-reporter daemon
```

---

## Development & CI

GitHub Actions (`.github/workflows/ci.yml`) runs Ruff lint, Ruff format checks, and `pytest` across Python **3.11** and **3.12**:

```bash
uv run ruff check .
uv run ruff format --check .
uv run pytest -v
```

---

## License

MIT License — see [LICENSE](LICENSE).
