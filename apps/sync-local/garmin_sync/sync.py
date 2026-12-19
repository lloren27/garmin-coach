from __future__ import annotations

import json
import os
from contextvars import ContextVar
from collections import defaultdict
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from statistics import median
from typing import Any
from zoneinfo import ZoneInfo

import httpx
from dotenv import load_dotenv
from garminconnect import Garmin

from .activity_merge import merge_activities, merge_by_order
from .intervals_icu_provider import IntervalsIcuProvider
from . import run_laps, training_load
from .provider_registry import activity_order, capabilities, load_order, wellness_order, wellness_policy
from .running_analytics import enrich_running_load
from .strava_activity_provider import StravaActivityProvider, StravaTokenStore
from .wellness_resolver import resolve_wellness
from .zepp_activity_provider import ZeppActivityProvider
from .zepp_provider import ZeppProvider


load_dotenv(Path(__file__).resolve().parents[3] / ".env")

TOKENSTORE = Path(os.getenv("GARMINTOKENS", "~/.garminconnect")).expanduser()
STRAVA_TOKENSTORE = Path(
    os.getenv(
        "STRAVA_TOKEN_FILE",
        "~/Library/Application Support/Garmin Coach/strava-tokens.json",
    )
).expanduser()
API_URL = os.getenv("GARMIN_COACH_API_URL", "http://127.0.0.1:8000").rstrip("/")
SYNC_SECRET = os.getenv("SYNC_SECRET", "")
MADRID_TZ = ZoneInfo("Europe/Madrid")
TODAY = datetime.now(MADRID_TZ).date()
START_DATE = TODAY - timedelta(days=120)
LAST_7 = TODAY - timedelta(days=6)
LAST_28 = TODAY - timedelta(days=27)
LAST_56 = TODAY - timedelta(days=55)
MARATHON_DATE = date(2026, 11, 8)
_INITIAL_TODAY = TODAY
_SYNC_NOW = ContextVar('sync_now', default=None)


def _now() -> datetime:
    return _SYNC_NOW.get() or datetime.now(MADRID_TZ)


def _today() -> date:
    # Keep old test/consumer overrides compatible, without freezing long-lived workers.
    return _SYNC_NOW.get().date() if _SYNC_NOW.get() else (TODAY if TODAY != _INITIAL_TODAY else _now().date())


def parse_date(value: str | None) -> date | None:
    if not value:
        return None
    return datetime.fromisoformat(value[:10]).date()


def activity_type(activity: dict[str, Any]) -> str:
    raw = activity.get("activityType")
    if isinstance(raw, dict):
        return str(raw.get("typeKey") or raw.get("parentTypeKey") or "").lower()
    return str(raw or "").lower()


def is_run(activity: dict[str, Any]) -> bool:
    return sport(activity) == "running"


def sport(activity: dict[str, Any]) -> str:
    activity_type_value = activity.get("activityType")
    kinds = []
    if isinstance(activity_type_value, dict):
        kinds = [str(activity_type_value.get(key) or "").strip().lower()
                 for key in ("typeKey", "parentTypeKey")]
    else:
        kinds = [str(activity_type_value or "").strip().lower()]
    multisport = {"multisport", "multi_sport", "triathlon", "duathlon", "brick"}
    running = {"running", "trail_running", "track_running", "treadmill_running", "run"}
    cycling = {"cycling", "road_biking", "mountain_biking", "gravel_cycling", "indoor_cycling",
               "virtual_ride", "bike", "cycling_virtual"}
    swimming = {"lap_swimming", "open_water_swimming", "swimming", "pool_swimming"}
    strength = {"strength_training", "strength"}
    for kind in kinds:
        if kind in multisport:
            return "multisport"
        if kind in running:
            return "running"
        if kind in cycling:
            return "cycling"
        if kind in swimming:
            return "swimming"
        if kind in strength:
            return "strength"
    return "other"


def number(*values: Any) -> float | None:
    for value in values:
        if isinstance(value, (int, float)) and not isinstance(value, bool):
            return float(value)
    return None


def pace(distance_km: float, duration_s: float) -> str:
    seconds = int(round(duration_s / distance_km))
    minutes, secs = divmod(seconds, 60)
    return f"{minutes}:{secs:02d}/km"


def hours(seconds: float) -> float:
    return round(seconds / 3600, 2)


def safe_call(label: str, func: Any, *args: Any) -> Any:
    try:
        return func(*args)
    except Exception as exc:
        return {"_unavailable": label, "error": str(exc)}


def get_activities(client: Garmin) -> list[dict[str, Any]]:
    activities: list[dict[str, Any]] = []
    start = 0
    limit = 100
    while start < 500:
        chunk = client.get_activities(start, limit)
        if not chunk:
            break
        activities.extend(chunk)
        oldest = parse_date(chunk[-1].get("startTimeLocal") or chunk[-1].get("startTimeGMT"))
        if len(chunk) < limit or (oldest and oldest < (_today() - timedelta(days=120))):
            break
        start += limit
    return activities


def normalize_activities(activities: list[dict[str, Any]]) -> list[dict[str, Any]]:
    normalized = []
    for activity in activities:
        local_date = _activity_local_date(activity)
        run_date = (date.fromisoformat(local_date) if local_date else
                    parse_date(activity.get('startTimeLocal') or activity.get('startTimeGMT')))
        distance_m = number(activity.get("distance"), activity.get("sumDistance"))
        duration_s = number(activity.get("duration"), activity.get("movingDuration"))
        if not run_date or not duration_s or duration_s < 300:
            continue
        distance_km = round((distance_m or 0) / 1000, 2)
        normalized.append(compact_activity(activity, run_date, distance_km, duration_s,
            activity_started_at(activity), started_at_utc=_activity_started_at_utc(activity),
            local_date=local_date, time_context=MADRID_TZ.key if local_date else None))
    return sorted(normalized, key=lambda item: (item.get("started_at", item["date"]), item["id"]))


def activity_started_at(activity: dict[str, Any]) -> str:
    local = activity.get("startTimeLocal")
    gmt = activity.get("startTimeGMT")
    raw = local or gmt
    if not isinstance(raw, str) or not raw:
        return ""
    try:
        started = datetime.fromisoformat(raw.replace("Z", "+00:00"))
    except ValueError:
        return ""
    if started.tzinfo is None:
        started = started.replace(tzinfo=MADRID_TZ if local else timezone.utc)
    return started.astimezone(MADRID_TZ).isoformat()


def _activity_local_date(activity: dict[str, Any]) -> str | None:
    local = activity.get('startTimeLocal')
    if isinstance(local, str) and local:
        try:
            return date.fromisoformat(local[:10]).isoformat()
        except ValueError:
            return None
    gmt = activity.get('startTimeGMT')
    if not isinstance(gmt, str) or not gmt:
        return None
    try:
        parsed = datetime.fromisoformat(gmt.replace('Z', '+00:00'))
    except ValueError:
        return None
    if parsed.tzinfo is None or parsed.utcoffset() is None:
        return None
    return parsed.astimezone(MADRID_TZ).date().isoformat()


def _activity_started_at_utc(activity: dict[str, Any]) -> str | None:
    raw = activity.get('startTimeGMT')
    if not isinstance(raw, str) or not raw:
        return None
    try:
        parsed = datetime.fromisoformat(raw.replace('Z', '+00:00'))
    except ValueError:
        return None
    if parsed.tzinfo is None or parsed.utcoffset() is None:
        return None
    return parsed.astimezone(timezone.utc).isoformat()


def compact_activity(
    activity: dict[str, Any],
    activity_date: date,
    distance_km: float,
    duration_s: float,
    started_at: str = "",
    *, started_at_utc: str | None = None, local_date: str | None = None,
    time_context: str | None = None,
) -> dict[str, Any]:
    item = {
        "id": str(activity.get("activityId") or ""),
        "source": "garmin",
        "date": activity_date.isoformat(),
        "started_at": started_at,
        "name": activity.get("activityName") or activity_type(activity) or "Activity",
        "sport": sport(activity),
        "type": activity_type(activity),
        "km": distance_km,
        "duration_s": round(duration_s),
        "hours": hours(duration_s),
        "avg_hr": activity.get("averageHR") or activity.get("avgHR"),
        "max_hr": activity.get("maxHR"),
        "training_effect": activity.get("aerobicTrainingEffect") or activity.get("trainingEffect"),
        "anaerobic_training_effect": activity.get("anaerobicTrainingEffect"),
        "training_load": activity.get("activityTrainingLoad") or activity.get("trainingLoad"),
        "calories": activity.get("calories"),
        "elevation_gain_m": activity.get("elevationGain"),
        "avg_power": activity.get("averagePower") or activity.get("avgPower"),
        "normalized_power": activity.get("normPower") or activity.get("normalizedPower"),
        "max_power": activity.get("maxPower"),
        # Best 20-min mean power of the ride (Garmin summary); the goal planner checks the FTP with it.
        "best_20min_power": activity.get("maxAvgPower_1200"),
    }
    if started_at_utc:
        item['started_at_utc'] = started_at_utc
    if local_date:
        item['local_date'] = local_date
    if time_context:
        item['time_context'] = time_context
    if distance_km > 0:
        item["pace"] = pace(distance_km, duration_s)
        item["avg_speed_kmh"] = round(distance_km / (duration_s / 3600), 1)
    return item


def summarize(activities: list[dict[str, Any]], profile: dict[str, Any] | None = None) -> dict[str, Any]:
    return summarize_normalized(normalize_activities(activities), profile)


def summarize_normalized(activities: list[dict[str, Any]], profile: dict[str, Any] | None = None) -> dict[str, Any]:
    normalized = list(activities)
    normalized, running_load = enrich_running_load(normalized, profile, _today())
    runs = [activity for activity in normalized if activity["sport"] == "running" and activity["km"] >= 1]

    by_week: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for run in runs:
        day = date.fromisoformat(run["date"])
        monday = day - timedelta(days=day.weekday())
        by_week[monday.isoformat()].append(run)

    runs_28 = [run for run in runs if date.fromisoformat(run["date"]) >= (_today() - timedelta(days=27))]
    runs_56 = [run for run in runs if date.fromisoformat(run["date"]) >= (_today() - timedelta(days=55))]
    longest = sorted(runs, key=lambda run: run["km"], reverse=True)[:8]

    return {
        "runs_count_120d": len(runs),
        "runs_count_28d": len(runs_28),
        "km_28d": round(sum(run["km"] for run in runs_28), 1),
        "km_56d": round(sum(run["km"] for run in runs_56), 1),
        "avg_weekly_km_8w": round(sum(run["km"] for run in runs_56) / 8, 1),
        "median_run_km_56d": round(median([run["km"] for run in runs_56]), 1) if runs_56 else 0,
        "longest_120d": longest,
        "weekly": [
            {
                "week": week,
                "runs": len(items),
                "km": round(sum(item["km"] for item in items), 1),
                "long_run_km": max(item["km"] for item in items),
            }
            for week, items in sorted(by_week.items())
        ],
        # Keep the whole 120-day normalized window so sport-specific "latest"
        # queries (for example a bike ride not present among the last 25 items)
        # can be resolved without silently narrowing coverage.
        "activities": normalized,
        "today": summarize_today(normalized),
        "week": summarize_current_week(normalized),
        "sports": {
            "running": summarize_sport(normalized, "running"),
            "cycling": summarize_sport(normalized, "cycling"),
            "strength": summarize_sport(normalized, "strength"),
        },
        "fatigue": summarize_fatigue(normalized),
        "running_load": running_load,
        "next_workout": recommend_next_workout(normalized, running_load),
    }


def summarize_today(activities: list[dict[str, Any]]) -> dict[str, Any]:
    todays = [activity for activity in activities if activity["date"] == _today().isoformat()]
    return {
        "date": _today().isoformat(),
        "activities": todays,
        "training_minutes": round(sum(activity["duration_s"] for activity in todays) / 60),
        "km": round(sum(activity["km"] for activity in todays), 1),
    }


def summarize_current_week(activities: list[dict[str, Any]]) -> dict[str, Any]:
    monday = _today() - timedelta(days=_today().weekday())
    current = [activity for activity in activities if date.fromisoformat(activity["date"]) >= monday]
    by_sport: dict[str, dict[str, Any]] = {}
    for name in ("running", "cycling", "strength"):
        items = [activity for activity in current if activity["sport"] == name]
        by_sport[name] = {
            "sessions": len(items),
            "km": round(sum(activity["km"] for activity in items), 1),
            "hours": round(sum(activity["duration_s"] for activity in items) / 3600, 1),
        }
    return {
        "start": monday.isoformat(),
        "activities": len(current),
        "km": round(sum(activity["km"] for activity in current), 1),
        "hours": round(sum(activity["duration_s"] for activity in current) / 3600, 1),
        "by_sport": by_sport,
    }


def summarize_sport(activities: list[dict[str, Any]], sport_name: str) -> dict[str, Any]:
    items = [activity for activity in activities if activity["sport"] == sport_name]
    recent_7 = [activity for activity in items if date.fromisoformat(activity["date"]) >= (_today() - timedelta(days=6))]
    recent_28 = [activity for activity in items if date.fromisoformat(activity["date"]) >= (_today() - timedelta(days=27))]
    latest = items[-1] if items else None
    longest = max(items, key=lambda activity: activity["km"], default=None)
    return {
        "sessions_120d": len(items),
        "sessions_7d": len(recent_7),
        "sessions_28d": len(recent_28),
        "km_7d": round(sum(activity["km"] for activity in recent_7), 1),
        "km_28d": round(sum(activity["km"] for activity in recent_28), 1),
        "hours_7d": round(sum(activity["duration_s"] for activity in recent_7) / 3600, 1),
        "hours_28d": round(sum(activity["duration_s"] for activity in recent_28) / 3600, 1),
        "latest": latest,
        "longest": longest,
    }


def summarize_fatigue(activities: list[dict[str, Any]]) -> dict[str, Any]:
    recent_7 = [activity for activity in activities if date.fromisoformat(activity["date"]) >= (_today() - timedelta(days=6))]
    recent_28 = [activity for activity in activities if date.fromisoformat(activity["date"]) >= (_today() - timedelta(days=27))]
    hours_7 = sum(activity["duration_s"] for activity in recent_7) / 3600
    weekly_avg_28 = (sum(activity["duration_s"] for activity in recent_28) / 3600) / 4
    ratio = round(hours_7 / weekly_avg_28, 2) if weekly_avg_28 else 0
    hard_sessions = [
        activity
        for activity in recent_7
        if number(activity.get("training_effect")) and number(activity.get("training_effect")) >= 3.0
    ]
    active_dates = {activity["date"] for activity in recent_7}
    days_since_rest = 0
    day = _today()
    while day.isoformat() in active_dates:
        days_since_rest += 1
        day -= timedelta(days=1)
    score = 0
    score += 2 if ratio > 1.35 else 1 if ratio > 1.15 else 0
    score += 2 if len(hard_sessions) >= 3 else 1 if len(hard_sessions) == 2 else 0
    score += 1 if days_since_rest >= 4 else 0
    level = "alta" if score >= 4 else "media" if score >= 2 else "baja"
    return {
        "level": level,
        "score": score,
        "hours_7d": round(hours_7, 1),
        "weekly_avg_hours_28d": round(weekly_avg_28, 1),
        "acute_chronic_ratio": ratio,
        "hard_sessions_7d": len(hard_sessions),
        "days_since_rest": days_since_rest,
    }


def recommend_next_workout(
    activities: list[dict[str, Any]],
    running_load: dict[str, Any] | None = None,
) -> dict[str, str]:
    fatigue = summarize_fatigue(activities)
    running_load = running_load or {}
    latest_running = running_load.get("latest") or {}
    latest_load = number(latest_running.get("load")) or 0
    if running_load.get("acwr_status") == "pico_alto" or (
        latest_running.get("date") == _today().isoformat() and latest_load >= 120
    ):
        return {
            "title": "Descanso o rodaje regenerativo",
            "details": "Descanso o 30-45 min muy facil, sin series ni tempo.",
            "reason": "La carga cardiovascular reciente de running pide asimilacion.",
        }
    if running_load.get("acwr_status") == "elevada":
        return {
            "title": "Rodaje facil",
            "details": "40-55 min muy comodos, sin convertirlo en tempo.",
            "reason": "La carga running de 7 dias ha subido frente a la base de 28 dias.",
        }
    weekday = _today().weekday()
    if fatigue["level"] == "alta":
        return {
            "title": "Rodaje regenerativo o descanso",
            "details": "30-45 min muy facil, movilidad y nada de apretar.",
            "reason": "La carga reciente sale alta.",
        }
    if weekday in {0, 4}:
        return {
            "title": "Descanso o fuerza ligera",
            "details": "Core, movilidad y fuerza tecnica 30-40 min.",
            "reason": "Dia util para absorber carga.",
        }
    if weekday == 1:
        return {
            "title": "Calidad corta",
            "details": "10-12 km con 5 x 1 km a 4:45-4:55/km, recuperando 2 min suave.",
            "reason": "Mantiene chispa sin convertir la semana en una carrera.",
        }
    if weekday == 3:
        return {
            "title": "Ritmo maraton",
            "details": "12-14 km con 2-3 bloques a 5:12-5:20/km.",
            "reason": "Especifico para Malaga y sub-3:40.",
        }
    if weekday == 6:
        return {
            "title": "Tirada larga",
            "details": "Progresar la tirada larga sin subir mas de 2-3 km respecto a la anterior.",
            "reason": "La limitacion actual es resistencia especifica.",
        }
    return {
        "title": "Rodaje facil",
        "details": "45-60 min a 5:55-6:30/km. Opcional 6 progresivos.",
        "reason": "Suma base y deja margen para la siguiente sesion clave.",
    }


def compact_wellness(client: Garmin) -> dict[str, Any]:
    daily = safe_call("daily_summary", client.get_user_summary, _today().isoformat())
    sleep = safe_call("sleep", client.get_sleep_data, _today().isoformat())
    hrv = safe_call("hrv", client.get_hrv_data, _today().isoformat())
    readiness = safe_call("training_readiness", client.get_training_readiness, _today().isoformat())
    training_status = safe_call("training_status", client.get_training_status, _today().isoformat())
    body_battery = safe_call("body_battery", client.get_body_battery, _today().isoformat(), _today().isoformat())
    body_battery_events = safe_call("body_battery_events", client.get_body_battery_events, _today().isoformat())
    calories = safe_call("calories", client.get_calories_daily, (_today() - timedelta(days=6)).isoformat(), _today().isoformat())
    stress = safe_call("stress", client.get_stress_data, _today().isoformat())
    all_day_stress = safe_call("all_day_stress", client.get_all_day_stress, _today().isoformat())
    respiration = safe_call("respiration", client.get_respiration_data, _today().isoformat())
    spo2 = safe_call("spo2", client.get_spo2_data, _today().isoformat())
    rhr = safe_call("resting_hr", client.get_rhr_day, _today().isoformat())
    rhr_range = safe_call("resting_hr_range", client.get_rhr_daily, (_today() - timedelta(days=6)).isoformat(), _today().isoformat())
    intensity = safe_call("intensity_minutes", client.get_intensity_minutes_data, _today().isoformat())
    weekly_intensity = safe_call("weekly_intensity_minutes", client.get_weekly_intensity_minutes, (_today() - timedelta(days=6)).isoformat(), _today().isoformat())
    stats = safe_call("stats", client.get_stats, _today().isoformat())
    stats_body = safe_call("stats_and_body", client.get_stats_and_body, _today().isoformat())
    body_composition = safe_call("body_composition", client.get_body_composition, (_today() - timedelta(days=27)).isoformat(), _today().isoformat())
    user_profile = safe_call("user_profile", client.get_user_profile)

    return {
        "daily": compact_daily(daily),
        "sleep": compact_sleep(sleep),
        "hrv": compact_hrv(hrv),
        "training_readiness": compact_readiness(readiness),
        "training_status": compact_training_status(training_status),
        "body_battery": compact_body_battery(body_battery, body_battery_events),
        "calories": compact_calories(calories, daily),
        "stress": compact_stress(stress, all_day_stress),
        "respiration": compact_respiration(respiration),
        "spo2": compact_spo2(spo2),
        "resting_hr": compact_resting_hr(rhr, rhr_range),
        "intensity_minutes": compact_intensity_minutes(intensity, weekly_intensity),
        "body": compact_body(stats_body, body_composition),
        "garmin_profile": compact_user_profile(user_profile),
        "stats": compact_stats(stats),
    }


def collect_wellness_history(
    client: Garmin,
    dates: list[date],
    zepp_provider: ZeppProvider,
    timezone_name: str,
    intervals_provider: IntervalsIcuProvider | None = None,
    computed_load: dict[date, dict[str, float]] | None = None,
) -> dict[str, Any]:
    ordered_dates = sorted(dates)
    garmin_days = {
        day.isoformat(): compact_garmin_wellness(client, day, timezone_name)
        for day in ordered_dates
    }
    try:
        zepp_results, provider_status = zepp_provider.fetch_days(ordered_dates)
    except Exception:
        zepp_results, provider_status = {}, {'status': 'api_error'}
    zepp_days = {
        day.isoformat(): _zepp_result_data(zepp_results.get(day.isoformat()))
        for day in ordered_dates
    }
    intervals_days: dict[str, Any] = {}
    intervals_status: dict[str, Any] = {"status": "disabled"}
    extra_dates = _intervals_wellness_dates(ordered_dates)
    if intervals_provider is not None and intervals_provider.enabled:
        try:
            intervals_days, intervals_status = intervals_provider.fetch_wellness(sorted(extra_dates + ordered_dates))
        except Exception:
            intervals_days, intervals_status = {}, {"status": "api_error"}
    trainer_days = training_load.wellness_days(computed_load or {}, extra_dates + ordered_dates)
    policy = wellness_policy(wellness_order(), load_order())
    history = {
        day_text: {
            "effective": resolve_wellness(garmin_days[day_text], zepp_days[day_text], day_text,
                                          others={"intervals": intervals_days.get(day_text),
                                                  "trainer": trainer_days.get(day_text)}, policy=policy),
        }
        for day_text in garmin_days
    }
    # One intervals.icu call covers weeks of wellness, and our own load series covers the same
    # window: older days enter the history from them alone, so the coach and the web get a
    # baseline (and CTL a week ago) without asking Garmin or Zepp day by day.
    for day in extra_dates:
        day_text = day.isoformat()
        if (day_text in intervals_days or day_text in trainer_days) and day_text not in history:
            effective = resolve_wellness({}, {}, day_text,
                                         others={"intervals": intervals_days.get(day_text),
                                                 "trainer": trainer_days.get(day_text)},
                                         policy=policy)
            if len(effective) > 1:
                history[day_text] = {"effective": effective}
    history = dict(sorted(history.items()))
    today = ordered_dates[-1].isoformat()
    garmin_errors = {day: value.pop('_fetch_errors') for day, value in garmin_days.items() if '_fetch_errors' in value}
    zepp_status = dict(provider_status, records_received=sum(bool(v) and any(v.values()) for v in zepp_days.values()))
    garmin_status = {'status': 'api_error' if isinstance(client, _UnavailableGarmin)
                    else ('partial' if garmin_errors else 'ok'),
                    'records_received': sum(bool(v) for v in garmin_days.values()),
                    'failed_dates': sorted(garmin_errors)}
    return {
        "schema_version": 2,
        "timezone": timezone_name,
        "garmin": garmin_days,
        "zepp": zepp_days,
        "intervals": intervals_days,
        "history": history,
        "effective": history[today]["effective"],
        "provider_status": {
            "zepp": _stamp_status(zepp_status, ordered_dates[0], ordered_dates[-1]),
            "garmin": _stamp_status(garmin_status, ordered_dates[0], ordered_dates[-1]),
            **({"intervals": _stamp_status(intervals_status, ordered_dates[0], ordered_dates[-1])}
               if intervals_provider is not None and intervals_provider.enabled else {}),
        },
    }


def compact_garmin_wellness(client: Garmin, wellness_date: date, timezone_name: str) -> dict[str, Any]:
    day = wellness_date.isoformat()
    daily = safe_call("daily_summary", client.get_user_summary, day)
    sleep = safe_call("sleep", client.get_sleep_data, day)
    rhr = safe_call("resting_hr", client.get_rhr_day, day)
    stress = safe_call("stress", client.get_stress_data, day)
    all_day_stress = safe_call("all_day_stress", client.get_all_day_stress, day)

    result: dict[str, Any] = {}
    daily_source = daily if isinstance(daily, dict) and "_unavailable" not in daily else {}
    steps = _pick(daily_source, "totalSteps", "steps")
    if isinstance(steps, (int, float)) and not isinstance(steps, bool):
        result["steps"] = {"value": round(steps), "unit": "steps", "source": "garmin", "observed_at": day}
    resting = _pick(daily_source, "restingHeartRate")
    rhr_source = rhr if isinstance(rhr, dict) and "_unavailable" not in rhr else {}
    resting = resting if resting is not None else _pick(rhr_source, "restingHeartRate", "value", "heartRate")
    if isinstance(resting, (int, float)) and not isinstance(resting, bool):
        result["resting_hr"] = {"value": round(resting), "unit": "bpm", "source": "garmin", "observed_at": day}

    normalized_sleep = compact_garmin_sleep(sleep, timezone_name)
    if normalized_sleep:
        result["sleep"] = normalized_sleep
    normalized_stress = compact_garmin_stress(stress, all_day_stress, day)
    if normalized_stress:
        result["stress"] = normalized_stress
    failures = [v['_unavailable'] for v in (daily, sleep, rhr, stress, all_day_stress)
                if isinstance(v, dict) and '_unavailable' in v]
    if failures:
        result['_fetch_errors'] = failures
    return result


def compact_garmin_sleep(value: Any, timezone_name: str) -> dict[str, Any]:
    if not isinstance(value, dict) or "_unavailable" in value:
        return {}
    dto = value.get("dailySleepDTO") if isinstance(value.get("dailySleepDTO"), dict) else value
    total_seconds = _pick(dto, "sleepTimeSeconds", "totalSleepSeconds")
    start = _timestamp_to_iso(_pick(dto, "sleepStartTimestampGMT", "sleepStartTimestampLocal"), timezone_name)
    end = _timestamp_to_iso(_pick(dto, "sleepEndTimestampGMT", "sleepEndTimestampLocal"), timezone_name)
    if not isinstance(total_seconds, (int, float)) or not start or not end:
        return {}
    score = value.get("sleepScores") if isinstance(value.get("sleepScores"), dict) else {}
    overall = score.get("overall") if isinstance(score.get("overall"), dict) else score.get("overall")
    values = {
        "start": start,
        "end": end,
        "total_minutes": round(total_seconds / 60),
        "deep_minutes": _seconds_to_minutes(_pick(dto, "deepSleepSeconds")),
        "light_minutes": _seconds_to_minutes(_pick(dto, "lightSleepSeconds")),
        "rem_minutes": _seconds_to_minutes(_pick(dto, "remSleepSeconds")),
        "awake_minutes": _seconds_to_minutes(_pick(dto, "awakeSleepSeconds")),
        "score": _pick(overall, "value") if isinstance(overall, dict) else overall,
        "source": "garmin",
    }
    return {key: item for key, item in values.items() if item is not None}


def compact_garmin_stress(stress: Any, all_day: Any, day: str) -> dict[str, Any]:
    primary = stress if isinstance(stress, dict) and "_unavailable" not in stress else {}
    secondary = all_day if isinstance(all_day, dict) and "_unavailable" not in all_day else {}
    average = _pick(primary, "avgStressLevel", "averageStressLevel", "overallStressLevel", "stressLevel")
    if average is None:
        average = _pick(secondary, "avgStressLevel", "averageStressLevel")
    if not isinstance(average, (int, float)) or isinstance(average, bool):
        return {}
    return {"avg": average, "source": "garmin", "observed_at": day}


def _zepp_result_data(result: Any) -> dict[str, Any]:
    data = getattr(result, "data", None)
    return data.to_dict() if data is not None and getattr(result, "status", None) == "ok" else {}


def _seconds_to_minutes(value: Any) -> int | None:
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        return round(value / 60)
    return None


def _timestamp_to_iso(value: Any, timezone_name: str) -> str | None:
    if not isinstance(value, (int, float)) or isinstance(value, bool):
        return None
    seconds = value / 1000 if value > 10_000_000_000 else value
    return datetime.fromtimestamp(seconds, ZoneInfo(timezone_name)).isoformat()


def compact_daily(value: Any) -> dict[str, Any]:
    if not isinstance(value, dict) or "_unavailable" in value:
        return {}
    return {
        "steps": value.get("totalSteps") or value.get("steps"),
        "resting_hr": value.get("restingHeartRate"),
        "active_kcal": value.get("activeKilocalories"),
        "total_kcal": value.get("totalKilocalories"),
        "bmr_kcal": value.get("bmrKilocalories"),
        "distance_m": value.get("totalDistanceMeters") or value.get("distance"),
        "floors_ascended": value.get("floorsAscended"),
        "floors_descended": value.get("floorsDescended"),
        "min_hr": value.get("minHeartRate"),
        "max_hr": value.get("maxHeartRate"),
        "intensity_minutes": value.get("intensityMinutes"),
    }


def compact_sleep(value: Any) -> dict[str, Any]:
    if not isinstance(value, dict) or "_unavailable" in value:
        return {}
    dto = value.get("dailySleepDTO") if isinstance(value.get("dailySleepDTO"), dict) else value
    score = value.get("sleepScores") if isinstance(value.get("sleepScores"), dict) else {}
    return {
        "sleep_seconds": dto.get("sleepTimeSeconds") or dto.get("totalSleepSeconds"),
        "deep_seconds": dto.get("deepSleepSeconds"),
        "light_seconds": dto.get("lightSleepSeconds"),
        "rem_seconds": dto.get("remSleepSeconds"),
        "awake_seconds": dto.get("awakeSleepSeconds"),
        "restless_moments": dto.get("restlessMomentsCount"),
        "average_spo2": dto.get("averageSpO2"),
        "lowest_spo2": dto.get("lowestSpO2"),
        "average_respiration": dto.get("averageRespiration"),
        "score": score.get("overall", {}).get("value") if isinstance(score.get("overall"), dict) else score.get("overall"),
    }


def compact_hrv(value: Any) -> dict[str, Any]:
    if not isinstance(value, dict) or "_unavailable" in value:
        return {}
    summary = value.get("hrvSummary") if isinstance(value.get("hrvSummary"), dict) else value
    return {
        "last_night_avg": summary.get("lastNightAvg"),
        "weekly_avg": summary.get("weeklyAvg"),
        "status": summary.get("status"),
        "baseline_low": summary.get("baselineLowUpper"),
        "baseline_high": summary.get("baselineBalancedUpper"),
    }


def compact_readiness(value: Any) -> dict[str, Any]:
    if isinstance(value, list) and value:
        value = value[0]
    if not isinstance(value, dict) or "_unavailable" in value:
        return {}
    return {
        "score": value.get("score") or value.get("trainingReadinessScore"),
        "level": value.get("level") or value.get("trainingReadinessLevel"),
        "feedback": value.get("feedbackPhrase") or value.get("feedbackShortPhrase"),
    }


def compact_training_status(value: Any) -> dict[str, Any]:
    if not isinstance(value, dict) or "_unavailable" in value:
        return {}
    return {
        "status": value.get("trainingStatus") or value.get("status"),
        "fitness_trend": value.get("fitnessTrend"),
        "load_message": value.get("loadBalanceMessage"),
        "load_ratio": value.get("loadRatio"),
        "acute_load": value.get("acuteTrainingLoad") or value.get("acuteLoad"),
        "load_focus": value.get("loadFocus"),
    }


def compact_body_battery(value: Any, events: Any = None) -> dict[str, Any]:
    latest = _latest_dict(value)
    if not latest:
        return {}
    event = _latest_dict(events)
    return {
        "charged": _pick(latest, "charged", "chargedValue"),
        "drained": _pick(latest, "drained", "drainedValue"),
        "current": _pick(event, "bodyBatteryValue", "value", "charged", "chargedValue") if event else None,
        "latest_event_type": event.get("eventType") if event else None,
        "start": _pick(latest, "startTimestampLocal", "startTimeLocal"),
        "end": _pick(latest, "endTimestampLocal", "endTimeLocal"),
    }


def compact_calories(value: Any, daily: Any = None) -> dict[str, Any]:
    latest = _latest_calories_dict(value)
    source = latest or daily if isinstance(daily, dict) else latest
    if not isinstance(source, dict) or "_unavailable" in source:
        return {}
    active = _pick(source, "active", "activeKilocalories", "activeCalories")
    bmr = _pick(source, "resting", "bmrKilocalories", "bmrCalories")
    total = _pick(source, "total", "totalKilocalories", "totalCalories")
    if total is None and (active is not None or bmr is not None):
        total = (active or 0) + (bmr or 0)
    return {
        "active_kcal": active,
        "total_kcal": total,
        "bmr_kcal": bmr,
        "consumed_kcal": _pick(source, "consumedKilocalories", "consumedCalories"),
        "remaining_kcal": _pick(source, "remainingKilocalories", "remainingCalories"),
        "date": _pick(source, "calendarDate", "date"),
    }


def compact_stress(stress: Any, all_day: Any = None) -> dict[str, Any]:
    primary = stress if isinstance(stress, dict) and "_unavailable" not in stress else {}
    secondary = all_day if isinstance(all_day, dict) and "_unavailable" not in all_day else {}
    if not primary and not secondary:
        return {}
    return {
        "avg": _pick(primary, "avgStressLevel", "averageStressLevel", "overallStressLevel", "stressLevel")
        or _pick(secondary, "avgStressLevel", "averageStressLevel"),
        "max": _pick(primary, "maxStressLevel", "maximumStressLevel") or _pick(secondary, "maxStressLevel"),
        "status": _pick(primary, "stressQualifier", "stressStatus", "status") or _pick(secondary, "stressQualifier"),
        "rest_seconds": _pick(primary, "restStressDuration", "restStressDurationSeconds"),
        "low_seconds": _pick(primary, "lowStressDuration", "lowStressDurationSeconds"),
        "medium_seconds": _pick(primary, "mediumStressDuration", "mediumStressDurationSeconds"),
        "high_seconds": _pick(primary, "highStressDuration", "highStressDurationSeconds"),
    }


def compact_respiration(value: Any) -> dict[str, Any]:
    if not isinstance(value, dict) or "_unavailable" in value:
        return {}
    return {
        "avg_waking": _pick(value, "avgWakingRespirationValue", "averageWakingRespirationValue"),
        "avg_sleep": _pick(value, "avgSleepRespirationValue", "averageSleepRespirationValue"),
        "lowest": _pick(value, "lowestRespirationValue", "minRespirationValue"),
        "highest": _pick(value, "highestRespirationValue", "maxRespirationValue"),
        "latest": _pick(value, "latestRespirationValue", "lastRespirationValue"),
    }


def compact_spo2(value: Any) -> dict[str, Any]:
    if not isinstance(value, dict) or "_unavailable" in value:
        return {}
    return {
        "avg": _pick(value, "averageSpO2", "avgSpO2", "averageSpo2"),
        "lowest": _pick(value, "lowestSpO2", "minSpO2", "lowestSpo2"),
        "latest": _pick(value, "latestSpO2", "lastSpO2", "latestSpo2"),
    }


def compact_resting_hr(value: Any, values: Any = None) -> dict[str, Any]:
    latest = value if isinstance(value, dict) and "_unavailable" not in value else _latest_dict(values)
    if not latest:
        return {}
    return {
        "value": _pick(latest, "restingHeartRate", "value", "heartRate"),
        "date": _pick(latest, "calendarDate", "date"),
    }


def compact_intensity_minutes(value: Any, weekly: Any = None) -> dict[str, Any]:
    primary = value if isinstance(value, dict) and "_unavailable" not in value else {}
    latest_week = _latest_dict(weekly)
    if not primary and not latest_week:
        return {}
    return {
        "daily": _pick(primary, "totalIntensityMinutes", "intensityMinutes", "total"),
        "moderate": _pick(primary, "moderateIntensityMinutes", "moderateMinutes")
        or _pick(latest_week, "moderateIntensityMinutes", "moderateMinutes"),
        "vigorous": _pick(primary, "vigorousIntensityMinutes", "vigorousMinutes")
        or _pick(latest_week, "vigorousIntensityMinutes", "vigorousMinutes"),
        "weekly_total": _pick(latest_week, "totalIntensityMinutes", "intensityMinutes", "total"),
        "weekly_goal": _pick(latest_week, "weeklyGoal", "goal"),
    }


def compact_body(stats_body: Any, composition: Any) -> dict[str, Any]:
    primary = stats_body if isinstance(stats_body, dict) and "_unavailable" not in stats_body else {}
    secondary = composition if isinstance(composition, dict) and "_unavailable" not in composition else {}
    latest = _latest_dict(secondary.get("dateWeightList")) if isinstance(secondary, dict) else {}
    source = latest or primary or secondary
    if not source:
        return {}
    weight = _pick(source, "weight", "weightInGrams", "bodyWeight")
    if isinstance(weight, (int, float)) and weight > 300:
        weight = round(weight / 1000, 1)
    return {
        "weight_kg": weight,
        "body_fat_pct": _pick(source, "bodyFat", "bodyFatPercent", "percentFat"),
        "bmi": _pick(source, "bmi"),
        "muscle_mass_kg": _pick(source, "muscleMass", "muscleMassKg"),
        "hydration_pct": _pick(source, "hydration", "hydrationPercentage"),
    }


def compact_user_profile(value: Any) -> dict[str, Any]:
    if not isinstance(value, dict) or "_unavailable" in value:
        return {}
    return {
        "gender": _pick(value, "gender", "sex"),
        "age": _pick(value, "age"),
        "height_cm": _pick(value, "height", "heightCm"),
        "weight_kg": _pick(value, "weight", "weightKg"),
        "activity_class": _pick(value, "activityClass"),
    }


def compact_stats(value: Any) -> dict[str, Any]:
    if not isinstance(value, dict) or "_unavailable" in value:
        return {}
    return {
        "steps": _pick(value, "totalSteps", "steps"),
        "distance_m": _pick(value, "totalDistanceMeters", "distance"),
        "active_kcal": _pick(value, "activeKilocalories", "activeCalories"),
        "resting_hr": _pick(value, "restingHeartRate"),
        "intensity_minutes": _pick(value, "intensityMinutes"),
    }


def compact_physiology(client: Garmin) -> dict[str, Any]:
    lactate = safe_call("lactate_threshold", client.get_lactate_threshold)
    cycling_ftp = safe_call("cycling_ftp", client.get_cycling_ftp)
    race_predictions = safe_call("race_predictions", client.get_race_predictions)
    endurance_score = safe_call("endurance_score", client.get_endurance_score, (_today() - timedelta(days=27)).isoformat(), _today().isoformat())
    hill_score = safe_call("hill_score", client.get_hill_score, (_today() - timedelta(days=27)).isoformat(), _today().isoformat())
    max_metrics = safe_call("max_metrics", client.get_max_metrics, _today().isoformat())

    return {
        "lactate_threshold": compact_lactate_threshold(lactate),
        "cycling_ftp": compact_cycling_ftp(cycling_ftp),
        "race_predictions": compact_race_predictions(race_predictions),
        "endurance_score": compact_score_metric(endurance_score),
        "hill_score": compact_score_metric(hill_score),
        "max_metrics": compact_max_metrics(max_metrics),
    }


def compact_lactate_threshold(value: Any) -> dict[str, Any]:
    source = _metric_source(value)
    if not isinstance(source, dict) or "_unavailable" in source:
        return {}
    return {
        "heart_rate": _pick(source, "lactateThresholdHeartRate", "heartRate", "thresholdHeartRate"),
        "pace": _pick(source, "lactateThresholdPace", "pace", "thresholdPace"),
        "speed": _pick(source, "lactateThresholdSpeed", "speed", "thresholdSpeed"),
        "date": _pick(source, "calendarDate", "date", "measurementDate"),
    }


def compact_cycling_ftp(value: Any) -> dict[str, Any]:
    source = _metric_source(value)
    if not isinstance(source, dict) or "_unavailable" in source:
        return {}
    return {
        "ftp": _pick(source, "ftp", "functionalThresholdPower", "power"),
        "watts": _pick(source, "watts", "thresholdPower"),
        "date": _pick(source, "calendarDate", "date", "measurementDate"),
    }


def compact_race_predictions(value: Any) -> dict[str, Any]:
    source = value if isinstance(value, dict) and "_unavailable" not in value else {}
    if not source:
        return {}
    return {
        "five_k": _pick(source, "time5K", "fiveK", "prediction5K"),
        "ten_k": _pick(source, "time10K", "tenK", "prediction10K"),
        "half_marathon": _pick(source, "timeHalfMarathon", "halfMarathon", "predictionHalfMarathon"),
        "marathon": _pick(source, "timeMarathon", "marathon", "predictionMarathon"),
    }


def compact_score_metric(value: Any) -> dict[str, Any]:
    source = value if isinstance(value, dict) and "_unavailable" not in value else {}
    if not source:
        return {}
    return {
        "score": _pick(source, "score", "value", "enduranceScore", "hillScore"),
        "classification": _pick(source, "classification", "level", "status"),
    }


def compact_max_metrics(value: Any) -> dict[str, Any]:
    source = value if isinstance(value, dict) and "_unavailable" not in value else {}
    if not source:
        return {}
    return {
        "vo2max_running": _pick(source, "generic", "running", "vo2MaxRunning"),
        "vo2max_cycling": _pick(source, "cycling", "vo2MaxCycling"),
        "fitness_age": _pick(source, "fitnessAge"),
    }


def _metric_source(value: Any) -> dict[str, Any]:
    if isinstance(value, list):
        return _latest_dict(value)
    if isinstance(value, dict):
        for key in ("values", "allMetrics", "metrics", "data"):
            nested = value.get(key)
            latest = _latest_dict(nested)
            if latest:
                return latest
        return value
    return {}


def _latest_dict(value: Any) -> dict[str, Any]:
    if isinstance(value, list):
        for item in reversed(value):
            if isinstance(item, dict):
                return item
    if isinstance(value, dict) and "_unavailable" not in value:
        return value
    return {}


def _latest_calories_dict(value: Any) -> dict[str, Any]:
    if isinstance(value, list):
        for item in reversed(value):
            if not isinstance(item, dict):
                continue
            if _pick(item, "active", "resting", "total", "activeKilocalories", "bmrKilocalories", "totalKilocalories") is not None:
                return item
        return {}
    return _latest_dict(value)


def _pick(source: dict[str, Any], *keys: str) -> Any:
    for key in keys:
        if key in source and source[key] not in (None, ""):
            return source[key]
    return None


def choose_plan_level(summary: dict[str, Any]) -> dict[str, str | int]:
    avg8 = summary["avg_weekly_km_8w"]
    longest = summary["longest_120d"][0]["km"] if summary["longest_120d"] else 0
    if avg8 >= 38 and longest >= 20:
        return {"level": "realista", "goal": "bajar de 3:40 si asimilas las semanas clave", "peak_km": 62}
    if avg8 >= 25 and longest >= 16:
        return {"level": "prudente", "goal": "pelear 3:40 con progresion buena", "peak_km": 50}
    return {"level": "base primero", "goal": "sub-3:40 solo si construyes tirada larga sin molestias", "peak_km": 42}


def load_remote_profile() -> dict[str, Any]:
    try:
        headers = {"X-Sync-Secret": SYNC_SECRET} if SYNC_SECRET else {}
        response = httpx.get(f"{API_URL}/profile", headers=headers, timeout=20)
        response.raise_for_status()
        profile = response.json().get("profile") or {}
        return profile if isinstance(profile, dict) else {}
    except Exception:
        return {}


def build_payload(*, now: datetime | None = None) -> dict[str, Any]:
    instant = now or _now()
    if instant.tzinfo is None:
        raise ValueError('Sync clock must include timezone')
    # Legacy callers may patch TODAY; explicit now always wins.
    if now is None and TODAY != _INITIAL_TODAY:
        instant = instant.replace(year=TODAY.year, month=TODAY.month, day=TODAY.day)
    token = _SYNC_NOW.set(instant.astimezone(MADRID_TZ))
    try:
        return _build_payload()
    finally:
        _SYNC_NOW.reset(token)


def _build_payload() -> dict[str, Any]:
    garmin_status = {'status':'ok'}
    try:
        client = Garmin()
        client.login(str(TOKENSTORE))
        garmin_activities = normalize_activities(get_activities(client))
        garmin_status['records_received'] = len(garmin_activities)
        # Laps of recent runs, for the running calibration test (cached; off unless RUN_LAPS_ENABLED).
        laps_status = run_laps.attach(client, garmin_activities, _today())
        if laps_status.get("status") == "ok":
            garmin_status['run_laps'] = laps_status
    except Exception:
        garmin_status = {'status':'api_error'}
        garmin_activities = []
        client = _UnavailableGarmin()
    profile = load_remote_profile()
    timezone_name = os.getenv("GARMIN_COACH_TIMEZONE", "Europe/Madrid")
    activity_start, activity_end = _activity_date_range()
    zepp_activity_provider = ZeppActivityProvider(
        token=os.getenv("ZEPP_TOKEN", ""),
        user_id=os.getenv("ZEPP_USER_ID", ""),
        base_url=os.getenv("ZEPP_BASE_URL") or None,
        timezone_name=timezone_name,
    )
    zepp_activities, activity_status = _fetch_provider_activities(zepp_activity_provider, activity_start, activity_end)
    strava_activity_provider = StravaActivityProvider(
        client_id=os.getenv("STRAVA_CLIENT_ID", ""),
        client_secret=os.getenv("STRAVA_CLIENT_SECRET", ""),
        token_store=StravaTokenStore(STRAVA_TOKENSTORE),
        timezone_name=timezone_name,
    )
    strava_activities, strava_activity_status = _fetch_provider_activities(
        strava_activity_provider, *_strava_activity_date_range()
    )
    intervals_provider = IntervalsIcuProvider(
        api_key=os.getenv("INTERVALS_ICU_API_KEY", ""),
        athlete_id=os.getenv("INTERVALS_ICU_ATHLETE_ID", "0"),
        timezone_name=timezone_name,
    )
    intervals_activities, intervals_activity_status = _fetch_provider_activities(
        intervals_provider, *_intervals_activity_date_range()
    )
    activities = merge_by_order(
        {"garmin": garmin_activities, "zepp": zepp_activities, "strava": strava_activities,
         "intervals": intervals_activities},
        activity_order(),
    )
    physiology = compact_physiology(client)
    # Our own TSS / CTL / ATL / TSB from this user's activities and thresholds: the fallback load
    # provider ("trainer") for users without intervals.icu.
    load_limits = training_load.thresholds(profile, physiology)
    activities = training_load.enrich_activities(activities, load_limits)
    load_series = training_load.fitness_series(training_load.daily_tss(activities), _today())
    summary = summarize_normalized(activities, profile)
    wellness_dates = _wellness_dates()
    zepp_provider = ZeppProvider(
        token=os.getenv("ZEPP_TOKEN", ""),
        user_id=os.getenv("ZEPP_USER_ID", ""),
        base_url=os.getenv("ZEPP_BASE_URL") or None,
        timezone_name=timezone_name,
    )
    return {
        "generated_at": _now().isoformat(timespec="seconds"),
        "summary": summary,
        "activity_provider_status": {
            "garmin": _stamp_status(garmin_status, _today()-timedelta(days=120), _today()),
            "zepp": _stamp_status(activity_status, activity_start, activity_end),
            "strava": _stamp_status(strava_activity_status, *_strava_activity_date_range()),
            **({"intervals": _stamp_status(intervals_activity_status, *_intervals_activity_date_range())}
               if intervals_provider.enabled else {}),
        },
        "providers": {"activity_order": list(activity_order()), "wellness_order": list(wellness_order()),
                      "capabilities": capabilities(tuple(dict.fromkeys(activity_order() + wellness_order())))},
        "wellness": collect_wellness_history(client, wellness_dates, zepp_provider, timezone_name,
                                             intervals_provider, computed_load=load_series),
        "training_load": training_load.summary(activities, load_limits, load_series, _today()),
        "physiology": physiology,
        "plan_level": choose_plan_level(summary),
        "race": {
            "name": "Maraton de Malaga",
            "date": MARATHON_DATE.isoformat(),
            "days_until": (MARATHON_DATE - _today()).days,
            "target": "3:40:00",
            "target_pace": "5:13/km",
        },
    }


class _UnavailableGarmin:
    def __getattr__(self, name):
        def unavailable(*args, **kwargs):
            raise RuntimeError('Garmin unavailable')
        return unavailable


def _fetch_provider_activities(provider, start, end):
    try:
        return provider.fetch_activities(start, end)
    except Exception:
        return [], {'status': 'api_error'}


def _stamp_status(value, start, end):
    result = dict(value)
    stamp = _now().isoformat(timespec='seconds')
    result.update(last_attempt_at=stamp, period_start=start.isoformat(), period_end=end.isoformat())
    if result.get('status') == 'ok':
        result['last_success_at'] = stamp
    return result


def _intervals_wellness_dates(recent: list[date]) -> list[date]:
    try:
        lookback = int(os.getenv("INTERVALS_WELLNESS_LOOKBACK_DAYS", "60"))
    except ValueError:
        lookback = 60
    first = min(recent) if recent else _today()
    return [first - timedelta(days=offset) for offset in range(max(0, lookback), 0, -1)]


def _wellness_dates() -> list[date]:
    try:
        lookback = int(os.getenv("ZEPP_SYNC_LOOKBACK_DAYS", "2"))
    except ValueError:
        lookback = 2
    lookback = max(0, lookback)
    return [_today() - timedelta(days=offset) for offset in range(lookback, -1, -1)]


def _activity_date_range() -> tuple[date, date]:
    try:
        lookback = int(os.getenv("ZEPP_ACTIVITY_SYNC_LOOKBACK_DAYS", "3"))
    except ValueError:
        lookback = 3
    return _today() - timedelta(days=max(0, lookback)), _today()


def _intervals_activity_date_range() -> tuple[date, date]:
    try:
        lookback = int(os.getenv("INTERVALS_ACTIVITY_SYNC_LOOKBACK_DAYS", "120"))
    except ValueError:
        lookback = 120
    return _today() - timedelta(days=max(0, lookback)), _today()


def _strava_activity_date_range(*, today: date | None = None) -> tuple[date, date]:
    today = today or _today()
    try:
        lookback = int(os.getenv("STRAVA_ACTIVITY_SYNC_LOOKBACK_DAYS", "60"))
    except ValueError:
        lookback = 60
    return today - timedelta(days=max(0, lookback)), today


def main() -> int:
    payload = build_payload()
    headers = {"X-Sync-Secret": SYNC_SECRET} if SYNC_SECRET else {}
    response = httpx.post(f"{API_URL}/sync", json=payload, headers=headers, timeout=30)
    response.raise_for_status()
    print(json.dumps(response.json(), indent=2))
    maybe_run_goals_sync(headers)
    maybe_run_workouts_sync(headers)
    return 0


def maybe_run_goals_sync(headers: dict[str, str]) -> None:
    from . import goals_sync

    if not goals_sync.enabled():
        return
    provider = IntervalsIcuProvider(os.getenv("INTERVALS_ICU_API_KEY", ""),
                                    athlete_id=os.getenv("INTERVALS_ICU_ATHLETE_ID", "0"))
    try:
        print(json.dumps({"goals_sync": goals_sync.run_goals_sync(provider, API_URL, headers)}))
    except Exception as exc:  # never break the main sync
        print(json.dumps({"goals_sync": "skipped", "error": type(exc).__name__}))



def maybe_run_workouts_sync(headers: dict[str, str]) -> None:
    from . import workouts_sync

    if not workouts_sync.enabled():
        return
    provider = IntervalsIcuProvider(os.getenv("INTERVALS_ICU_API_KEY", ""),
                                    athlete_id=os.getenv("INTERVALS_ICU_ATHLETE_ID", "0"))
    try:
        print(json.dumps({"workouts_sync": workouts_sync.run_workouts_sync(provider, API_URL, headers)}))
    except Exception as exc:  # never break the main sync
        print(json.dumps({"workouts_sync": "skipped", "error": type(exc).__name__}))

if __name__ == "__main__":
    raise SystemExit(main())
