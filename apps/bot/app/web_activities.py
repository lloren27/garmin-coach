"""Safe projections and aggregates shared by web activity views."""
from __future__ import annotations

from datetime import date, datetime, timezone
from math import isfinite
import re
from typing import Any
from uuid import UUID

from . import activity_repository
from .activity_insights import detail_metrics, intensity, training_load

SPORTS = ("running", "cycling", "strength", "swimming", "other")
DASHBOARD_SPORTS = ("running", "cycling", "strength")


def _iso_day(value: Any) -> str:
    if isinstance(value, datetime):
        value = value.date()
    if isinstance(value, date):
        return value.isoformat()
    return date.fromisoformat(str(value)).isoformat()


def _utc_stamp(value: Any) -> str | None:
    if isinstance(value, str):
        try:
            value = datetime.fromisoformat(value.replace("Z", "+00:00"))
        except ValueError:
            return None
    if not isinstance(value, datetime) or value.tzinfo is None or value.utcoffset() is None:
        return None
    return value.astimezone(timezone.utc).isoformat()


def _metric(value: Any, *, divisor: float = 1, digits: int = 0) -> float | int | None:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    try:
        number = float(value)
    except OverflowError:
        return None
    if not isfinite(number) or number < 0:
        return None
    return round(number / divisor, digits)


def project_activity(row: dict[str, Any]) -> dict[str, Any]:
    """Return only fields safe and useful to render for a persisted activity."""
    document = row.get("document")
    if not isinstance(document, dict):
        document = {}
    sport = row.get("sport") if isinstance(row.get("sport"), str) else "other"
    return {
        "id": str(row["id"]),
        "date": _iso_day(row["activity_date"]),
        "started_at": _utc_stamp(row.get("started_at_utc")),
        "sport": sport,
        "duration_minutes": _metric(document.get("duration_s"), divisor=60),
        "distance_km": None if sport == "strength" else _metric(document.get("km"), digits=2),
        "has_conflict": bool(row.get("has_conflict")),
        "last_seen_at": _utc_stamp(row.get("last_seen_at")),
        "training_load": training_load(document),
        "intensity": intensity(document),
    }


def aggregate_activities(rows: list[dict[str, Any]]) -> dict[str, Any]:
    """Aggregate projected activity rows without hiding conflict duplicates."""
    sports: dict[str, dict[str, int | float]] = {
        sport: {"sessions": 0, "duration_minutes": 0}
        for sport in SPORTS
    }
    for sport in SPORTS:
        if sport != "strength":
            sports[sport]["distance_km"] = 0.0

    conflicted_activities = 0
    for row in rows:
        sport = row.get("sport")
        if sport not in sports:
            sport = "other"
        totals = sports[sport]
        totals["sessions"] += 1
        if isinstance(row.get("duration_minutes"), (int, float)) and not isinstance(row["duration_minutes"], bool):
            totals["duration_minutes"] += row["duration_minutes"]
        distance = row.get("distance_km")
        if sport != "strength" and isinstance(distance, (int, float)) and not isinstance(distance, bool):
            totals["distance_km"] += distance
        if row.get("has_conflict"):
            conflicted_activities += 1

    for sport, totals in sports.items():
        if sport != "strength":
            totals["distance_km"] = round(totals["distance_km"], 2)
    return {
        "sports": sports,
        "conflicted_activities": conflicted_activities,
        "totals_provisional": conflicted_activities > 0,
    }


def _month_bounds(month: str) -> tuple[date, date]:
    if not isinstance(month, str) or re.fullmatch(r"[0-9]{4}-(0[1-9]|1[0-2])", month) is None:
        raise ValueError("month must use YYYY-MM")
    year, number = (int(value) for value in month.split("-"))
    try:
        start = date(year, number, 1)
    except ValueError as exc:
        raise ValueError("invalid month") from exc
    end_exclusive = date(year + (number == 12), number % 12 + 1, 1)
    return start, end_exclusive


def get_activity_month(
    owner_id: str, month: str, sport: str | None, limit: int, offset: int,
) -> dict[str, Any]:
    """Return a safe monthly page and aggregates over the complete filtered month."""
    start, end_exclusive = _month_bounds(month)
    if sport is not None and sport not in SPORTS:
        raise ValueError("unsupported activity sport")
    if isinstance(limit, bool) or not isinstance(limit, int) or not 1 <= limit <= 100:
        raise ValueError("limit must be between 1 and 100")
    if isinstance(offset, bool) or not isinstance(offset, int) or offset < 0:
        raise ValueError("offset must not be negative")

    result = activity_repository.read_activity_month(owner_id, start, end_exclusive, sport, limit, offset)
    list_fields = ("id", "date", "started_at", "sport", "duration_minutes", "distance_km", "has_conflict")
    items = [
        {key: value for key, value in project_activity(row).items() if key in list_fields}
        for row in result["items"]
    ]
    aggregates = aggregate_activities([project_activity(row) for row in result["aggregate_rows"]])
    total = result["total"]
    return {
        "month": month,
        "range": {"start": start.isoformat(), "end_exclusive": end_exclusive.isoformat()},
        "sport": sport,
        "items": items,
        "total": total,
        "limit": limit,
        "offset": offset,
        "has_more": offset + len(items) < total,
        **aggregates,
    }


def _valid_detail_metric(value: Any) -> int | float | None:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    try:
        finite_value = float(value)
    except OverflowError:
        return None
    if not isfinite(finite_value) or finite_value < 0:
        return None
    return value


def get_activity_detail(owner_id: str, activity_id: str | UUID) -> dict[str, Any] | None:
    """Return only the public projection and selected metrics for one owned activity."""
    try:
        parsed_id = activity_id if isinstance(activity_id, UUID) else UUID(str(activity_id))
    except (ValueError, TypeError, AttributeError) as exc:
        raise ValueError("activity id must be a UUID") from exc
    row = activity_repository.read_activity_detail(owner_id, parsed_id)
    if row is None:
        return None

    result = project_activity(row)
    sources = row.get("sources")
    result["sources"] = sorted({source for source in sources if isinstance(source, str)}) if isinstance(sources, list) else []
    document = row.get("document")
    if not isinstance(document, dict):
        document = {}
    for output_key, document_key in (
        ("duration_s", "duration_s"), ("avg_hr", "avg_hr"), ("max_hr", "max_hr"),
    ):
        if document_key in document:
            metric = _valid_detail_metric(document[document_key])
            if metric is not None:
                result[output_key] = metric
    if result["sport"] == "strength":
        result["distance_km"] = None
    elif "km" in document:
        result["distance_km"] = _valid_detail_metric(document["km"])
    name = document.get("name")
    if isinstance(name, str) and name.strip():
        result["name"] = name.strip()[:120]
    result["metrics"] = detail_metrics(document, result["sport"])
    return result