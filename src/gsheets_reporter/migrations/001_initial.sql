CREATE TABLE IF NOT EXISTS schema_migrations (
    version TEXT PRIMARY KEY,
    applied_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS report_runs (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    week_key TEXT NOT NULL UNIQUE,
    source_type TEXT NOT NULL,
    rows_synced INTEGER NOT NULL,
    sheet_target TEXT NOT NULL,
    email_recipients TEXT NOT NULL,
    status TEXT NOT NULL,
    summary_json TEXT NOT NULL,
    ran_at TEXT NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_report_runs_ran_at ON report_runs (ran_at DESC);
