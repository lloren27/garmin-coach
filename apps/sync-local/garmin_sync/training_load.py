"""Our own training-load metrics, for users whose providers do not compute them.

Per activity:
- power-based TSS and IF from normalized power and FTP (cycling);
- hrTSS from average heart rate and lactate-threshold HR when there is no usable power;
- variability index (NP / average power) whenever both are present.

Per day: CTL (42-day fitness), ATL (7-day fatigue) and TSB (form = CTL - ATL), on the same
TSS scale intervals.icu uses, so the two are comparable. intervals.icu stays the preferred
provider (LOAD_METRICS_PROVIDERS); these values are a fallback, exposed as the "trainer" provider.

Everything here is pure: thresholds come from the user's own profile or devices, never from
a global snapshot, so it is per user by construction.
"""
from __future__ import annotations

from collections import defaultdict
from datetime import date, timedelta
from math import isfinite
from typing import Any, Iterable, Mapping

CTL_DAYS = 42
ATL_DAYS = 7
# Below this much history, CTL is still climbing from zero and reads low.
WARMUP_DAYS = CTL_DAYS
# Lactate-threshold HR is ~88-90 % of max HR for trained endurance athletes.
LTHR_FROM_MAX_HR = 0.89
# Sports where power and FTP mean cycling power. Running power uses another scale.
POWER_SPORTS = frozenset({"cycling"})


def _number(value: Any) -> float | None:
    if isinstance(value, Mapping):
        value = value.get("value")
    if isinstance(value, bool) or value in (None, ""):
        return None
    try:
        result = float(value)
    except (TypeError, ValueError, OverflowError):
        return None
    return result if isfinite(result) and result > 0 else None


def _profile(profile: Mapping[str, Any] | None) -> Mapping[str, Any]:
    if not isinstance(profile, Mapping):
        return {}
    inner = profile.get("profile", profile)
    return inner if isinstance(inner, Mapping) else {}


def thresholds(profile: Mapping[str, Any] | None, physiology: Mapping[str, Any] | None = None) -> dict[str, Any]:
    """FTP and lactate-threshold HR, from the user's profile first and their device second."""
    athlete = _profile(profile)
    physiology = physiology if isinstance(physiology, Mapping) else {}
    result: dict[str, Any] = {}

    garmin_ftp = physiology.get("cycling_ftp") or {}
    for value, source in ((athlete.get("ftp"), "profile"),
                          (garmin_ftp.get("ftp") if isinstance(garmin_ftp, Mapping) else None, "garmin"),
                          (garmin_ftp.get("watts") if isinstance(garmin_ftp, Mapping) else None, "garmin")):
        ftp = _number(value)
        if ftp and 50 <= ftp <= 600:
            result.update(ftp_w=round(ftp), ftp_source=source)
            break

    lactate = physiology.get("lactate_threshold") or {}
    max_hr = _number(athlete.get("max_hr"))
    for value, source in ((athlete.get("lactate_hr"), "profile"), (athlete.get("vt2_hr"), "profile"),
                          (lactate.get("heart_rate") if isinstance(lactate, Mapping) else None, "garmin"),
                          (max_hr * LTHR_FROM_MAX_HR if max_hr else None, "estimated_from_max_hr")):
        lthr = _number(value)
        if lthr and 90 <= lthr <= 220:
            result.update(lthr_bpm=round(lthr), lthr_source=source)
            break
    return result


def activity_load(activity: Mapping[str, Any], limits: Mapping[str, Any]) -> dict[str, Any]:
    """TSS, IF and VI for one activity. Returns only the fields that can be computed."""
    result: dict[str, Any] = {}
    duration = _number(activity.get("duration_s"))
    avg_power = _number(activity.get("avg_power"))
    np = _number(activity.get("normalized_power"))
    if np and avg_power:
        vi = np / avg_power
        if 0.9 <= vi <= 2.5:
            result["variability_index"] = round(vi, 2)

    provided = _number(activity.get("tss"))
    if provided is not None:
        origin = (activity.get("enriched_from") or {}).get("tss") or activity.get("source") or "provider"
        result.update(tss=round(provided, 1), tss_method=str(origin))
        return result
    if not duration:
        return result

    hours = duration / 3600
    sport = activity.get("sport")
    ftp = _number(activity.get("ftp_at_activity")) or _number(limits.get("ftp_w"))
    power = np or avg_power
    if sport in POWER_SPORTS and power and ftp:
        factor = power / ftp
        if 0.2 <= factor <= 1.6:
            result.update(tss=round(hours * factor * factor * 100, 1), intensity_factor=round(factor, 2),
                          tss_method="power" if np else "power_avg")
            return result

    avg_hr = _number(activity.get("avg_hr"))
    lthr = _number(limits.get("lthr_bpm"))
    if avg_hr and lthr:
        factor = avg_hr / lthr
        if 0.4 <= factor <= 1.2:
            result.update(tss=round(hours * factor * factor * 100, 1), hr_intensity=round(factor, 2),
                          tss_method="hr")
    return result


def enrich_activities(activities: Iterable[dict[str, Any]], limits: Mapping[str, Any]) -> list[dict[str, Any]]:
    """Copy each activity adding tss / tss_method / intensity_factor / variability_index.

    A value a provider already sent (intervals.icu IF, for instance) is never overwritten.
    """
    enriched = []
    for activity in activities:
        item = dict(activity)
        for key, value in activity_load(item, limits).items():
            if item.get(key) in (None, "", 0):
                item[key] = value
        enriched.append(item)
    return enriched


def _activity_day(activity: Mapping[str, Any]) -> date | None:
    text = str(activity.get("local_date") or activity.get("date") or "")[:10]
    try:
        return date.fromisoformat(text)
    except ValueError:
        return None


def daily_tss(activities: Iterable[Mapping[str, Any]]) -> dict[date, float]:
    totals: dict[date, float] = defaultdict(float)
    for activity in activities:
        day, tss = _activity_day(activity), _number(activity.get("tss"))
        if day and tss:
            totals[day] += tss
    return dict(totals)


def fitness_series(daily: Mapping[date, float], end: date, start: date | None = None) -> dict[date, dict[str, float]]:
    """CTL / ATL / TSB per day from the first day with load up to `end` (both included).

    Exponentially weighted averages with the classic 1/42 and 1/7 constants, starting at zero;
    TSB is that day's CTL - ATL, the convention intervals.icu shows as "form".
    """
    if not daily:
        return {}
    first = min(daily)
    if start is not None:
        first = min(first, start)
    ctl = atl = 0.0
    series: dict[date, dict[str, float]] = {}
    day = first
    while day <= end:
        load = daily.get(day, 0.0)
        ctl += (load - ctl) / CTL_DAYS
        atl += (load - atl) / ATL_DAYS
        series[day] = {"ctl": round(ctl, 1), "atl": round(atl, 1), "tsb": round(ctl - atl, 1),
                       "tss": round(load, 1)}
        day += timedelta(days=1)
    return series


def wellness_days(series: Mapping[date, Mapping[str, float]], days: Iterable[date]) -> dict[str, dict[str, Any]]:
    """The series as wellness provider records ({"ctl": {"value", "observed_at"}, ...})."""
    out = {}
    for day in days:
        values = series.get(day)
        if not values:
            continue
        stamp = day.isoformat()
        out[stamp] = {name: {"value": values[name], "observed_at": stamp} for name in ("ctl", "atl", "tsb")}
    return out


def summary(activities: list[Mapping[str, Any]], limits: Mapping[str, Any],
            series: Mapping[date, Mapping[str, float]], today: date) -> dict[str, Any]:
    """What was computed and from what, for the coach and the web."""
    methods: dict[str, int] = defaultdict(int)
    for activity in activities:
        if activity.get("tss_method"):
            methods[str(activity["tss_method"])] += 1
    history_days = (today - min(series)).days + 1 if series else 0
    current = series.get(today)
    week = [series[day]["tss"] for day in series if today - timedelta(days=6) <= day <= today]
    return {
        "provider": "trainer",
        **{key: limits[key] for key in ("ftp_w", "ftp_source", "lthr_bpm", "lthr_source") if key in limits},
        "tss_methods": dict(methods),
        "history_days": history_days,
        "warming_up": history_days < WARMUP_DAYS,
        "today": dict(current) if current else None,
        "tss_7d": round(sum(week), 1) if series else None,
    }
