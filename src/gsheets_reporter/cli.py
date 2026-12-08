"""Typer + Rich CLI for gsheets-weekly-reporter."""

from __future__ import annotations

import asyncio
from pathlib import Path
from typing import Annotated

import typer
from rich.console import Console
from rich.panel import Panel
from rich.table import Table

from gsheets_reporter.config import Settings
from gsheets_reporter.db import Database
from gsheets_reporter.models import RunStatus, SourceType, WeeklySummary
from gsheets_reporter.services.mailer import build_email_message, render_email_html
from gsheets_reporter.services.pipeline import PipelineResult, ReporterPipeline
from gsheets_reporter.services.sources import SourceError

app = typer.Typer(
    name="sheets-report",
    help="Automated weekly KPI reporter for Google Sheets, HTML email digests, and SQLite.",
    no_args_is_help=True,
    rich_markup_mode="rich",
)
console = Console()


def _render_kpi_table(summary: WeeklySummary) -> Table:
    table = Table(
        title=f"Weekly KPIs — {summary.week_key}", show_header=True, header_style="bold cyan"
    )
    table.add_column("Metric", style="bold")
    table.add_column("Current", justify="right")
    table.add_column("Previous", justify="right")
    table.add_column("WoW Delta", justify="right")

    for delta in summary.deltas:
        if delta.unit == "currency":
            cur = f"${delta.current:,.2f}"
            prev = f"${delta.previous:,.2f}" if delta.previous is not None else "N/A"
        elif delta.unit == "percent":
            cur = f"{delta.current:.2f}%"
            prev = f"{delta.previous:.2f}%" if delta.previous is not None else "N/A"
        else:
            cur = f"{int(round(delta.current)):,}"
            prev = f"{int(round(delta.previous)):,}" if delta.previous is not None else "N/A"

        if delta.delta_pct is None:
            wow = "[dim]N/A[/dim]"
        elif delta.delta_pct > 0:
            wow = f"[green]+{delta.delta_pct:.2f}%[/green]"
        elif delta.delta_pct < 0:
            wow = f"[red]{delta.delta_pct:.2f}%[/red]"
        else:
            wow = "0.00%"

        table.add_row(delta.label, cur, prev, wow)
    return table


def _print_pipeline_result(result: PipelineResult) -> None:
    console.print(_render_kpi_table(result.summary))

    if result.status == RunStatus.SKIPPED:
        console.print(
            Panel(
                result.skipped_reason or f"Week {result.week_key} skipped.",
                title="Skipped (Idempotent Guard)",
                border_style="yellow",
            )
        )
        return

    lines = [
        f"[bold]Status:[/bold] {result.status.value}",
        f"[bold]Week:[/bold] {result.week_key}",
        f"[bold]Rows Synced:[/bold] {result.summary.total_rows}",
    ]
    if result.sheet_result is not None:
        sheet_info = f"{result.sheet_result.backend} -> {result.sheet_result.target}"
        lines.append(f"[bold]Sheet Backend:[/bold] {sheet_info}")
    if result.email_result is not None:
        email_dest = (
            str(result.email_result.eml_path)
            if result.email_result.eml_path is not None
            else ", ".join(result.email_result.recipients)
        )
        lines.append(f"[bold]Email Digest:[/bold] {result.email_result.mode} -> {email_dest}")

    console.print(Panel("\n".join(lines), title="Run Complete", border_style="green"))


@app.command("run-now")
def run_now(
    source: Annotated[
        str | None,
        typer.Option(
            "--source",
            "-s",
            help="CSV path, HTTP(S) JSON URL, or GitHub owner/repo.",
        ),
    ] = None,
    source_type: Annotated[
        SourceType | None,
        typer.Option(
            "--source-type",
            "-t",
            help="Explicit source type (auto-detected when omitted).",
        ),
    ] = None,
    week: Annotated[
        str | None,
        typer.Option(
            "--week",
            "-w",
            help="Specific ISO week key to report (e.g. 2026-W49). Defaults to latest week.",
        ),
    ] = None,
    dry_run: Annotated[
        bool,
        typer.Option(
            "--dry-run",
            help="Write local .xlsx workbook and .eml digest instead of Google Sheets/SMTP.",
        ),
    ] = False,
    force: Annotated[
        bool,
        typer.Option(
            "--force",
            help="Re-run even if the target week_key is already recorded in SQLite.",
        ),
    ] = False,
) -> None:
    """Collect metrics, compute WoW KPIs, sync sheets, send digest, and log to SQLite."""
    settings = Settings.from_env()
    pipeline = ReporterPipeline(settings)
    try:
        result = asyncio.run(
            pipeline.run_once(
                source=source,
                source_type=source_type,
                target_week=week,
                dry_run=dry_run,
                force=force,
            )
        )
    except (SourceError, ValueError, RuntimeError) as exc:
        console.print(f"[red]Error:[/red] {exc}")
        raise typer.Exit(code=1) from exc

    _print_pipeline_result(result)


@app.command("history")
def history(
    limit: Annotated[
        int,
        typer.Option("--limit", "-n", min=1, max=200, help="Maximum runs to display."),
    ] = 20,
) -> None:
    """Display recent report runs recorded in SQLite."""
    settings = Settings.from_env()

    async def _fetch() -> list:
        async with Database(settings.db_path) as db:
            return await db.list_runs(limit=limit)

    runs = asyncio.run(_fetch())
    if not runs:
        console.print("[yellow]No report runs recorded yet.[/yellow]")
        return

    table = Table(title="Report Run History", header_style="bold cyan")
    table.add_column("ID", justify="right")
    table.add_column("Week", style="bold")
    table.add_column("Source")
    table.add_column("Rows", justify="right")
    table.add_column("Status")
    table.add_column("Target")
    table.add_column("Ran At")

    for run in runs:
        status_color = "green" if run.status == RunStatus.SUCCESS.value else "cyan"
        table.add_row(
            str(run.id),
            run.week_key,
            run.source_type,
            str(run.rows_synced),
            f"[{status_color}]{run.status}[/{status_color}]",
            run.sheet_target,
            run.ran_at,
        )
    console.print(table)


@app.command("daemon")
def daemon(
    cron: Annotated[
        str | None,
        typer.Option(
            "--cron",
            help="Cron expression controlling schedule (defaults to REPORT_CRON).",
        ),
    ] = None,
    source: Annotated[
        str | None,
        typer.Option("--source", "-s", help="Override source location."),
    ] = None,
    source_type: Annotated[
        SourceType | None,
        typer.Option(
            "--source-type",
            "-t",
            help="Override source type.",
        ),
    ] = None,
    dry_run: Annotated[
        bool,
        typer.Option("--dry-run", help="Run scheduler iterations in dry-run mode."),
    ] = False,
    max_runs: Annotated[
        int | None,
        typer.Option(
            "--max-runs",
            min=1,
            help="Stop after N scheduled executions (useful for verification).",
        ),
    ] = None,
) -> None:
    """Start the `croniter`-driven weekly reporting daemon."""
    settings = Settings.from_env()
    schedule = cron or settings.cron_schedule
    pipeline = ReporterPipeline(settings)

    console.print(
        Panel(
            f"Cron schedule: [bold]{schedule}[/bold]\nDry-run: [bold]{dry_run}[/bold]",
            title="Starting Weekly Reporter Daemon",
            border_style="cyan",
        )
    )

    async def _on_run(res: PipelineResult) -> None:
        _print_pipeline_result(res)

    try:
        asyncio.run(
            pipeline.run_daemon(
                cron_expr=schedule,
                source=source,
                source_type=source_type,
                dry_run=dry_run,
                max_runs=max_runs,
                on_run=_on_run,
            )
        )
    except KeyboardInterrupt:
        console.print("[yellow]Daemon stopped by user.[/yellow]")
    except (SourceError, ValueError, RuntimeError) as exc:
        console.print(f"[red]Daemon error:[/red] {exc}")
        raise typer.Exit(code=1) from exc


@app.command("preview-email")
def preview_email(
    source: Annotated[
        str | None,
        typer.Option("--source", "-s", help="Metric source location."),
    ] = None,
    source_type: Annotated[
        SourceType | None,
        typer.Option(
            "--source-type",
            "-t",
            help="Explicit source type.",
        ),
    ] = None,
    week: Annotated[
        str | None,
        typer.Option("--week", "-w", help="Target ISO week (YYYY-Www)."),
    ] = None,
    out: Annotated[
        Path | None,
        typer.Option(
            "--out",
            "-o",
            help="Output path (.html or .eml). Defaults to output/preview_<week>.html & .eml.",
        ),
    ] = None,
) -> None:
    """Render and export a local HTML + `.eml` preview of the weekly digest email."""
    settings = Settings.from_env()
    pipeline = ReporterPipeline(settings)

    try:
        _, summary, _ = asyncio.run(
            pipeline.collect_summary(
                source=source,
                source_type=source_type,
                target_week=week,
            )
        )
    except (SourceError, ValueError) as exc:
        console.print(f"[red]Error:[/red] {exc}")
        raise typer.Exit(code=1) from exc

    html_body = render_email_html(summary)
    message = build_email_message(summary, settings.email_from, settings.email_recipients)

    if out is not None:
        out.parent.mkdir(parents=True, exist_ok=True)
        if out.suffix.lower() == ".eml":
            out.write_bytes(bytes(message))
        else:
            out.write_text(html_body, encoding="utf-8")
        written_paths = [str(out)]
    else:
        settings.dry_run_output_dir.mkdir(parents=True, exist_ok=True)
        html_path = settings.dry_run_output_dir / f"preview_{summary.week_key}.html"
        eml_path = settings.dry_run_output_dir / f"preview_{summary.week_key}.eml"
        html_path.write_text(html_body, encoding="utf-8")
        eml_path.write_bytes(bytes(message))
        written_paths = [str(html_path), str(eml_path)]

    console.print(_render_kpi_table(summary))
    console.print(
        Panel(
            "\n".join(f"[green]Wrote:[/green] {p}" for p in written_paths),
            title="Email Preview Exported",
            border_style="cyan",
        )
    )
