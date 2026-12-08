"""Tests for async SQLite migrations/locking, pipeline idempotency, daemon, and Typer CLI."""

from __future__ import annotations

import asyncio
from datetime import UTC, datetime
from pathlib import Path

from typer.testing import CliRunner

from gsheets_reporter.cli import app
from gsheets_reporter.config import Settings
from gsheets_reporter.db import Database
from gsheets_reporter.models import RunStatus
from gsheets_reporter.services.pipeline import ReporterPipeline

SAMPLE_CSV = Path(__file__).resolve().parents[1] / "samples" / "weekly_sales.csv"


async def test_database_wal_migrations_and_concurrent_writes(tmp_path: Path) -> None:
    db_path = tmp_path / "reporter.db"
    async with Database(db_path) as db:
        conn = db._require_conn()
        wal_row = await (await conn.execute("PRAGMA journal_mode;")).fetchone()
        fk_row = await (await conn.execute("PRAGMA foreign_keys;")).fetchone()
        assert str(wal_row[0]).lower() == "wal"
        assert int(fk_row[0]) == 1

        mig_rows = await (await conn.execute("SELECT version FROM schema_migrations")).fetchall()
        assert [r["version"] for r in mig_rows] == ["001_initial.sql"]

        # Concurrent serialized writes across distinct week keys must succeed cleanly.
        await asyncio.gather(
            *[
                db.record_run(
                    week_key=f"2026-W{40 + idx}",
                    source_type="csv",
                    rows_synced=5 + idx,
                    sheet_target="local.xlsx",
                    email_recipients=["ops@example.com"],
                    status="dry_run",
                    summary_json="{}",
                )
                for idx in range(5)
            ]
        )

        runs = await db.list_runs(limit=10)
        assert len(runs) == 5


async def test_pipeline_dry_run_idempotency_and_force(tmp_path: Path) -> None:
    settings = Settings(
        db_path=tmp_path / "runs.db",
        source_type="csv",
        source_location=str(SAMPLE_CSV),
        dry_run_output_dir=tmp_path / "out",
        email_recipients=["ops@example.com"],
    )
    pipeline = ReporterPipeline(settings)

    first = await pipeline.run_once(dry_run=True)
    assert first.status == RunStatus.DRY_RUN
    assert first.week_key == "2026-W49"
    assert first.sheet_result is not None
    assert Path(first.sheet_result.target).exists()
    assert first.email_result is not None and first.email_result.eml_path is not None
    assert first.email_result.eml_path.exists()

    second = await pipeline.run_once(dry_run=True)
    assert second.status == RunStatus.SKIPPED
    assert second.skipped_reason is not None

    forced = await pipeline.run_once(dry_run=True, force=True)
    assert forced.status == RunStatus.DRY_RUN


async def test_pipeline_daemon_croniter_loop(tmp_path: Path) -> None:
    settings = Settings(
        db_path=tmp_path / "daemon.db",
        source_type="csv",
        source_location=str(SAMPLE_CSV),
        dry_run_output_dir=tmp_path / "out",
        cron_schedule="0 9 * * 1",
    )
    pipeline = ReporterPipeline(settings)
    recorded_delays: list[float] = []

    async def fake_sleep(seconds: float) -> None:
        recorded_delays.append(seconds)

    fixed_now = datetime(2026, 12, 7, 8, 59, 0, tzinfo=UTC)  # Monday 08:59 UTC

    results = await pipeline.run_daemon(
        dry_run=True,
        force=True,
        max_runs=2,
        sleep_fn=fake_sleep,
        now_fn=lambda: fixed_now,
    )
    assert len(results) == 2
    assert recorded_delays == [60.0, 60.0]
    assert all(r.status == RunStatus.DRY_RUN for r in results)


def test_cli_run_now_history_and_preview_email(tmp_path: Path, monkeypatch) -> None:
    db_path = tmp_path / "cli.db"
    out_dir = tmp_path / "cli_out"
    monkeypatch.setenv("GSHEETS_DB_PATH", str(db_path))
    monkeypatch.setenv("DRY_RUN_OUTPUT_DIR", str(out_dir))
    monkeypatch.setenv("SMTP_HOST", "")

    runner = CliRunner()

    help_res = runner.invoke(app, ["--help"])
    assert help_res.exit_code == 0
    assert "run-now" in help_res.stdout
    assert "preview-email" in help_res.stdout

    run1 = runner.invoke(app, ["run-now", "--source", str(SAMPLE_CSV), "--dry-run"])
    assert run1.exit_code == 0, run1.stdout
    assert "2026-W49" in run1.stdout
    assert "Run Complete" in run1.stdout

    run2 = runner.invoke(app, ["run-now", "--source", str(SAMPLE_CSV), "--dry-run"])
    assert run2.exit_code == 0, run2.stdout
    assert "Skipped" in run2.stdout

    run3 = runner.invoke(app, ["run-now", "--source", str(SAMPLE_CSV), "--dry-run", "--force"])
    assert run3.exit_code == 0, run3.stdout
    assert "Run Complete" in run3.stdout

    hist = runner.invoke(app, ["history"])
    assert hist.exit_code == 0, hist.stdout
    assert "2026-W49" in hist.stdout

    preview = runner.invoke(
        app,
        ["preview-email", "--source", str(SAMPLE_CSV), "--week", "2026-W48"],
    )
    assert preview.exit_code == 0, preview.stdout
    assert (out_dir / "preview_2026-W48.html").exists()
    assert (out_dir / "preview_2026-W48.eml").exists()
