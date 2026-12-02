"""Read-only weekly dashboard from the latest synchronized snapshot."""
from __future__ import annotations

from datetime import date, datetime, timedelta, timezone
from zoneinfo import ZoneInfo

MADRID = ZoneInfo("Europe/Madrid")
SPORTS = ("running", "cycling", "strength")


def _stamp(raw: object) -> datetime | None:
    if not isinstance(raw, str):
        return None
    try:
        value = datetime.fromisoformat(raw.replace("Z", "+00:00"))
        return value if value.tzinfo else None
    except ValueError:
        return None


def _number(raw: object) -> float:
    try:
        value = float(raw)
        return max(value, 0.0) if value != float("inf") and value == value else 0.0
    except (TypeError, ValueError):
        return 0.0


def _provider_view(source: object) -> dict:
    if not isinstance(source, dict):
        return {}
    result = {}
    for provider, state in source.items():
        if not isinstance(state, dict):
            continue
        result[provider] = {
            "status": state.get("status") if isinstance(state.get("status"), str) else "unknown",
            "last_success_at": state.get("last_success_at") if _stamp(state.get("last_success_at")) else None,
        }
    return result


def build_dashboard(sync: dict | None, week_start: str | None, now: datetime | None = None) -> dict:
    now = (now or datetime.now(MADRID)).astimezone(MADRID)
    if week_start is None:
        monday = now.date() - timedelta(days=now.weekday())
    else:
        try:
            monday = date.fromisoformat(week_start)
        except ValueError as exc:
            raise ValueError("Invalid week") from exc
        if monday.weekday() != 0:
            raise ValueError("Week must start on Monday")
    sunday = monday + timedelta(days=6)
    payload = (sync or {}).get("payload") or {}
    summary = payload.get("summary") or {}
    raw_activities = summary.get("activities") or []
    activities = []
    for item in raw_activities:
        if not isinstance(item, dict) or item.get("sport") not in SPORTS:
            continue
        try:
            day = date.fromisoformat(str(item.get("local_date") or item.get("date")))
        except ValueError:
            continue
        if monday <= day <= sunday:
            activities.append({
                "id": str(item.get("id") or ""), "date": day.isoformat(),
                "started_at": item.get("started_at_utc") or item.get("started_at"),
                "sport": item["sport"],
                "duration_minutes": round(_number(item.get("duration_s")) / 60),
                "distance_km": round(_number(item.get("km")), 2) if item["sport"] != "strength" else None,
            })
    activities.sort(key=lambda item: (item["date"], str(item["started_at"] or ""), item["id"]), reverse=True)
    sports = {}
    for sport in SPORTS:
        items = [item for item in activities if item["sport"] == sport]
        value = {"sessions": len(items), "duration_minutes": sum(item["duration_minutes"] for item in items)}
        if sport != "strength":
            value["distance_km"] = round(sum(item["distance_km"] for item in items), 2)
        sports[sport] = value
    received_at = _stamp((sync or {}).get("received_at"))
    if received_at is None:
        data_status = "missing"
    else:
        age = (now.astimezone(timezone.utc) - received_at.astimezone(timezone.utc)).total_seconds()
        data_status = "fresh" if 0 <= age <= 86400 else "stale"
    return {
        "week": {"start": monday.isoformat(), "end": sunday.isoformat(),
                 "in_progress": monday <= now.date() <= sunday,
                 "today_incomplete": monday <= now.date() <= sunday},
        "sports": sports, "activities": activities,
        "last_sync_at": received_at.isoformat() if received_at else None,
        "data_status": data_status,
        "providers": {
            "activity": _provider_view(payload.get("activity_provider_status")),
            "wellness": _provider_view((payload.get("wellness") or {}).get("provider_status")),
        },
    }
