"""Two-way goal sync between trAIner and the athlete's intervals.icu calendar (Stage 4).

* Export: goals the athlete explicitly confirmed (``intervals_export = pending`` on the backend)
  are written to intervals.icu as RACE_A/B/C. Nothing else is ever written.
* Import: RACE_A/B/C events already on the intervals.icu calendar become goals on the backend.

Runs on the Mac because the intervals.icu key stays local. Disabled unless GOALS_SYNC_ENABLED.
"""
from __future__ import annotations

import os
from datetime import date, timedelta
from typing import Any, Callable

import httpx

from .intervals_icu_provider import IntervalsIcuProvider

IMPORT_LOOKAHEAD_DAYS = 400


def enabled() -> bool:
    return os.getenv("GOALS_SYNC_ENABLED", "0").strip().lower() in {"1", "true", "yes", "on"}


def run_goals_sync(
    provider: IntervalsIcuProvider, api_url: str, headers: dict[str, str], *,
    today: date | None = None, client_get: Callable[..., Any] | None = None,
    client_post: Callable[..., Any] | None = None,
) -> dict[str, Any]:
    get = client_get or httpx.get
    post = client_post or httpx.post
    summary: dict[str, Any] = {"exported": 0, "export_failed": 0, "imported": 0, "import_errors": 0}
    if not provider.enabled:
        return {**summary, "status": "disabled"}

    pending = get(f"{api_url}/goals/intervals-exports", headers=headers, timeout=30)
    if pending.status_code == 404:
        return {**summary, "status": "backend_disabled"}
    pending.raise_for_status()
    for goal in pending.json().get("goals", []):
        event_id, status = provider.create_race(goal)
        result = post(f"{api_url}/goals/{goal['id']}/intervals-export",
                      json={"ok": status == "ok", "intervals_event_id": event_id}, headers=headers, timeout=30)
        result.raise_for_status()
        summary["exported" if status == "ok" else "export_failed"] += 1

    today = today or date.today()
    races, status = provider.fetch_races(today, today + timedelta(days=IMPORT_LOOKAHEAD_DAYS))
    if status.get("status") != "ok":
        return {**summary, "status": f"import_{status.get('status')}"}
    if races:
        response = post(f"{api_url}/goals/import-intervals", json={"races": races[:50]}, headers=headers, timeout=60)
        response.raise_for_status()
        body = response.json()
        summary["imported"] = len(body.get("imported", []))
        summary["import_errors"] = len(body.get("errors", []))
    return {**summary, "status": "ok"}
