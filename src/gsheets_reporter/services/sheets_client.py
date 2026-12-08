"""Google Sheets (`gspread`) and local `.xlsx` (`openpyxl`) synchronization backends."""

from __future__ import annotations

import asyncio
import json
from pathlib import Path
from typing import Any, Protocol

import gspread
from google.oauth2.service_account import Credentials
from openpyxl import Workbook
from openpyxl.styles import Alignment, Font, PatternFill
from openpyxl.utils import get_column_letter

from gsheets_reporter.models import MetricRecord, SheetSyncResult, WeeklySummary

SUMMARY_SHEET_NAME = "Weekly Summary"
RAW_SHEET_NAME = "Raw Metrics"

GOOGLE_SCOPES = (
    "https://www.googleapis.com/auth/spreadsheets",
    "https://www.googleapis.com/auth/drive",
)


class SheetSyncError(RuntimeError):
    """Raised when spreadsheet authentication or synchronization fails."""


class SheetsBackend(Protocol):
    """Protocol implemented by spreadsheet synchronization backends."""

    async def sync(
        self, summary: WeeklySummary, raw_records: list[MetricRecord]
    ) -> SheetSyncResult:
        """Write `Weekly Summary` and `Raw Metrics` worksheets idempotently."""
        ...


def build_sheet_tables(
    summary: WeeklySummary,
    raw_records: list[MetricRecord],
) -> tuple[list[list[Any]], list[list[Any]], list[int]]:
    """Build tabular row matrices for `Weekly Summary` and `Raw Metrics` tabs.

    Returns `(summary_rows, raw_rows, summary_header_row_numbers)` where row numbers are 1-based.
    """
    summary_rows: list[list[Any]] = [
        ["Weekly KPI Report", summary.week_key, "", "", ""],
        ["Generated At", summary.generated_at, "Source Type", summary.source_type, ""],
        [
            "Source",
            summary.source_location,
            "Previous Week",
            summary.previous_week_key or "N/A",
            "",
        ],
        ["Total Rows Synced", summary.total_rows, "", "", ""],
        [],
        ["Metric", "Current Week", "Previous Week", "WoW Delta (%)", "Unit"],
    ]
    kpi_header_row = len(summary_rows)

    for delta in summary.deltas:
        summary_rows.append(
            [
                delta.label,
                round(delta.current, 2),
                round(delta.previous, 2) if delta.previous is not None else "N/A",
                f"{delta.delta_pct:+.2f}%" if delta.delta_pct is not None else "N/A",
                delta.unit,
            ]
        )

    summary_rows.append([])
    summary_rows.append(["Category", "Revenue", "Orders", "Active Users", "Revenue Share (%)"])
    category_header_row = len(summary_rows)

    for item in summary.category_breakdown:
        summary_rows.append(
            [
                item.category,
                round(item.revenue, 2),
                item.orders,
                item.active_users,
                f"{item.share_pct:.2f}%",
            ]
        )

    raw_rows: list[list[Any]] = [
        [
            "Date",
            "Week",
            "Category",
            "Region",
            "Revenue",
            "Orders",
            "Active Users",
            "Conversion Rate (%)",
        ]
    ]
    for record in sorted(raw_records, key=lambda r: (r.date, -r.revenue)):
        raw_rows.append(
            [
                record.date,
                record.week_key,
                record.category,
                record.region,
                round(record.revenue, 2),
                record.orders,
                record.active_users,
                round(record.conversion_rate, 2),
            ]
        )

    return summary_rows, raw_rows, [1, kpi_header_row, category_header_row]


class GSpreadSheetsBackend:
    """Synchronizes weekly KPI summaries and raw metrics to Google Sheets via `gspread`."""

    def __init__(
        self,
        *,
        service_account_file: Path | None = None,
        service_account_json: str | None = None,
        spreadsheet_id: str | None = None,
        spreadsheet_name: str | None = None,
        client: Any | None = None,
    ) -> None:
        self.service_account_file = service_account_file
        self.service_account_json = service_account_json
        self.spreadsheet_id = spreadsheet_id
        self.spreadsheet_name = spreadsheet_name
        self._client = client

    def _authorize_client(self) -> Any:
        if self._client is not None:
            return self._client

        if self.service_account_json:
            try:
                info = json.loads(self.service_account_json)
            except json.JSONDecodeError as exc:
                raise SheetSyncError("Invalid JSON in GOOGLE_SERVICE_ACCOUNT_JSON.") from exc
            creds = Credentials.from_service_account_info(info, scopes=GOOGLE_SCOPES)
            self._client = gspread.authorize(creds)
            return self._client

        if self.service_account_file is not None:
            if not self.service_account_file.exists():
                raise SheetSyncError(
                    f"Google service account file not found: {self.service_account_file}"
                )
            creds = Credentials.from_service_account_file(
                str(self.service_account_file),
                scopes=GOOGLE_SCOPES,
            )
            self._client = gspread.authorize(creds)
            return self._client

        raise SheetSyncError(
            "Google Sheets credentials are not configured. Set GOOGLE_SERVICE_ACCOUNT_FILE "
            "or GOOGLE_SERVICE_ACCOUNT_JSON, or run with --dry-run."
        )

    def _open_spreadsheet(self, client: Any) -> Any:
        if self.spreadsheet_id:
            return client.open_by_key(self.spreadsheet_id)
        if self.spreadsheet_name:
            return client.open(self.spreadsheet_name)
        raise SheetSyncError("Configure GOOGLE_SPREADSHEET_ID or GOOGLE_SPREADSHEET_NAME.")

    @staticmethod
    def _upsert_worksheet(
        spreadsheet: Any,
        title: str,
        rows: list[list[Any]],
        header_rows: list[int],
    ) -> None:
        row_count = max(len(rows), 20)
        col_count = max((len(r) for r in rows), default=8)
        try:
            worksheet = spreadsheet.worksheet(title)
        except gspread.WorksheetNotFound:
            worksheet = spreadsheet.add_worksheet(title=title, rows=row_count, cols=col_count)

        worksheet.clear()
        worksheet.update(rows, value_input_option="USER_ENTERED")

        header_style = {
            "backgroundColor": {"red": 0.12, "green": 0.16, "blue": 0.23},
            "textFormat": {
                "bold": True,
                "foregroundColor": {"red": 1.0, "green": 1.0, "blue": 1.0},
            },
        }
        last_col = get_column_letter(col_count)
        for row_idx in header_rows:
            worksheet.format(f"A{row_idx}:{last_col}{row_idx}", header_style)

    def _sync_blocking(
        self,
        summary: WeeklySummary,
        raw_records: list[MetricRecord],
    ) -> SheetSyncResult:
        client = self._authorize_client()
        spreadsheet = self._open_spreadsheet(client)
        summary_rows, raw_rows, summary_headers = build_sheet_tables(summary, raw_records)

        self._upsert_worksheet(spreadsheet, SUMMARY_SHEET_NAME, summary_rows, summary_headers)
        self._upsert_worksheet(spreadsheet, RAW_SHEET_NAME, raw_rows, [1])

        target = (
            self.spreadsheet_id or getattr(spreadsheet, "id", None) or self.spreadsheet_name or ""
        )
        return SheetSyncResult(
            backend="google_sheets",
            target=str(target),
            summary_rows_written=len(summary_rows),
            raw_rows_written=len(raw_rows),
            worksheets=[SUMMARY_SHEET_NAME, RAW_SHEET_NAME],
        )

    async def sync(
        self, summary: WeeklySummary, raw_records: list[MetricRecord]
    ) -> SheetSyncResult:
        """Sync summary and raw rows to Google Sheets in a worker thread."""
        return await asyncio.to_thread(self._sync_blocking, summary, raw_records)


class LocalWorkbookBackend:
    """Writes `Weekly Summary` and `Raw Metrics` tabs to a local `.xlsx` workbook."""

    def __init__(self, output_dir: Path) -> None:
        self.output_dir = output_dir

    @staticmethod
    def _populate_sheet(
        worksheet: Any,
        rows: list[list[Any]],
        header_rows: list[int],
    ) -> None:
        header_fill = PatternFill(start_color="1E293B", end_color="1E293B", fill_type="solid")
        header_font = Font(bold=True, color="FFFFFF")

        for row in rows:
            worksheet.append(row)

        max_cols = max((len(r) for r in rows), default=1)
        for row_idx in header_rows:
            for col_idx in range(1, max_cols + 1):
                cell = worksheet.cell(row=row_idx, column=col_idx)
                cell.fill = header_fill
                cell.font = header_font
                cell.alignment = Alignment(vertical="center")

        for col_idx in range(1, max_cols + 1):
            col_letter = get_column_letter(col_idx)
            max_len = 12
            for row in rows:
                if col_idx - 1 < len(row):
                    max_len = max(max_len, len(str(row[col_idx - 1])) + 3)
            worksheet.column_dimensions[col_letter].width = min(max_len, 42)

        worksheet.views.sheetView[0].showGridLines = True

    def _sync_blocking(
        self,
        summary: WeeklySummary,
        raw_records: list[MetricRecord],
    ) -> SheetSyncResult:
        self.output_dir.mkdir(parents=True, exist_ok=True)
        workbook_path = self.output_dir / f"weekly_report_{summary.week_key}.xlsx"

        summary_rows, raw_rows, summary_headers = build_sheet_tables(summary, raw_records)

        workbook = Workbook()
        summary_ws = workbook.active
        summary_ws.title = SUMMARY_SHEET_NAME
        self._populate_sheet(summary_ws, summary_rows, summary_headers)

        raw_ws = workbook.create_sheet(title=RAW_SHEET_NAME)
        self._populate_sheet(raw_ws, raw_rows, [1])

        workbook.save(workbook_path)
        return SheetSyncResult(
            backend="local_xlsx",
            target=str(workbook_path),
            summary_rows_written=len(summary_rows),
            raw_rows_written=len(raw_rows),
            worksheets=[SUMMARY_SHEET_NAME, RAW_SHEET_NAME],
        )

    async def sync(
        self, summary: WeeklySummary, raw_records: list[MetricRecord]
    ) -> SheetSyncResult:
        """Write local `.xlsx` workbook in a worker thread."""
        return await asyncio.to_thread(self._sync_blocking, summary, raw_records)
