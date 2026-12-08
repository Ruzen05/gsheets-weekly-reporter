"""Weekly HTML + plain-text email digest builder, SMTP sender, and `.eml` preview exporter."""

from __future__ import annotations

import asyncio
import html
import smtplib
from collections.abc import Callable
from email.message import EmailMessage
from pathlib import Path
from typing import Any

from gsheets_reporter.models import EmailDeliveryResult, KpiDelta, WeeklySummary


def _format_kpi_value(value: float, unit: str) -> str:
    if unit == "currency":
        return f"${value:,.2f}"
    if unit == "percent":
        return f"{value:.2f}%"
    return f"{int(round(value)):,}"


def _delta_badge(delta: KpiDelta) -> tuple[str, str]:
    if delta.delta_pct is None:
        return "N/A WoW", "#64748b"
    if delta.delta_pct > 0:
        return f"+{delta.delta_pct:.2f}% WoW", "#16a34a"
    if delta.delta_pct < 0:
        return f"{delta.delta_pct:.2f}% WoW", "#dc2626"
    return "0.00% WoW", "#64748b"


def render_email_html(summary: WeeklySummary) -> str:
    """Render an XSS-escaped dark-slate weekly KPI digest HTML document."""
    esc = lambda value: html.escape(str(value), quote=True)  # noqa: E731

    card_style = (
        "width:20%; padding:12px; background:#1e293b; border:1px solid #334155; "
        "border-radius:8px; vertical-align:top;"
    )
    label_style = "font-size:11px; text-transform:uppercase; letter-spacing:0.06em; color:#94a3b8;"
    val_style = "font-size:20px; font-weight:700; color:#f8fafc; margin:6px 0;"

    kpi_cards_html = []
    for delta in summary.deltas:
        badge_text, badge_color = _delta_badge(delta)
        val_str = _format_kpi_value(delta.current, delta.unit)
        kpi_cards_html.append(
            f"""
            <td style="{card_style}">
              <div style="{label_style}">{esc(delta.label)}</div>
              <div style="{val_style}">{esc(val_str)}</div>
              <div style="font-size:12px; font-weight:600; color:{badge_color};">
                {esc(badge_text)}
              </div>
            </td>
            """
        )

    cell_l = "padding:10px 12px; border-bottom:1px solid #334155; color:#f8fafc;"
    cell_r = "padding:10px 12px; border-bottom:1px solid #334155; color:#e2e8f0; text-align:right;"
    share_r = "padding:10px 12px; border-bottom:1px solid #334155; color:#38bdf8; text-align:right;"

    category_rows_html = []
    for item in summary.category_breakdown:
        category_rows_html.append(
            f"""
            <tr>
              <td style="{cell_l}">{esc(item.category)}</td>
              <td style="{cell_r}">${item.revenue:,.2f}</td>
              <td style="{cell_r}">{item.orders:,}</td>
              <td style="{cell_r}">{item.active_users:,}</td>
              <td style="{share_r}">{item.share_pct:.2f}%</td>
            </tr>
            """
        )

    top_l = "padding:8px 12px; border-bottom:1px solid #334155; color:#cbd5e1;"
    top_cat = "padding:8px 12px; border-bottom:1px solid #334155; color:#f8fafc;"
    top_rev = "padding:8px 12px; border-bottom:1px solid #334155; color:#f8fafc; text-align:right;"
    top_r = "padding:8px 12px; border-bottom:1px solid #334155; color:#cbd5e1; text-align:right;"

    top_rows_html = []
    for row in summary.top_rows[:10]:
        top_rows_html.append(
            f"""
            <tr>
              <td style="{top_l}">{esc(row.date)}</td>
              <td style="{top_cat}">{esc(row.category)}</td>
              <td style="{top_l}">{esc(row.region)}</td>
              <td style="{top_rev}">${row.revenue:,.2f}</td>
              <td style="{top_r}">{row.orders:,}</td>
              <td style="{top_r}">{row.conversion_rate:.2f}%</td>
            </tr>
            """
        )

    body_style = (
        "margin:0; padding:24px; background:#0f172a; "
        "font-family:-apple-system,BlinkMacSystemFont,'Segoe UI',Roboto,sans-serif; color:#e2e8f0;"
    )
    wrap_style = (
        "max-width:760px; margin:0 auto; background:#0f172a; "
        "border:1px solid #1e293b; border-radius:12px; padding:28px;"
    )
    kicker_style = "font-size:12px; text-transform:uppercase; letter-spacing:0.08em; color:#38bdf8;"
    cards_table_style = (
        "width:100%; border-collapse:separate; border-spacing:8px 0; margin:0 -8px 24px;"
    )
    cat_table_style = (
        "width:100%; border-collapse:collapse; background:#1e293b; "
        "border-radius:8px; overflow:hidden; margin-bottom:24px; font-size:13px;"
    )
    top_table_style = (
        "width:100%; border-collapse:collapse; background:#1e293b; "
        "border-radius:8px; overflow:hidden; font-size:13px;"
    )

    prev_week_label = esc(summary.previous_week_key or "None (Baseline)")
    return f"""<!DOCTYPE html>
<html lang="en">
<head>
  <meta charset="utf-8" />
  <title>Weekly KPI Report - {esc(summary.week_key)}</title>
</head>
<body style="{body_style}">
  <div style="{wrap_style}">
    <div style="border-bottom:1px solid #1e293b; padding-bottom:16px; margin-bottom:20px;">
      <div style="{kicker_style}">Weekly Automated KPI Digest</div>
      <h1 style="margin:6px 0 4px; font-size:24px; color:#f8fafc;">
        Week {esc(summary.week_key)}
      </h1>
      <p style="margin:0; font-size:13px; color:#94a3b8;">
        Source: <strong style="color:#e2e8f0;">{esc(summary.source_type)}</strong>
        ({esc(summary.source_location)}) &bull;
        Compared vs: <strong style="color:#e2e8f0;">{prev_week_label}</strong> &bull;
        Rows synced: <strong style="color:#e2e8f0;">{summary.total_rows}</strong>
      </p>
    </div>

    <table role="presentation" style="{cards_table_style}">
      <tr>
        {"".join(kpi_cards_html)}
      </tr>
    </table>

    <h2 style="font-size:16px; color:#f8fafc; margin:0 0 10px;">Category Breakdown</h2>
    <table style="{cat_table_style}">
      <thead>
        <tr style="background:#334155; color:#f8fafc; text-align:left;">
          <th style="padding:10px 12px;">Category</th>
          <th style="padding:10px 12px; text-align:right;">Revenue</th>
          <th style="padding:10px 12px; text-align:right;">Orders</th>
          <th style="padding:10px 12px; text-align:right;">Active Users</th>
          <th style="padding:10px 12px; text-align:right;">Share</th>
        </tr>
      </thead>
      <tbody>
        {"".join(category_rows_html)}
      </tbody>
    </table>

    <h2 style="font-size:16px; color:#f8fafc; margin:0 0 10px;">Top Performing Rows</h2>
    <table style="{top_table_style}">
      <thead>
        <tr style="background:#334155; color:#f8fafc; text-align:left;">
          <th style="padding:8px 12px;">Date</th>
          <th style="padding:8px 12px;">Category</th>
          <th style="padding:8px 12px;">Region</th>
          <th style="padding:8px 12px; text-align:right;">Revenue</th>
          <th style="padding:8px 12px; text-align:right;">Orders</th>
          <th style="padding:8px 12px; text-align:right;">CVR</th>
        </tr>
      </thead>
      <tbody>
        {"".join(top_rows_html)}
      </tbody>
    </table>

    <p style="margin:20px 0 0; font-size:11px; color:#64748b;">
      Generated at {esc(summary.generated_at)} by gsheets-weekly-reporter.
    </p>
  </div>
</body>
</html>
"""


def render_email_text(summary: WeeklySummary) -> str:
    """Render plain-text digest body for email clients without HTML support."""
    lines = [
        f"Weekly KPI Digest - {summary.week_key}",
        f"Source: {summary.source_type} ({summary.source_location})",
        f"Compared vs: {summary.previous_week_key or 'N/A'}",
        f"Rows Synced: {summary.total_rows}",
        "",
        "KPI Summary:",
    ]
    for delta in summary.deltas:
        val_str = _format_kpi_value(delta.current, delta.unit)
        delta_str = f"{delta.delta_pct:+.2f}% WoW" if delta.delta_pct is not None else "N/A WoW"
        lines.append(f"  - {delta.label}: {val_str} ({delta_str})")

    lines.append("")
    lines.append("Category Breakdown:")
    for item in summary.category_breakdown:
        lines.append(
            f"  - {item.category}: ${item.revenue:,.2f} | {item.orders} orders | "
            f"{item.active_users} users | {item.share_pct:.2f}%"
        )

    lines.append("")
    lines.append("Top Rows:")
    for row in summary.top_rows[:10]:
        lines.append(
            f"  - {row.date} | {row.category} ({row.region}): "
            f"${row.revenue:,.2f}, {row.orders} orders, {row.conversion_rate:.2f}% CVR"
        )
    return "\n".join(lines)


def build_email_message(
    summary: WeeklySummary,
    sender: str,
    recipients: list[str],
) -> EmailMessage:
    """Construct a multipart `EmailMessage` with plain-text and escaped HTML parts."""
    msg = EmailMessage()
    msg["Subject"] = f"[Weekly KPI Report] {summary.week_key} — ${summary.total_revenue:,.2f}"
    msg["From"] = sender
    msg["To"] = ", ".join(recipients)
    msg.set_content(render_email_text(summary))
    msg.add_alternative(render_email_html(summary), subtype="html")
    return msg


class MailerService:
    """Delivers weekly KPI digests via SMTP or exports `.eml` previews in dry-run mode."""

    def __init__(
        self,
        *,
        sender: str,
        recipients: list[str],
        smtp_host: str | None = None,
        smtp_port: int = 587,
        smtp_username: str | None = None,
        smtp_password: str | None = None,
        smtp_use_tls: bool = True,
        smtp_factory: Callable[[str, int], Any] | None = None,
    ) -> None:
        self.sender = sender
        self.recipients = recipients
        self.smtp_host = smtp_host
        self.smtp_port = smtp_port
        self.smtp_username = smtp_username
        self.smtp_password = smtp_password
        self.smtp_use_tls = smtp_use_tls
        self._smtp_factory = smtp_factory or smtplib.SMTP

    def _deliver_blocking(
        self,
        summary: WeeklySummary,
        *,
        dry_run: bool,
        eml_output_dir: Path,
    ) -> EmailDeliveryResult:
        message = build_email_message(summary, self.sender, self.recipients)
        subject = str(message["Subject"])

        if dry_run or not self.smtp_host:
            eml_output_dir.mkdir(parents=True, exist_ok=True)
            eml_path = eml_output_dir / f"weekly_digest_{summary.week_key}.eml"
            eml_path.write_bytes(bytes(message))
            return EmailDeliveryResult(
                mode="eml",
                recipients=list(self.recipients),
                subject=subject,
                eml_path=eml_path,
            )

        with self._smtp_factory(self.smtp_host, self.smtp_port) as server:
            if self.smtp_use_tls:
                server.starttls()
            if self.smtp_username and self.smtp_password:
                server.login(self.smtp_username, self.smtp_password)
            server.send_message(message)

        return EmailDeliveryResult(
            mode="smtp",
            recipients=list(self.recipients),
            subject=subject,
            eml_path=None,
        )

    async def deliver(
        self,
        summary: WeeklySummary,
        *,
        dry_run: bool = False,
        eml_output_dir: Path = Path("output"),
    ) -> EmailDeliveryResult:
        """Send email via SMTP or write a `.eml` preview file in a worker thread."""
        return await asyncio.to_thread(
            self._deliver_blocking,
            summary,
            dry_run=dry_run,
            eml_output_dir=eml_output_dir,
        )
