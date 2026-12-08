"""Data ingestion from CSV, SSRF-safe HTTP JSON, and GitHub, plus weekly KPI aggregation."""

from __future__ import annotations

import asyncio
import csv
import ipaddress
import re
import socket
from collections import defaultdict
from datetime import UTC, date, datetime
from pathlib import Path
from typing import Any
from urllib.parse import urljoin, urlparse

import httpx

from gsheets_reporter.models import (
    CategoryBreakdown,
    KpiDelta,
    MetricRecord,
    SourceType,
    WeeklySummary,
)

_BLOCKED_HOSTNAMES = frozenset(
    {
        "localhost",
        "localhost.localdomain",
        "metadata.google.internal",
        "metadata",
    }
)
_BLOCKED_SUFFIXES = (".localhost", ".local", ".internal")
_MAX_REDIRECTS = 5


class SourceError(RuntimeError):
    """Raised when metric collection or normalization fails."""


class SSRFError(SourceError):
    """Raised when an outbound URL targets a blocked or private network address."""


def iso_week_key(dt: date | datetime) -> str:
    """Return canonical ISO week identifier `YYYY-Www` for a date or datetime."""
    iso_year, iso_week, _ = dt.isocalendar()
    return f"{iso_year}-W{iso_week:02d}"


def detect_source_type(location: str) -> SourceType:
    """Infer `SourceType` from a source path, URL, or `owner/repo` string."""
    trimmed = location.strip()
    lower = trimmed.lower()
    if lower.startswith(("http://", "https://")):
        parsed = urlparse(trimmed)
        host = (parsed.hostname or "").lower()
        if host in {"github.com", "www.github.com"} and len(parsed.path.strip("/").split("/")) == 2:
            return SourceType.GITHUB
        return SourceType.HTTP

    candidate_path = Path(trimmed)
    if candidate_path.suffix.lower() == ".csv" or candidate_path.exists():
        return SourceType.CSV

    if re.fullmatch(r"[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+", trimmed):
        return SourceType.GITHUB

    return SourceType.CSV


def _is_disallowed_ip(ip_obj: ipaddress.IPv4Address | ipaddress.IPv6Address) -> bool:
    if isinstance(ip_obj, ipaddress.IPv6Address) and ip_obj.ipv4_mapped is not None:
        ip_obj = ip_obj.ipv4_mapped
    return (
        ip_obj.is_private
        or ip_obj.is_loopback
        or ip_obj.is_link_local
        or ip_obj.is_multicast
        or ip_obj.is_reserved
        or ip_obj.is_unspecified
    )


async def validate_url_safe(
    url: str,
    *,
    allow_private_urls: bool = False,
    resolve_dns: bool = True,
) -> str:
    """Validate URL scheme and verify target host does not resolve to private/metadata IPs."""
    parsed = urlparse(url.strip())
    if parsed.scheme.lower() not in {"http", "https"}:
        raise SSRFError(f"Unsupported URL scheme '{parsed.scheme}'; only http/https are allowed.")

    hostname = (parsed.hostname or "").strip().lower()
    if not hostname:
        raise SSRFError("URL must include a valid hostname.")

    if allow_private_urls:
        return url

    if hostname in _BLOCKED_HOSTNAMES or any(hostname.endswith(sfx) for sfx in _BLOCKED_SUFFIXES):
        raise SSRFError(f"Blocked internal/metadata hostname: '{hostname}'.")

    # Strip IPv6 brackets if any remained and check literal IP addresses first.
    clean_host = hostname.strip("[]")
    try:
        ip_literal = ipaddress.ip_address(clean_host)
    except ValueError:
        ip_literal = None

    if ip_literal is not None:
        if _is_disallowed_ip(ip_literal):
            raise SSRFError(f"Blocked non-public IP address: '{ip_literal}'.")
        return url

    if resolve_dns:
        port = parsed.port or (443 if parsed.scheme.lower() == "https" else 80)
        try:
            addr_infos = await asyncio.to_thread(
                socket.getaddrinfo,
                hostname,
                port,
                type=socket.SOCK_STREAM,
            )
        except socket.gaierror as exc:
            raise SourceError(f"Failed to resolve host '{hostname}': {exc}") from exc

        for _, _, _, _, sockaddr in addr_infos:
            raw_ip = str(sockaddr[0]).split("%")[0]
            try:
                resolved_ip = ipaddress.ip_address(raw_ip)
            except ValueError:
                continue
            if _is_disallowed_ip(resolved_ip):
                raise SSRFError(
                    f"Hostname '{hostname}' resolved to blocked non-public IP '{resolved_ip}'."
                )

    return url


def _parse_date(raw: Any) -> date:
    if isinstance(raw, datetime):
        return raw.date()
    if isinstance(raw, date):
        return raw
    text = str(raw or "").strip()
    if not text:
        raise SourceError("Row is missing a 'date' value.")
    # Support ISO timestamps like 2026-11-23T12:00:00Z
    if "T" in text:
        text = text.split("T", 1)[0]
    try:
        return date.fromisoformat(text)
    except ValueError as exc:
        raise SourceError(f"Invalid ISO date value '{raw}'.") from exc


def _first_present(row: dict[str, Any], keys: tuple[str, ...], default: Any = None) -> Any:
    lower_map = {str(k).strip().lower(): v for k, v in row.items()}
    for key in keys:
        if key in lower_map and lower_map[key] not in (None, ""):
            return lower_map[key]
    return default


def _to_float(value: Any, default: float = 0.0) -> float:
    if value is None or value == "":
        return default
    if isinstance(value, (int, float)):
        return float(value)
    cleaned = str(value).strip().replace(",", "").replace("$", "").replace("%", "")
    return float(cleaned)


def _to_int(value: Any, default: int = 0) -> int:
    if value is None or value == "":
        return default
    if isinstance(value, bool):
        return int(value)
    if isinstance(value, int):
        return value
    return int(round(_to_float(value, float(default))))


def normalize_row(raw: dict[str, Any]) -> MetricRecord:
    """Normalize a raw dict from CSV or JSON into a `MetricRecord`."""
    raw_date = _first_present(raw, ("date", "day", "timestamp", "created_at"))
    parsed_date = _parse_date(raw_date)
    week_raw = _first_present(raw, ("week_key", "week"))
    week_key = str(week_raw).strip() if week_raw else iso_week_key(parsed_date)

    category = str(
        _first_present(raw, ("category", "product", "segment", "channel"), "General")
    ).strip()
    region = str(_first_present(raw, ("region", "country", "market", "geo"), "Global")).strip()
    revenue = _to_float(_first_present(raw, ("revenue", "amount", "sales", "mrr"), 0.0))
    orders = _to_int(_first_present(raw, ("orders", "transactions", "deals", "count"), 0))
    active_users = _to_int(_first_present(raw, ("active_users", "users", "dau", "wau"), 0))
    conversion_rate = _to_float(
        _first_present(raw, ("conversion_rate", "cvr", "conversion_pct"), 0.0)
    )

    known_keys = {
        "date",
        "day",
        "timestamp",
        "created_at",
        "week_key",
        "week",
        "category",
        "product",
        "segment",
        "channel",
        "region",
        "country",
        "market",
        "geo",
        "revenue",
        "amount",
        "sales",
        "mrr",
        "orders",
        "transactions",
        "deals",
        "count",
        "active_users",
        "users",
        "dau",
        "wau",
        "conversion_rate",
        "cvr",
        "conversion_pct",
    }
    extra = {k: v for k, v in raw.items() if str(k).strip().lower() not in known_keys}

    return MetricRecord(
        date=parsed_date.isoformat(),
        week_key=week_key,
        category=category or "General",
        region=region or "Global",
        revenue=revenue,
        orders=orders,
        active_users=active_users,
        conversion_rate=conversion_rate,
        extra=extra,
    )


def collect_from_csv(path: Path) -> list[MetricRecord]:
    """Read and normalize metric rows from a local CSV file."""
    if not path.exists() or not path.is_file():
        raise SourceError(f"CSV source file not found: {path}")

    records: list[MetricRecord] = []
    with path.open("r", encoding="utf-8-sig", newline="") as handle:
        reader = csv.DictReader(handle)
        if not reader.fieldnames:
            raise SourceError(f"CSV file '{path}' has no header row.")
        for row in reader:
            if not any(str(v or "").strip() for v in row.values()):
                continue
            records.append(normalize_row(dict(row)))

    if not records:
        raise SourceError(f"CSV file '{path}' contains zero metric rows.")
    return records


async def _safe_get_json(
    client: httpx.AsyncClient,
    url: str,
    *,
    allow_private_urls: bool,
    resolve_dns: bool,
    headers: dict[str, str] | None = None,
) -> Any:
    current_url = await validate_url_safe(
        url,
        allow_private_urls=allow_private_urls,
        resolve_dns=resolve_dns,
    )
    for _ in range(_MAX_REDIRECTS + 1):
        response = await client.get(current_url, headers=headers)
        if response.is_redirect:
            location = response.headers.get("location")
            if not location:
                raise SourceError(
                    f"Redirect response from '{current_url}' missing Location header."
                )
            next_url = urljoin(current_url, location)
            current_url = await validate_url_safe(
                next_url,
                allow_private_urls=allow_private_urls,
                resolve_dns=resolve_dns,
            )
            continue
        response.raise_for_status()
        return response.json()
    raise SourceError(f"Exceeded maximum redirects ({_MAX_REDIRECTS}) fetching '{url}'.")


def _extract_rows_from_json(payload: Any) -> list[dict[str, Any]]:
    if isinstance(payload, list):
        rows = payload
    elif isinstance(payload, dict):
        for key in ("data", "metrics", "rows", "items", "records"):
            candidate = payload.get(key)
            if isinstance(candidate, list):
                rows = candidate
                break
        else:
            raise SourceError(
                "JSON payload object must contain a list under one of: "
                "data, metrics, rows, items, records."
            )
    else:
        raise SourceError("HTTP JSON payload must be a JSON array or object containing rows.")

    dict_rows = [item for item in rows if isinstance(item, dict)]
    if not dict_rows:
        raise SourceError("HTTP JSON payload contained zero metric row objects.")
    return dict_rows


async def collect_from_http(
    url: str,
    *,
    allow_private_urls: bool = False,
    timeout: float = 15.0,
    transport: httpx.AsyncBaseTransport | None = None,
    headers: dict[str, str] | None = None,
) -> list[MetricRecord]:
    """Fetch tabular KPI metrics from an SSRF-checked HTTP(S) JSON endpoint."""
    resolve_dns = transport is None
    async with httpx.AsyncClient(
        timeout=timeout,
        follow_redirects=False,
        transport=transport,
    ) as client:
        try:
            payload = await _safe_get_json(
                client,
                url,
                allow_private_urls=allow_private_urls,
                resolve_dns=resolve_dns,
                headers=headers,
            )
        except httpx.HTTPError as exc:
            raise SourceError(f"HTTP request failed for '{url}': {exc}") from exc

    return [normalize_row(row) for row in _extract_rows_from_json(payload)]


def _normalize_github_repo(repo: str) -> str:
    cleaned = repo.strip()
    if cleaned.lower().startswith(("http://", "https://")):
        parsed = urlparse(cleaned)
        parts = [p for p in parsed.path.strip("/").split("/") if p]
        if len(parts) < 2:
            raise SourceError(f"Invalid GitHub repository URL: '{repo}'.")
        return f"{parts[0]}/{parts[1].removesuffix('.git')}"
    if not re.fullmatch(r"[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+", cleaned):
        raise SourceError(f"GitHub repository must be 'owner/repo', got '{repo}'.")
    return cleaned.removesuffix(".git")


async def collect_from_github(
    repo: str,
    *,
    github_token: str | None = None,
    allow_private_urls: bool = False,
    timeout: float = 15.0,
    api_base: str = "https://api.github.com",
    transport: httpx.AsyncBaseTransport | None = None,
) -> list[MetricRecord]:
    """Collect weekly engineering activity KPIs from the GitHub REST API."""
    slug = _normalize_github_repo(repo)
    base = api_base.rstrip("/")
    resolve_dns = transport is None

    headers: dict[str, str] = {
        "Accept": "application/vnd.github+json",
        "User-Agent": "gsheets-weekly-reporter/0.1.0",
    }
    if github_token:
        headers["Authorization"] = f"Bearer {github_token}"

    async with httpx.AsyncClient(
        timeout=timeout,
        follow_redirects=False,
        transport=transport,
    ) as client:
        try:
            repo_meta = await _safe_get_json(
                client,
                f"{base}/repos/{slug}",
                allow_private_urls=allow_private_urls,
                resolve_dns=resolve_dns,
                headers=headers,
            )
            commits = await _safe_get_json(
                client,
                f"{base}/repos/{slug}/commits?per_page=100",
                allow_private_urls=allow_private_urls,
                resolve_dns=resolve_dns,
                headers=headers,
            )
            issues = await _safe_get_json(
                client,
                f"{base}/repos/{slug}/issues?state=all&per_page=100",
                allow_private_urls=allow_private_urls,
                resolve_dns=resolve_dns,
                headers=headers,
            )
        except httpx.HTTPError as exc:
            raise SourceError(f"GitHub API request failed for '{slug}': {exc}") from exc

    stars = int(repo_meta.get("stargazers_count", 0)) if isinstance(repo_meta, dict) else 0
    forks = int(repo_meta.get("forks_count", 0)) if isinstance(repo_meta, dict) else 0

    buckets: dict[tuple[str, str, str], dict[str, Any]] = {}

    def _ensure_bucket(day_str: str, category: str) -> dict[str, Any]:
        dt = _parse_date(day_str)
        wk = iso_week_key(dt)
        key = (dt.isoformat(), wk, category)
        if key not in buckets:
            buckets[key] = {
                "date": dt.isoformat(),
                "week_key": wk,
                "category": category,
                "count": 0,
                "closed": 0,
                "authors": set(),
            }
        return buckets[key]

    if isinstance(commits, list):
        for item in commits:
            if not isinstance(item, dict):
                continue
            commit_obj = item.get("commit") or {}
            author_meta = commit_obj.get("author") or {}
            date_val = author_meta.get("date")
            if not date_val:
                continue
            bucket = _ensure_bucket(str(date_val), "Commits")
            bucket["count"] += 1
            login = (item.get("author") or {}).get("login") or author_meta.get("email") or "anon"
            bucket["authors"].add(str(login))

    if isinstance(issues, list):
        for item in issues:
            if not isinstance(item, dict):
                continue
            created_at = item.get("created_at")
            if not created_at:
                continue
            is_pr = "pull_request" in item
            category = "Pull Requests" if is_pr else "Issues"
            bucket = _ensure_bucket(str(created_at), category)
            bucket["count"] += 1
            if item.get("state") == "closed":
                bucket["closed"] += 1
            user_login = (item.get("user") or {}).get("login") or "anon"
            bucket["authors"].add(str(user_login))

    if not buckets:
        today = datetime.now(UTC).date()
        return [
            MetricRecord(
                date=today.isoformat(),
                week_key=iso_week_key(today),
                category="Repository Snapshot",
                region=slug,
                revenue=float(stars + forks),
                orders=0,
                active_users=0,
                conversion_rate=0.0,
                extra={"stars": stars, "forks": forks},
            )
        ]

    records: list[MetricRecord] = []
    for (_, _, _), data in sorted(buckets.items()):
        count = int(data["count"])
        closed = int(data["closed"])
        authors = len(data["authors"])
        # Represent engagement score in revenue column and resolution rate in conversion_rate.
        engagement_score = float(count * 10 + closed * 5)
        resolution_pct = (
            (closed / count * 100.0) if (count > 0 and data["category"] != "Commits") else 100.0
        )
        records.append(
            MetricRecord(
                date=data["date"],
                week_key=data["week_key"],
                category=data["category"],
                region=slug,
                revenue=engagement_score,
                orders=count,
                active_users=authors,
                conversion_rate=round(resolution_pct, 2),
                extra={"stars": stars, "forks": forks, "closed": closed},
            )
        )
    return records


async def collect_metrics(
    source_location: str,
    *,
    source_type: str | SourceType | None = None,
    allow_private_urls: bool = False,
    github_token: str | None = None,
    http_timeout: float = 15.0,
    transport: httpx.AsyncBaseTransport | None = None,
) -> tuple[SourceType, list[MetricRecord]]:
    """Collect normalized `MetricRecord` rows from the configured source."""
    resolved_type = (
        SourceType(source_type) if source_type is not None else detect_source_type(source_location)
    )
    if resolved_type == SourceType.CSV:
        records = await asyncio.to_thread(collect_from_csv, Path(source_location))
        return resolved_type, records
    if resolved_type == SourceType.HTTP:
        records = await collect_from_http(
            source_location,
            allow_private_urls=allow_private_urls,
            timeout=http_timeout,
            transport=transport,
        )
        return resolved_type, records
    if resolved_type == SourceType.GITHUB:
        records = await collect_from_github(
            source_location,
            github_token=github_token,
            allow_private_urls=allow_private_urls,
            timeout=http_timeout,
            transport=transport,
        )
        return resolved_type, records
    raise SourceError(f"Unsupported source type: {resolved_type}")


def _compute_pct_delta(current: float, previous: float | None) -> float | None:
    if previous is None or previous == 0:
        return None
    return round(((current - previous) / previous) * 100.0, 2)


def _aggregate_week_totals(rows: list[MetricRecord]) -> dict[str, float | int]:
    total_revenue = round(sum(r.revenue for r in rows), 2)
    total_orders = sum(r.orders for r in rows)
    total_active_users = sum(r.active_users for r in rows)
    avg_order_value = round(total_revenue / total_orders, 2) if total_orders > 0 else 0.0
    avg_conversion_rate = (
        round(sum(r.conversion_rate for r in rows) / len(rows), 2) if rows else 0.0
    )
    return {
        "revenue": total_revenue,
        "orders": total_orders,
        "aov": avg_order_value,
        "active_users": total_active_users,
        "conversion_rate": avg_conversion_rate,
    }


def aggregate_weekly_kpis(
    records: list[MetricRecord],
    *,
    target_week: str | None = None,
    source_type: str = "csv",
    source_location: str = "",
    max_top_rows: int = 15,
) -> tuple[WeeklySummary, list[MetricRecord]]:
    """Aggregate weekly totals, category shares, and week-over-week deltas."""
    if not records:
        raise SourceError("Cannot aggregate KPIs from an empty dataset.")

    by_week: dict[str, list[MetricRecord]] = defaultdict(list)
    for rec in records:
        by_week[rec.week_key].append(rec)

    sorted_weeks = sorted(by_week.keys())
    if target_week is not None:
        if target_week not in by_week:
            available = ", ".join(sorted_weeks)
            raise SourceError(
                f"Target week '{target_week}' not found in dataset. Available: {available}"
            )
        active_week = target_week
    else:
        active_week = sorted_weeks[-1]

    active_idx = sorted_weeks.index(active_week)
    previous_week = sorted_weeks[active_idx - 1] if active_idx > 0 else None

    current_rows = sorted(
        by_week[active_week],
        key=lambda r: (r.date, r.revenue),
        reverse=True,
    )
    current_totals = _aggregate_week_totals(current_rows)
    prev_totals = _aggregate_week_totals(by_week[previous_week]) if previous_week else None

    deltas = [
        KpiDelta(
            metric="total_revenue",
            label="Total Revenue",
            current=float(current_totals["revenue"]),
            previous=float(prev_totals["revenue"]) if prev_totals else None,
            delta_pct=_compute_pct_delta(
                float(current_totals["revenue"]),
                float(prev_totals["revenue"]) if prev_totals else None,
            ),
            unit="currency",
        ),
        KpiDelta(
            metric="total_orders",
            label="Total Orders",
            current=float(current_totals["orders"]),
            previous=float(prev_totals["orders"]) if prev_totals else None,
            delta_pct=_compute_pct_delta(
                float(current_totals["orders"]),
                float(prev_totals["orders"]) if prev_totals else None,
            ),
            unit="count",
        ),
        KpiDelta(
            metric="avg_order_value",
            label="Avg Order Value",
            current=float(current_totals["aov"]),
            previous=float(prev_totals["aov"]) if prev_totals else None,
            delta_pct=_compute_pct_delta(
                float(current_totals["aov"]),
                float(prev_totals["aov"]) if prev_totals else None,
            ),
            unit="currency",
        ),
        KpiDelta(
            metric="total_active_users",
            label="Active Users",
            current=float(current_totals["active_users"]),
            previous=float(prev_totals["active_users"]) if prev_totals else None,
            delta_pct=_compute_pct_delta(
                float(current_totals["active_users"]),
                float(prev_totals["active_users"]) if prev_totals else None,
            ),
            unit="count",
        ),
        KpiDelta(
            metric="avg_conversion_rate",
            label="Avg Conversion Rate",
            current=float(current_totals["conversion_rate"]),
            previous=float(prev_totals["conversion_rate"]) if prev_totals else None,
            delta_pct=_compute_pct_delta(
                float(current_totals["conversion_rate"]),
                float(prev_totals["conversion_rate"]) if prev_totals else None,
            ),
            unit="percent",
        ),
    ]

    cat_groups: dict[str, list[MetricRecord]] = defaultdict(list)
    for row in current_rows:
        cat_groups[row.category].append(row)

    total_rev = float(current_totals["revenue"])
    breakdown: list[CategoryBreakdown] = []
    for category, rows in cat_groups.items():
        cat_rev = round(sum(r.revenue for r in rows), 2)
        cat_orders = sum(r.orders for r in rows)
        cat_users = sum(r.active_users for r in rows)
        share_pct = round((cat_rev / total_rev) * 100.0, 2) if total_rev > 0 else 0.0
        breakdown.append(
            CategoryBreakdown(
                category=category,
                revenue=cat_rev,
                orders=cat_orders,
                active_users=cat_users,
                share_pct=share_pct,
            )
        )
    breakdown.sort(key=lambda c: c.revenue, reverse=True)

    top_rows = sorted(current_rows, key=lambda r: r.revenue, reverse=True)[:max_top_rows]

    summary = WeeklySummary(
        week_key=active_week,
        previous_week_key=previous_week,
        generated_at=datetime.now(UTC).isoformat(),
        source_type=source_type,
        source_location=source_location,
        total_rows=len(current_rows),
        total_revenue=float(current_totals["revenue"]),
        total_orders=int(current_totals["orders"]),
        avg_order_value=float(current_totals["aov"]),
        total_active_users=int(current_totals["active_users"]),
        avg_conversion_rate=float(current_totals["conversion_rate"]),
        deltas=deltas,
        category_breakdown=breakdown,
        top_rows=top_rows,
    )
    return summary, current_rows
