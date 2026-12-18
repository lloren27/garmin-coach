"""Write the plan's cycling workouts to the athlete's intervals.icu calendar.

From there intervals.icu sends them to Garmin Connect and Zwift when the athlete connected them.
The backend decides what to write (upcoming planned cycling sessions, as ZWO) and what to remove;
this module only talks to intervals.icu and reports back. Disabled unless WORKOUTS_SYNC_ENABLED.
"""
from __future__ import annotations

import os
from typing import Any, Callable

import httpx

from .intervals_icu_provider import IntervalsIcuProvider


def enabled() -> bool:
    return os.getenv("WORKOUTS_SYNC_ENABLED", "0").strip().lower() in {"1", "true", "yes", "on"}


def run_workouts_sync(provider: IntervalsIcuProvider, api_url: str, headers: dict[str, str], *,
                      client_get: Callable[..., Any] | None = None,
                      client_post: Callable[..., Any] | None = None) -> dict[str, Any]:
    get = client_get or httpx.get
    post = client_post or httpx.post
    summary: dict[str, Any] = {"pushed": 0, "deleted": 0}
    if not provider.enabled:
        return {**summary, "status": "disabled"}
    response = get(f"{api_url}/training-plan/intervals-workouts", headers=headers, timeout=30)
    if response.status_code == 404:
        return {**summary, "status": "backend_disabled"}
    response.raise_for_status()
    plan = response.json()
    upserts = [item for item in plan.get("upsert", []) if isinstance(item, dict) and isinstance(item.get("event"), dict)]
    deletes = [item for item in plan.get("delete", []) if isinstance(item, dict) and item.get("event_id")]
    pushed, deleted = [], []
    status = "ok"
    if upserts:
        ids, status = provider.upsert_workouts([item["event"] for item in upserts])
        if status == "ok":
            for item in upserts:
                event_id = ids.get(str(item["event"].get("external_id")))
                if event_id:
                    pushed.append({"session_id": item["session_id"], "event_id": event_id, "hash": item["hash"]})
    if deletes and status == "ok":
        status = provider.delete_events([str(item["event_id"]) for item in deletes])
        if status == "ok":
            deleted = [item["session_id"] for item in deletes]
    if pushed or deleted:
        result = post(f"{api_url}/training-plan/intervals-workouts", json={"pushed": pushed, "deleted": deleted},
                      headers=headers, timeout=30)
        result.raise_for_status()
    return {"pushed": len(pushed), "deleted": len(deleted), "status": status}
