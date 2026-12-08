# Changelog

All notable changes to this project will be documented in this file.

## [0.1.0] - 2026-12-08

### Added
- Initial release of `gsheets-weekly-reporter`.
- Metric collectors for local CSV files, SSRF-protected HTTP JSON endpoints, and GitHub repositories.
- Weekly KPI aggregator with week-over-week (WoW) percentage deltas and category revenue share breakdowns.
- Idempotent `GSpreadSheetsBackend` (`Weekly Summary` and `Raw Metrics` tabs) and `LocalWorkbookBackend` (`.xlsx`) for credential-free dry runs.
- XSS-escaped dark HTML + plain-text `EmailMessage` digest builder with SMTP delivery and `.eml` preview export.
- Async SQLite (`WAL` mode, `schema_migrations`, serialized write lock) run history and `week_key` idempotency guard.
- Typer + Rich CLI (`run-now`, `history`, `daemon`, `preview-email`) and `croniter` scheduler loop.
- GitHub Actions CI workflow (Python 3.11 & 3.12), Dockerfile, and sample multi-week CSV dataset.
