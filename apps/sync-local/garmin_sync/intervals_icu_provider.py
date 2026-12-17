"""intervals.icu as a provider of activities and wellness.

Authentication is the personal API key (HTTP basic auth, user ``API_KEY``); athlete ``0`` means
the owner of the key. Activities that reached intervals.icu from Strava are skipped: intervals.icu
does not hand them out through its API, and Strava's terms forbid third-party analysis of them.
"""
from __future__ import annotations

from datetime import date, datetime
from typing import Any, Callable
from zoneinfo import ZoneInfo

import requests

from .strava_activity_provider import _pace, _sport

INTERVALS_API_URL = "https://intervals.icu/api/v1"


class _IntervalsError(Exception):
    def __init__(self, status: str) -> None:
        super().__init__(status)
        self.status = status


def _number(value: Any) -> float | None:
    if isinstance(value, bool) or value is None:
        return None
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None
    return number if number == number else None


def _first(record: dict[str, Any], *keys: str) -> Any:
    for key in keys:
        if record.get(key) not in (None, ""):
            return record[key]
    return None


class IntervalsIcuProvider:
    """Read activities and wellness days from intervals.icu."""

    name = "intervals"

    def __init__(self, api_key: str, athlete_id: str = "0", timezone_name: str = "Europe/Madrid",
                 api_url: str = INTERVALS_API_URL,
                 http_get: Callable[..., Any] | None = None) -> None:
        self._api_key = (api_key or "").strip()
        self._athlete = (athlete_id or "0").strip() or "0"
        self._timezone = ZoneInfo(timezone_name)
        self._api_url = api_url.rstrip("/")
        self._get = http_get or requests.get

    @property
    def enabled(self) -> bool:
        return bool(self._api_key)

    # ------------------------------------------------------------------ http

    def _request(self, path: str, params: dict[str, Any]) -> Any:
        try:
            response = self._get(f"{self._api_url}{path}", params=params, auth=("API_KEY", self._api_key),
                                 headers={"Accept": "application/json"}, timeout=30)
        except requests.RequestException as exc:
            raise _IntervalsError("network_error") from exc
        if response.status_code in {401, 403}:
            raise _IntervalsError("auth_error")
        if response.status_code != 200:
            raise _IntervalsError("api_error")
        try:
            return response.json()
        except ValueError as exc:
            raise _IntervalsError("invalid_data") from exc

    # ------------------------------------------------------------------ activities

    def fetch_activities(self, start_day: date, end_day: date) -> tuple[list[dict[str, Any]], dict[str, Any]]:
        if not self.enabled:
            return [], {"status": "disabled"}
        try:
            payload = self._request(f"/athlete/{self._athlete}/activities",
                                    {"oldest": start_day.isoformat(), "newest": end_day.isoformat()})
        except _IntervalsError as exc:
            return [], {"status": exc.status}
        if not isinstance(payload, list):
            return [], {"status": "invalid_data"}
        activities, skipped = [], 0
        for record in payload:
            if not isinstance(record, dict):
                continue
            if str(record.get("source") or "").upper() == "STRAVA":
                skipped += 1
                continue
            activity = normalize_activity(record, self._timezone)
            if activity and start_day <= date.fromisoformat(activity["date"]) <= end_day:
                activities.append(activity)
        activities.sort(key=lambda item: (item["started_at"], item["id"]))
        status: dict[str, Any] = {"status": "ok", "records_received": len(activities)}
        if skipped:
            status["skipped_strava_sourced"] = skipped
        return activities, status

    # ------------------------------------------------------------------ wellness

    def fetch_wellness(self, dates: list[date]) -> tuple[dict[str, dict[str, Any]], dict[str, Any]]:
        """Wellness per ISO date, in the shape the wellness resolver expects."""
        if not self.enabled:
            return {}, {"status": "disabled"}
        if not dates:
            return {}, {"status": "ok", "records_received": 0}
        try:
            payload = self._request(f"/athlete/{self._athlete}/wellness",
                                    {"oldest": min(dates).isoformat(), "newest": max(dates).isoformat()})
        except _IntervalsError as exc:
            return {}, {"status": exc.status}
        if not isinstance(payload, list):
            return {}, {"status": "invalid_data"}
        wanted = {day.isoformat() for day in dates}
        days = {}
        for record in payload:
            if isinstance(record, dict) and str(record.get("id"))[:10] in wanted:
                normalized = normalize_wellness(record)
                if normalized:
                    days[str(record["id"])[:10]] = normalized
        return days, {"status": "ok", "records_received": len(days)}


_SPORT_ALIASES = {"virtualride": "VirtualRide", "gravelride": "GravelRide", "mountainbikeride": "MountainBikeRide",
                  "weighttraining": "WeightTraining"}


def normalize_activity(record: dict[str, Any], local_timezone: ZoneInfo) -> dict[str, Any] | None:
    activity_id = str(record.get("id") or "").strip()
    local_text = str(record.get("start_date_local") or "")
    duration = _number(_first(record, "elapsed_time", "moving_time"))
    if not activity_id or len(local_text) < 10 or not duration or duration <= 0:
        return None
    try:
        local_start = datetime.fromisoformat(local_text.replace("Z", ""))
    except ValueError:
        return None
    if local_start.tzinfo is None:
        local_start = local_start.replace(tzinfo=local_timezone)
    sport_type = str(record.get("type") or "Workout")
    sport = _sport(sport_type)
    distance_m = _number(record.get("distance")) or 0.0
    km = round(distance_m / 1000, 2)
    activity: dict[str, Any] = {
        "id": f"intervals:{activity_id}",
        "source": "intervals",
        "source_activity_id": activity_id,
        "date": local_start.date().isoformat(),
        "local_date": local_start.date().isoformat(),
        "started_at": local_start.isoformat(),
        "time_context": getattr(local_timezone, "key", str(local_timezone)),
        "name": str(record.get("name") or "Actividad intervals.icu"),
        "sport": sport,
        "type": sport_type,
        "km": km,
        "duration_s": round(duration),
        "hours": round(duration / 3600, 2),
    }
    utc_text = record.get("start_date")
    if isinstance(utc_text, str) and utc_text:
        try:
            utc = datetime.fromisoformat(utc_text.replace("Z", "+00:00"))
            if utc.tzinfo is not None:
                activity["started_at_utc"] = utc.isoformat()
        except ValueError:
            pass
    if km > 0:
        moving = _number(record.get("moving_time")) or duration
        activity["pace"] = _pace(km, moving)
        activity["avg_speed_kmh"] = round(km / (moving / 3600), 1)
    fields = {
        "avg_hr": ("average_heartrate", "icu_average_hr"),
        "max_hr": ("max_heartrate", "icu_max_hr"),
        "avg_power": ("icu_average_watts", "average_watts"),
        "normalized_power": ("icu_weighted_avg_watts", "weighted_average_watts"),
        "max_power": ("max_watts", "icu_max_watts"),
        "training_load": ("icu_training_load", "training_load"),
        "elevation_gain_m": ("total_elevation_gain", "icu_elevation_gain"),
        "calories": ("calories",),
        "intensity_factor": ("icu_intensity",),
        "ftp_at_activity": ("icu_ftp",),
        "rolling_ftp": ("icu_rolling_ftp",),
        "lap_count": ("icu_lap_count",),
    }
    for output, keys in fields.items():
        value = _number(_first(record, *keys))
        if value is not None and value > 0:
            activity[output] = round(value, 2) if output == "intensity_factor" else round(value)
    for output, key in (("decoupling_pct", "decoupling"), ("efficiency_factor", "icu_efficiency_factor")):
        value = _number(record.get(key))
        if value is not None:
            activity[output] = round(value, 2)
    if record.get("race") is True:
        activity["race"] = True
    if activity.get("intensity_factor", 0) > 3:  # intervals.icu reports it as a percentage
        activity["intensity_factor"] = round(activity["intensity_factor"] / 100, 2)
    if record.get("trainer") is True or sport_type.lower().startswith("virtual"):
        activity["indoor"] = True
    device = _first(record, "device_name")
    if device:
        activity["source_device"] = str(device)
    external = _first(record, "external_id")
    if external:
        activity["external_id"] = str(external)
    return activity


def normalize_wellness(record: dict[str, Any]) -> dict[str, Any]:
    """Map one intervals.icu wellness day; accepts camelCase and snake_case field names."""
    day = str(record.get("id"))[:10]
    out: dict[str, Any] = {}
    resting = _number(_first(record, "restingHR", "resting_hr"))
    if resting:
        out["resting_hr"] = {"value": round(resting), "unit": "bpm", "observed_at": day}
    hrv = _number(_first(record, "hrv", "hrvRMSSD"))
    if hrv:
        out["hrv"] = {"value": round(hrv, 1), "unit": "ms", "observed_at": day}
    sleep_secs = _number(_first(record, "sleepSecs", "sleep_secs"))
    if sleep_secs:
        sleep: dict[str, Any] = {"total_minutes": round(sleep_secs / 60), "times_unavailable": True}
        score = _number(_first(record, "sleepScore", "sleep_score"))
        if score:
            sleep["score"] = round(score)
        out["sleep"] = sleep
    vo2 = _number(record.get("vo2max"))
    if vo2:
        out["vo2max"] = {"value": round(vo2, 1), "observed_at": day}
    sleeping_hr = _number(record.get("avgSleepingHR"))
    if sleeping_hr and "sleep" in out:
        out["sleep"]["avg_hr"] = round(sleeping_hr)
    steps = _number(record.get("steps"))
    if steps:
        out["steps"] = {"value": round(steps), "observed_at": day}
    ctl, atl = _number(record.get("ctl")), _number(record.get("atl"))
    for name, value in (("ctl", ctl), ("atl", atl)):
        if value is not None:
            out[name] = {"value": round(value, 1), "observed_at": day}
    if ctl is not None and atl is not None:
        out["tsb"] = {"value": round(ctl - atl, 1), "observed_at": day}
    return out
