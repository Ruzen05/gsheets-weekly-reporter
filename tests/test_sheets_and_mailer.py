"""Tests for Google Sheets (`gspread`), local `.xlsx` backend, HTML XSS escaping, and SMTP/EML."""

from __future__ import annotations

from email import policy
from email.parser import BytesParser
from pathlib import Path
from typing import Any

import gspread
from openpyxl import load_workbook

from gsheets_reporter.models import MetricRecord
from gsheets_reporter.services.mailer import (
    MailerService,
    build_email_message,
    render_email_html,
)
from gsheets_reporter.services.sheets_client import (
    RAW_SHEET_NAME,
    SUMMARY_SHEET_NAME,
    GSpreadSheetsBackend,
    LocalWorkbookBackend,
)
from gsheets_reporter.services.sources import aggregate_weekly_kpis


def _sample_summary_and_rows():
    records = [
        MetricRecord(
            date="2026-11-24",
            week_key="2026-W48",
            category="Core",
            region="NA",
            revenue=2000.0,
            orders=20,
            active_users=300,
            conversion_rate=4.0,
        ),
        MetricRecord(
            date="2026-12-01",
            week_key="2026-W49",
            category="Core",
            region="NA",
            revenue=3000.0,
            orders=25,
            active_users=450,
            conversion_rate=5.0,
        ),
        MetricRecord(
            date="2026-12-02",
            week_key="2026-W49",
            category='<script>alert("xss")</script>',
            region="EMEA&APAC",
            revenue=1000.0,
            orders=10,
            active_users=150,
            conversion_rate=4.5,
        ),
    ]
    return aggregate_weekly_kpis(
        records,
        source_type="csv",
        source_location="sales_<unsafe>.csv",
    )


class _FakeWorksheet:
    def __init__(self, title: str) -> None:
        self.title = title
        self.cleared = False
        self.updated_values: list[list[Any]] = []
        self.value_input_option: str | None = None
        self.formatted_ranges: list[str] = []

    def clear(self) -> None:
        self.cleared = True

    def update(self, values: list[list[Any]], value_input_option: str = "RAW") -> None:
        self.updated_values = values
        self.value_input_option = value_input_option

    def format(self, cell_range: str, style: dict[str, Any]) -> None:
        self.formatted_ranges.append(cell_range)


class _FakeSpreadsheet:
    def __init__(self, spreadsheet_id: str) -> None:
        self.id = spreadsheet_id
        self.sheets: dict[str, _FakeWorksheet] = {
            SUMMARY_SHEET_NAME: _FakeWorksheet(SUMMARY_SHEET_NAME)
        }
        self.created_titles: list[str] = []

    def worksheet(self, title: str) -> _FakeWorksheet:
        if title not in self.sheets:
            raise gspread.WorksheetNotFound(title)
        return self.sheets[title]

    def add_worksheet(self, title: str, rows: int, cols: int) -> _FakeWorksheet:
        self.created_titles.append(title)
        ws = _FakeWorksheet(title)
        self.sheets[title] = ws
        return ws


class _FakeGSpreadClient:
    def __init__(self, spreadsheet: _FakeSpreadsheet) -> None:
        self.spreadsheet = spreadsheet
        self.opened_key: str | None = None

    def open_by_key(self, key: str) -> _FakeSpreadsheet:
        self.opened_key = key
        return self.spreadsheet


async def test_gspread_backend_idempotent_upsert() -> None:
    summary, week_rows = _sample_summary_and_rows()
    spreadsheet = _FakeSpreadsheet("sheet-abc-123")
    client = _FakeGSpreadClient(spreadsheet)
    backend = GSpreadSheetsBackend(spreadsheet_id="sheet-abc-123", client=client)

    result = await backend.sync(summary, week_rows)

    assert client.opened_key == "sheet-abc-123"
    assert result.backend == "google_sheets"
    assert result.target == "sheet-abc-123"
    assert result.worksheets == [SUMMARY_SHEET_NAME, RAW_SHEET_NAME]
    assert spreadsheet.created_titles == [RAW_SHEET_NAME]

    summary_ws = spreadsheet.sheets[SUMMARY_SHEET_NAME]
    raw_ws = spreadsheet.sheets[RAW_SHEET_NAME]
    assert summary_ws.cleared is True
    assert raw_ws.cleared is True
    assert summary_ws.value_input_option == "USER_ENTERED"
    assert raw_ws.value_input_option == "USER_ENTERED"
    assert summary_ws.updated_values[0][0] == "Weekly KPI Report"
    assert summary_ws.updated_values[0][1] == "2026-W49"
    assert len(raw_ws.updated_values) == 3
    assert len(summary_ws.formatted_ranges) == 3
    assert raw_ws.formatted_ranges == ["A1:H1"]


async def test_local_workbook_backend_writes_valid_xlsx(tmp_path: Path) -> None:
    summary, week_rows = _sample_summary_and_rows()
    backend = LocalWorkbookBackend(output_dir=tmp_path)

    result = await backend.sync(summary, week_rows)
    xlsx_path = Path(result.target)
    assert xlsx_path.exists()
    assert result.backend == "local_xlsx"

    wb = load_workbook(xlsx_path)
    assert wb.sheetnames == [SUMMARY_SHEET_NAME, RAW_SHEET_NAME]

    ws_summary = wb[SUMMARY_SHEET_NAME]
    assert ws_summary["A1"].value == "Weekly KPI Report"
    assert ws_summary["B1"].value == "2026-W49"
    assert ws_summary["A1"].font.bold is True

    ws_raw = wb[RAW_SHEET_NAME]
    assert ws_raw["A1"].value == "Date"
    assert ws_raw["E2"].value == 3000.0


def test_email_html_escapes_xss_and_builds_multipart() -> None:
    summary, _ = _sample_summary_and_rows()
    html_body = render_email_html(summary)

    assert '<script>alert("xss")</script>' not in html_body
    assert "&lt;script&gt;alert(&quot;xss&quot;)&lt;/script&gt;" in html_body
    assert "sales_&lt;unsafe&gt;.csv" in html_body
    assert "EMEA&amp;APAC" in html_body

    msg = build_email_message(summary, "sender@example.com", ["a@example.com", "b@example.com"])
    assert msg["Subject"].startswith("[Weekly KPI Report] 2026-W49")
    assert msg.is_multipart()
    plain_part = msg.get_body(preferencelist=("plain",))
    html_part = msg.get_body(preferencelist=("html",))
    assert plain_part is not None
    assert html_part is not None
    assert "Total Revenue" in plain_part.get_content()


class _FakeSMTPServer:
    def __init__(self, host: str, port: int) -> None:
        self.host = host
        self.port = port
        self.started_tls = False
        self.logged_in_as: tuple[str, str] | None = None
        self.sent_messages: list[Any] = []

    def __enter__(self) -> _FakeSMTPServer:
        return self

    def __exit__(self, exc_type: object, exc: object, tb: object) -> None:
        return None

    def starttls(self) -> None:
        self.started_tls = True

    def login(self, username: str, password: str) -> None:
        self.logged_in_as = (username, password)

    def send_message(self, message: Any) -> None:
        self.sent_messages.append(message)


async def test_mailer_deliver_smtp_and_eml_dry_run(tmp_path: Path) -> None:
    summary, _ = _sample_summary_and_rows()
    created_servers: list[_FakeSMTPServer] = []

    def smtp_factory(host: str, port: int) -> _FakeSMTPServer:
        srv = _FakeSMTPServer(host, port)
        created_servers.append(srv)
        return srv

    mailer = MailerService(
        sender="reports@example.com",
        recipients=["team@example.com"],
        smtp_host="smtp.example.com",
        smtp_port=587,
        smtp_username="mailer",
        smtp_password="secret",
        smtp_use_tls=True,
        smtp_factory=smtp_factory,
    )

    dry_res = await mailer.deliver(summary, dry_run=True, eml_output_dir=tmp_path)
    assert dry_res.mode == "eml"
    assert dry_res.eml_path is not None and dry_res.eml_path.exists()
    assert created_servers == []

    parsed_eml = BytesParser(policy=policy.default).parsebytes(dry_res.eml_path.read_bytes())
    assert parsed_eml["To"] == "team@example.com"

    live_res = await mailer.deliver(summary, dry_run=False, eml_output_dir=tmp_path)
    assert live_res.mode == "smtp"
    assert live_res.eml_path is None
    assert len(created_servers) == 1
    srv = created_servers[0]
    assert srv.started_tls is True
    assert srv.logged_in_as == ("mailer", "secret")
    assert len(srv.sent_messages) == 1
