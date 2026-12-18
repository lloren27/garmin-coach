"""Read-only weekly dashboard from persisted activities and sync metadata."""
from __future__ import annotations

from datetime import date, datetime, timedelta, timezone
from zoneinfo import ZoneInfo

from .activity_insights import form, weekly_load
from .web_activities import DASHBOARD_SPORTS, aggregate_activities, project_activity

MADRID = ZoneInfo("Europe/Madrid")
SPORTS = ("running", "cycling", "strength")


def _stamp(raw: object) -> datetime | None:
    if not isinstance(raw, str):
        return None
    try:
        value = datetime.fromisoformat(raw.replace("Z", "+00:00"))
        return value.astimezone(timezone.utc) if value.tzinfo and value.utcoffset() is not None else None
    except ValueError:
        return None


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


def week_bounds(week_start: str | None, now: datetime | None = None) -> tuple[date, date]:
    now = now or datetime.now(MADRID)
    if now.tzinfo is None:
        now = now.replace(tzinfo=MADRID)
    now = now.astimezone(MADRID)
    if week_start is None:
        monday = now.date() - timedelta(days=now.weekday())
    else:
        try:
            monday = date.fromisoformat(week_start)
        except ValueError as exc:
            raise ValueError("Invalid week") from exc
        if monday.isoformat() != week_start:
            raise ValueError("Invalid week")
        if monday.weekday() != 0:
            raise ValueError("Week must start on Monday")
    return monday, monday + timedelta(days=7)


def build_dashboard(
    activities: list[dict], sync_metadata: dict | None, week_start: str | None,
    now: datetime | None = None, wellness_days: dict | None = None,
) -> dict:
    """`activities` may include the weeks before the selected one; they feed the load comparison."""
    now = now or datetime.now(MADRID)
    if now.tzinfo is None:
        now = now.replace(tzinfo=MADRID)
    now = now.astimezone(MADRID)
    monday, end_exclusive = week_bounds(week_start, now)
    sunday = end_exclusive - timedelta(days=1)
    projected = []
    week_loads, previous_loads = [], []
    history_start = monday - timedelta(days=28)
    for row in activities:
        if not isinstance(row, dict):
            continue
        item = project_activity(row)
        if item["sport"] not in DASHBOARD_SPORTS:
            continue
        day = date.fromisoformat(item["date"])
        load_row = {"day": day, "sport": item["sport"], "document": row.get("document") or {}}
        if history_start <= day < monday:
            previous_loads.append(load_row)
        if not monday <= day < end_exclusive:
            continue
        week_loads.append(load_row)
        projected.append(item)
    projected.sort(
        key=lambda item: (
            item["date"], item["started_at"] is not None,
            item["started_at"] or "", item["id"],
        ),
        reverse=True,
    )

    aggregate = aggregate_activities(projected)
    sports = {sport: aggregate["sports"][sport] for sport in SPORTS}
    dashboard_activities = [
        {key: item[key] for key in (
            "id", "date", "started_at", "sport", "duration_minutes", "distance_km", "has_conflict",
            "training_load", "intensity",
        )}
        for item in projected
    ]
    activity_seen_at = [stamp for item in projected if (stamp := _stamp(item["last_seen_at"]))]
    latest_activity_seen_at = max(activity_seen_at).astimezone(timezone.utc).isoformat() if activity_seen_at else None

    payload = sync_metadata.get("payload") if isinstance(sync_metadata, dict) else None
    if not isinstance(payload, dict):
        payload = {}
    wellness = payload.get("wellness")
    if not isinstance(wellness, dict):
        wellness = {}
    received_at = _stamp(sync_metadata.get("received_at")) if isinstance(sync_metadata, dict) else None
    if received_at is None:
        data_status = "missing"
    else:
        age = (now.astimezone(timezone.utc) - received_at.astimezone(timezone.utc)).total_seconds()
        data_status = "fresh" if 0 <= age <= 86400 else "stale"
    return {
        "week": {"start": monday.isoformat(), "end": sunday.isoformat(),
                 "in_progress": monday <= now.date() <= sunday,
                 "today_incomplete": monday <= now.date() <= sunday},
        "sports": sports, "activities": dashboard_activities,
        "load": weekly_load(week_loads, previous_loads, monday),
        "form": form(wellness_days or {}, min(sunday, now.date())),
        "last_sync_at": received_at.isoformat() if received_at else None,
        "data_status": data_status,
        "latest_activity_seen_at": latest_activity_seen_at,
        "conflicted_activities": aggregate["conflicted_activities"],
        "totals_provisional": aggregate["totals_provisional"],
        "providers": {
            "activity": _provider_view(payload.get("activity_provider_status")),
            "wellness": _provider_view(wellness.get("provider_status")),
        },
    }
