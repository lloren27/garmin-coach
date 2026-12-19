"""Garmin laps on recent runs, so the backend can read a running calibration test (Stage 5).

The 30-minute test is measured on its last 20 minutes and the 5 km test on its own lap, even when the
warm-up is recorded in the same activity. Laps never change once recorded, so they are cached by
activity id and each sync asks Garmin only for a few new runs. Disabled unless RUN_LAPS_ENABLED;
any Garmin failure leaves the activity without laps and never breaks the sync.
"""
from __future__ import annotations

import json
import os
from datetime import date, timedelta
from pathlib import Path
from typing import Any

DAYS = 14
MIN_MINUTES, MAX_MINUTES = 20, 150
MAX_FETCH_PER_SYNC = 8
MAX_LAPS = 60
DEFAULT_CACHE = "~/Library/Application Support/Garmin Coach/run-laps-cache.json"


def enabled() -> bool:
    return os.getenv("RUN_LAPS_ENABLED", "0").strip().lower() in {"1", "true", "yes", "on"}


def cache_path() -> Path:
    return Path(os.getenv("RUN_LAPS_CACHE", DEFAULT_CACHE)).expanduser()


def _number(value: Any) -> float | None:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    return float(value)


def compact_laps(splits: Any) -> list[dict[str, Any]]:
    """Garmin lapDTOs as [{duration_s, distance_m, avg_hr, elevation_gain_m}], in order."""
    raw = splits.get("lapDTOs") if isinstance(splits, dict) else None
    out = []
    for lap in raw if isinstance(raw, list) else []:
        if not isinstance(lap, dict):
            continue
        duration = _number(lap.get("movingDuration")) or _number(lap.get("duration"))
        distance = _number(lap.get("distance"))
        if not duration or duration <= 0 or distance is None or distance < 0:
            continue
        item = {"duration_s": round(duration, 1), "distance_m": round(distance, 1)}
        hr = _number(lap.get("averageHR"))
        if hr and 30 <= hr <= 230:
            item["avg_hr"] = round(hr)
        elevation = _number(lap.get("elevationGain"))
        if elevation is not None and elevation >= 0:
            item["elevation_gain_m"] = round(elevation, 1)
        out.append(item)
    return out[:MAX_LAPS]


def _load(path: Path) -> dict[str, Any]:
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}


def _save(path: Path, data: dict[str, Any]) -> None:
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp = path.with_suffix(".tmp")
        tmp.write_text(json.dumps(data), encoding="utf-8")
        tmp.replace(path)
    except OSError:
        pass


def candidates(activities: list[dict[str, Any]], today: date) -> list[dict[str, Any]]:
    """Garmin runs of the last DAYS days lasting 20 to 150 minutes, newest first."""
    out = []
    for activity in activities:
        if activity.get("source") != "garmin" or activity.get("sport") != "running" or not activity.get("id"):
            continue
        try:
            day = date.fromisoformat(str(activity.get("date"))[:10])
        except ValueError:
            continue
        minutes = (_number(activity.get("duration_s")) or 0) / 60
        if 0 <= (today - day).days <= DAYS and MIN_MINUTES <= minutes <= MAX_MINUTES:
            out.append(activity)
    return sorted(out, key=lambda a: str(a.get("date")), reverse=True)


def attach(client: Any, activities: list[dict[str, Any]], today: date, *, path: Path | None = None) -> dict[str, Any]:
    """Add ``laps`` to recent Garmin runs (in place). Returns counts for the sync status."""
    status = {"cached": 0, "fetched": 0, "failed": 0}
    if not enabled():
        return {"status": "disabled"}
    path = path or cache_path()
    cache = _load(path)
    keep_from = (today - timedelta(days=DAYS + 7)).isoformat()
    changed = False
    fetched = 0
    for activity in candidates(activities, today):
        key = str(activity["id"])
        entry = cache.get(key)
        if isinstance(entry, dict) and isinstance(entry.get("laps"), list):
            if entry["laps"]:
                activity["laps"] = entry["laps"]
            status["cached"] += 1
            continue
        if fetched >= MAX_FETCH_PER_SYNC:
            continue
        fetched += 1
        try:
            laps = compact_laps(client.get_activity_splits(key))
        except Exception:  # noqa: BLE001 - Garmin failures must not break the sync
            status["failed"] += 1
            continue
        cache[key] = {"date": str(activity.get("date"))[:10], "laps": laps}
        changed = True
        status["fetched"] += 1
        if laps:
            activity["laps"] = laps
    stale = [k for k, v in cache.items() if not isinstance(v, dict) or str(v.get("date") or "") < keep_from]
    for key in stale:
        cache.pop(key, None)
        changed = True
    if changed:
        _save(path, cache)
    return {"status": "ok", **status}
