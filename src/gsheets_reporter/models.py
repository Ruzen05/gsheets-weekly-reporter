"""Typed domain models for weekly KPI collection, synchronization, and persistence."""

from __future__ import annotations

from dataclasses import dataclass, field
from enum import StrEnum
from pathlib import Path
from typing import Any


class SourceType(StrEnum):
    """Supported metric ingestion sources."""

    CSV = "csv"
    HTTP = "http"
    GITHUB = "github"


class RunStatus(StrEnum):
    """Lifecycle status values recorded in SQLite `report_runs`."""

    SUCCESS = "success"
    DRY_RUN = "dry_run"
    SKIPPED = "skipped"
    FAILED = "failed"


@dataclass(slots=True)
class MetricRecord:
    """Normalized tabular KPI row mapped to an ISO week key."""

    date: str
    week_key: str
    category: str
    region: str
    revenue: float
    orders: int
    active_users: int
    conversion_rate: float
    extra: dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        """Serialize record into a JSON-compatible dictionary."""
        return {
            "date": self.date,
            "week_key": self.week_key,
            "category": self.category,
            "region": self.region,
            "revenue": round(self.revenue, 2),
            "orders": self.orders,
            "active_users": self.active_users,
            "conversion_rate": round(self.conversion_rate, 2),
            "extra": self.extra,
        }


@dataclass(slots=True)
class KpiDelta:
    """Week-over-week comparison for a single aggregate KPI."""

    metric: str
    label: str
    current: float
    previous: float | None
    delta_pct: float | None
    unit: str

    def to_dict(self) -> dict[str, Any]:
        """Serialize delta into a JSON-compatible dictionary."""
        return {
            "metric": self.metric,
            "label": self.label,
            "current": round(self.current, 2),
            "previous": round(self.previous, 2) if self.previous is not None else None,
            "delta_pct": round(self.delta_pct, 2) if self.delta_pct is not None else None,
            "unit": self.unit,
        }


@dataclass(slots=True)
class CategoryBreakdown:
    """Per-category weekly revenue, volume, and share breakdown."""

    category: str
    revenue: float
    orders: int
    active_users: int
    share_pct: float

    def to_dict(self) -> dict[str, Any]:
        """Serialize breakdown entry into a JSON-compatible dictionary."""
        return {
            "category": self.category,
            "revenue": round(self.revenue, 2),
            "orders": self.orders,
            "active_users": self.active_users,
            "share_pct": round(self.share_pct, 2),
        }


@dataclass(slots=True)
class WeeklySummary:
    """Aggregated weekly KPI report and week-over-week comparisons."""

    week_key: str
    previous_week_key: str | None
    generated_at: str
    source_type: str
    source_location: str
    total_rows: int
    total_revenue: float
    total_orders: int
    avg_order_value: float
    total_active_users: int
    avg_conversion_rate: float
    deltas: list[KpiDelta]
    category_breakdown: list[CategoryBreakdown]
    top_rows: list[MetricRecord]

    def to_dict(self) -> dict[str, Any]:
        """Serialize summary into a JSON-compatible dictionary."""
        return {
            "week_key": self.week_key,
            "previous_week_key": self.previous_week_key,
            "generated_at": self.generated_at,
            "source_type": self.source_type,
            "source_location": self.source_location,
            "total_rows": self.total_rows,
            "total_revenue": round(self.total_revenue, 2),
            "total_orders": self.total_orders,
            "avg_order_value": round(self.avg_order_value, 2),
            "total_active_users": self.total_active_users,
            "avg_conversion_rate": round(self.avg_conversion_rate, 2),
            "deltas": [d.to_dict() for d in self.deltas],
            "category_breakdown": [c.to_dict() for c in self.category_breakdown],
            "top_rows": [r.to_dict() for r in self.top_rows],
        }


@dataclass(slots=True)
class SheetSyncResult:
    """Outcome of syncing weekly summary and raw rows to a spreadsheet backend."""

    backend: str
    target: str
    summary_rows_written: int
    raw_rows_written: int
    worksheets: list[str]


@dataclass(slots=True)
class EmailDeliveryResult:
    """Outcome of sending or exporting the weekly HTML digest email."""

    mode: str
    recipients: list[str]
    subject: str
    eml_path: Path | None = None


@dataclass(slots=True)
class ReportRunRecord:
    """Database record stored in `report_runs`."""

    id: int
    week_key: str
    source_type: str
    rows_synced: int
    sheet_target: str
    email_recipients: list[str]
    status: str
    summary_json: str
    ran_at: str
