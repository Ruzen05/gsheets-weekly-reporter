"""Tests for CSV/HTTP/GitHub data sources, SSRF blocking, and WoW KPI aggregation."""

from __future__ import annotations

import json
from pathlib import Path

import httpx
import pytest

from gsheets_reporter.models import MetricRecord
from gsheets_reporter.services.sources import (
    SourceError,
    SSRFError,
    aggregate_weekly_kpis,
    collect_from_csv,
    collect_from_github,
    collect_from_http,
)


def test_collect_from_sample_csv() -> None:
    sample_path = Path(__file__).resolve().parents[1] / "samples" / "weekly_sales.csv"
    records = collect_from_csv(sample_path)
    assert len(records) == 21
    weeks = sorted({r.week_key for r in records})
    assert weeks == ["2026-W47", "2026-W48", "2026-W49"]


def test_collect_from_csv_errors_on_missing_or_empty(tmp_path: Path) -> None:
    with pytest.raises(SourceError, match="not found"):
        collect_from_csv(tmp_path / "missing.csv")

    empty_csv = tmp_path / "empty.csv"
    empty_csv.write_text("date,category,revenue\n", encoding="utf-8")
    with pytest.raises(SourceError, match="zero metric rows"):
        collect_from_csv(empty_csv)


async def test_collect_from_http_with_mock_transport() -> None:
    payload = {
        "data": [
            {
                "date": "2026-11-24",
                "category": "Pro Plan",
                "region": "NA",
                "revenue": "1250.50",
                "orders": 25,
                "active_users": 400,
                "conversion_rate": 4.5,
            },
            {
                "date": "2026-12-01",
                "category": "Pro Plan",
                "region": "NA",
                "revenue": "1500.60",
                "orders": 30,
                "active_users": 450,
                "conversion_rate": 5.0,
            },
        ]
    }

    def handler(request: httpx.Request) -> httpx.Response:
        assert str(request.url) == "https://metrics.example.com/weekly.json"
        return httpx.Response(200, json=payload)

    transport = httpx.MockTransport(handler)
    records = await collect_from_http(
        "https://metrics.example.com/weekly.json",
        transport=transport,
    )
    assert len(records) == 2
    assert records[0].week_key == "2026-W48"
    assert records[1].week_key == "2026-W49"
    assert records[1].revenue == pytest.approx(1500.60)


@pytest.mark.parametrize(
    "blocked_url",
    [
        "http://127.0.0.1:8080/metrics.json",
        "http://169.254.169.254/latest/meta-data/",
        "http://10.0.0.12/internal.json",
        "http://192.168.1.10/api",
        "http://localhost:9000/data",
        "http://metadata.google.internal/computeMetadata/v1/",
        "file:///etc/passwd",
    ],
)
async def test_collect_from_http_blocks_ssrf_targets(blocked_url: str) -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json=[])

    with pytest.raises(SSRFError):
        await collect_from_http(blocked_url, transport=httpx.MockTransport(handler))


async def test_collect_from_http_blocks_redirect_to_metadata_ip() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.host == "public.example.com":
            return httpx.Response(
                302,
                headers={"Location": "http://169.254.169.254/latest/meta-data/"},
            )
        return httpx.Response(200, json=[])

    with pytest.raises(SSRFError, match="Blocked non-public IP"):
        await collect_from_http(
            "https://public.example.com/metrics",
            transport=httpx.MockTransport(handler),
        )


async def test_collect_from_http_allows_private_when_configured() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200,
            content=json.dumps(
                [
                    {
                        "date": "2026-12-01",
                        "category": "Internal",
                        "revenue": 500,
                        "orders": 5,
                        "active_users": 50,
                        "conversion_rate": 3.0,
                    }
                ]
            ).encode("utf-8"),
        )

    records = await collect_from_http(
        "http://127.0.0.1:8000/metrics.json",
        allow_private_urls=True,
        transport=httpx.MockTransport(handler),
    )
    assert len(records) == 1
    assert records[0].revenue == 500.0


async def test_collect_from_github_with_mock_transport() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        path = request.url.path
        if path == "/repos/acme/analytics":
            return httpx.Response(200, json={"stargazers_count": 120, "forks_count": 15})
        if path == "/repos/acme/analytics/commits":
            return httpx.Response(
                200,
                json=[
                    {
                        "commit": {
                            "author": {"date": "2026-11-25T10:00:00Z", "email": "a@acme.io"}
                        },
                        "author": {"login": "alice"},
                    },
                    {
                        "commit": {
                            "author": {"date": "2026-12-02T11:00:00Z", "email": "b@acme.io"}
                        },
                        "author": {"login": "bob"},
                    },
                    {
                        "commit": {
                            "author": {"date": "2026-12-02T15:00:00Z", "email": "a@acme.io"}
                        },
                        "author": {"login": "alice"},
                    },
                ],
            )
        if path == "/repos/acme/analytics/issues":
            return httpx.Response(
                200,
                json=[
                    {
                        "created_at": "2026-12-03T09:00:00Z",
                        "state": "closed",
                        "user": {"login": "alice"},
                        "pull_request": {
                            "url": "https://api.github.com/repos/acme/analytics/pulls/1"
                        },
                    }
                ],
            )
        return httpx.Response(404, json={"message": "Not Found"})

    records = await collect_from_github(
        "acme/analytics",
        github_token="ghp_test_token",
        transport=httpx.MockTransport(handler),
    )
    assert len(records) == 3
    summary, _ = aggregate_weekly_kpis(
        records, source_type="github", source_location="acme/analytics"
    )
    assert summary.week_key == "2026-W49"
    assert summary.previous_week_key == "2026-W48"


def test_aggregate_weekly_kpis_wow_delta_math() -> None:
    records = [
        MetricRecord(
            date="2026-11-24",
            week_key="2026-W48",
            category="SaaS",
            region="NA",
            revenue=1000.0,
            orders=10,
            active_users=100,
            conversion_rate=4.0,
        ),
        MetricRecord(
            date="2026-12-01",
            week_key="2026-W49",
            category="SaaS",
            region="NA",
            revenue=1250.0,
            orders=10,
            active_users=80,
            conversion_rate=5.0,
        ),
        MetricRecord(
            date="2026-12-02",
            week_key="2026-W49",
            category="Services",
            region="EMEA",
            revenue=250.0,
            orders=5,
            active_users=20,
            conversion_rate=3.0,
        ),
    ]

    summary, week_rows = aggregate_weekly_kpis(
        records, source_type="csv", source_location="test.csv"
    )
    assert summary.week_key == "2026-W49"
    assert summary.previous_week_key == "2026-W48"
    assert len(week_rows) == 2
    assert summary.total_revenue == 1500.0
    assert summary.total_orders == 15
    assert summary.avg_order_value == 100.0
    assert summary.total_active_users == 100
    assert summary.avg_conversion_rate == 4.0

    deltas = {d.metric: d for d in summary.deltas}
    assert deltas["total_revenue"].delta_pct == pytest.approx(50.0)
    assert deltas["total_orders"].delta_pct == pytest.approx(50.0)
    assert deltas["avg_order_value"].delta_pct == pytest.approx(0.0)
    assert deltas["total_active_users"].delta_pct == pytest.approx(0.0)
    assert deltas["avg_conversion_rate"].delta_pct == pytest.approx(0.0)

    assert summary.category_breakdown[0].category == "SaaS"
    assert summary.category_breakdown[0].share_pct == pytest.approx(83.33)
