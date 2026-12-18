"""Deterministic training analytics for the coach V5 analysis packet.

Every number the V5 coach may quote is computed here, from the compact worker
context. The language model only interprets these facts; it never computes them.
"""
from __future__ import annotations

from datetime import date, datetime, timedelta
from statistics import median
from typing import Any, Iterable

BASELINE_DAYS = 28
BASELINE_MIN_POINTS = 7
SIMILAR_DURATION_TOLERANCE = 0.35
SIMILAR_MAX = 6
POWER_WINDOWS_S = (60, 300, 1200, 3600)

# Values outside these ranges are treated as missing, not as measurements.
_VALID_RANGES: dict[str, tuple[float, float]] = {
    "resting_hr": (25, 120),
    "sleep_minutes": (60, 960),
    "sleep_score": (10, 100),
    "stress_avg": (1, 100),
    "hrv_ms": (5, 250),
}


def _number(value: Any) -> float | None:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    return float(value)


def _value(candidate: Any) -> float | None:
    if isinstance(candidate, dict):
        for key in ("value", "avg", "total_minutes", "score"):
            if key in candidate:
                return _number(candidate.get(key))
        return None
    return _number(candidate)


def _valid(metric: str, value: float | None) -> float | None:
    if value is None:
        return None
    low, high = _VALID_RANGES.get(metric, (float("-inf"), float("inf")))
    return value if low <= value <= high else None


def _round(value: float | None, digits: int = 1) -> float | int | None:
    if value is None:
        return None
    rounded = round(value, digits)
    return int(rounded) if digits == 0 or rounded == int(rounded) else rounded


def _parse_date(value: Any) -> date | None:
    if isinstance(value, date) and not isinstance(value, datetime):
        return value
    if not isinstance(value, str) or len(value) < 10:
        return None
    try:
        return date.fromisoformat(value[:10])
    except ValueError:
        return None


# --------------------------------------------------------------------------- wellness

def wellness_metrics(wellness: Any) -> dict[str, float]:
    """Extract one validated value per metric from a resolved wellness view.

    Accepts the schema-v2 view (`{"effective": {...}}`) or a flat resolved dict.
    Invalid provider values (a Garmin sleep score of 0 or 2, for instance) are dropped.
    """
    if not isinstance(wellness, dict):
        return {}
    effective = wellness.get("effective") if isinstance(wellness.get("effective"), dict) else wellness
    sleep = effective.get("sleep") if isinstance(effective.get("sleep"), dict) else {}
    hrv = effective.get("hrv") if isinstance(effective.get("hrv"), dict) else {}
    raw = {
        "resting_hr": _value(effective.get("resting_hr")),
        "sleep_minutes": _number(sleep.get("total_minutes")),
        "sleep_score": _number(sleep.get("score")),
        "stress_avg": _number((effective.get("stress") or {}).get("avg"))
        if isinstance(effective.get("stress"), dict) else None,
        "hrv_ms": _number(hrv.get("last_night_avg") or hrv.get("value") or hrv.get("weekly_avg")),
    }
    return {key: valid for key, value in raw.items() if (valid := _valid(key, value)) is not None}


def _wellness_date(wellness: Any, fallback: Any = None) -> date | None:
    if isinstance(wellness, dict):
        effective = wellness.get("effective") if isinstance(wellness.get("effective"), dict) else wellness
        found = _parse_date(effective.get("date")) or _parse_date(wellness.get("date"))
        if found:
            return found
    return _parse_date(fallback)


def wellness_series(history: Iterable[dict[str, Any]], current: Any = None,
                    current_date: date | None = None,
                    daily: dict[str, Any] | None = None) -> dict[date, dict[str, float]]:
    """One validated wellness record per day.

    Sources, from weakest to strongest: the persisted daily table (`daily`, date ->
    effective view), sync snapshots (`history` rows, `{payload: {wellness}}`), and
    the current sync view.
    """
    series: dict[date, dict[str, float]] = {}
    for day_text, view in sorted((daily or {}).items()):
        day = _parse_date(day_text)
        metrics = wellness_metrics(view)
        if day and metrics:
            series[day] = metrics

    def absorb(wellness: Any, fallback: Any = None) -> None:
        if not isinstance(wellness, dict):
            return
        # Schema v2 snapshots carry a short per-day history map besides `effective`.
        for day_text, view in sorted((wellness.get("history") or {}).items()):
            day = _parse_date(day_text)
            metrics = wellness_metrics(view)
            if day and metrics:
                series[day] = {**series.get(day, {}), **metrics}
        day = _wellness_date(wellness, fallback)
        metrics = wellness_metrics(wellness)
        if day and metrics:
            series[day] = {**series.get(day, {}), **metrics}

    rows = [row for row in history or [] if isinstance(row, dict)]
    rows.sort(key=lambda row: str(row.get("generated_at") or row.get("received_at") or ""))
    for row in rows:
        payload = row.get("payload") if isinstance(row.get("payload"), dict) else {}
        absorb(row.get("wellness") or payload.get("wellness"),
               row.get("generated_at") or payload.get("generated_at") or row.get("received_at"))
    if isinstance(current, dict):
        absorb(current, current_date.isoformat() if current_date else None)
    return series


def baseline(values: list[float], today_value: float | None) -> dict[str, Any] | None:
    """Personal baseline: median and interquartile range of prior days."""
    clean = sorted(v for v in values if v is not None)
    if len(clean) < BASELINE_MIN_POINTS:
        return {"status": "insufficient_history", "points": len(clean), "required": BASELINE_MIN_POINTS}
    mid = median(clean)
    p25 = clean[int(0.25 * (len(clean) - 1))]
    p75 = clean[int(0.75 * (len(clean) - 1))]
    result: dict[str, Any] = {
        "median": _round(mid), "p25": _round(p25), "p75": _round(p75), "points": len(clean),
    }
    if today_value is not None:
        result["today"] = _round(today_value)
        result["delta"] = _round(today_value - mid)
        result["delta_pct"] = _round((today_value - mid) / mid * 100) if mid else None
        result["position"] = "above" if today_value > p75 else "below" if today_value < p25 else "usual"
    return result


# For each metric, which direction is favourable for recovery.
_FAVOURABLE = {"resting_hr": "below", "hrv_ms": "above", "sleep_minutes": "above",
               "sleep_score": "above", "stress_avg": "below"}


def recovery_status(series: dict[date, dict[str, float]], day: date) -> dict[str, Any]:
    """Compare the day's wellness with the athlete's own 28-day baseline."""
    today = series.get(day, {})
    window = [d for d in series if day - timedelta(days=BASELINE_DAYS) <= d < day]
    metrics: dict[str, Any] = {}
    favourable = unfavourable = 0
    for metric in _FAVOURABLE:
        history = [series[d][metric] for d in window if metric in series[d]]
        result = baseline(history, today.get(metric))
        if result is None:
            continue
        metrics[metric] = result
        position = result.get("position")
        if position and position != "usual":
            if position == _FAVOURABLE[metric]:
                favourable += 1
            else:
                unfavourable += 1
    assessed = [m for m in metrics.values() if "position" in m]
    if not assessed:
        overall = "not_assessable"
    elif unfavourable >= 2:
        overall = "worse_than_usual"
    elif unfavourable == 1 and favourable == 0:
        overall = "slightly_worse_than_usual"
    elif favourable > unfavourable:
        overall = "better_than_usual"
    else:
        overall = "usual"
    result = {"date": day.isoformat(), "metrics": metrics, "overall": overall,
              "baseline_days": BASELINE_DAYS}
    if today:
        result["today_values"] = {key: _round(value) for key, value in today.items()}
    return result


# --------------------------------------------------------------------------- activities

def activity_day(activity: dict[str, Any]) -> date | None:
    return _parse_date(activity.get("local_date")) or _parse_date(activity.get("date"))


def _speed_kmh(activity: dict[str, Any]) -> float | None:
    speed = _number(activity.get("avg_speed_kmh"))
    if speed:
        return speed
    km, seconds = _number(activity.get("km")), _number(activity.get("duration_s"))
    if km and seconds:
        return km / (seconds / 3600)
    return None


def _pace_s_per_km(activity: dict[str, Any]) -> float | None:
    speed = _speed_kmh(activity)
    return 3600 / speed if speed else None


def format_pace(seconds_per_km: float | None) -> str | None:
    if not seconds_per_km:
        return None
    minutes, seconds = divmod(int(round(seconds_per_km)), 60)
    return f"{minutes}:{seconds:02d} min/km"


def activity_facts(activity: dict[str, Any], ftp_w: float | None = None) -> dict[str, Any]:
    """Normalized facts for one activity, with derived efficiency and intensity."""
    sport = activity.get("sport")
    facts: dict[str, Any] = {
        "id": activity.get("id"),
        "date": (activity_day(activity) or date.min).isoformat(),
        "start": activity.get("started_at") or None,
        "name": activity.get("name"),
        "sport": sport,
        "source": activity.get("source"),
        "distance_km": _round(_number(activity.get("km")), 2),
        "duration_min": _round((_number(activity.get("duration_s")) or 0) / 60) or None,
        "avg_hr": _round(_number(activity.get("avg_hr")), 0),
        "max_hr": _round(_number(activity.get("max_hr")), 0),
        "avg_power_w": _round(_number(activity.get("avg_power")), 0),
        "max_power_w": _round(_number(activity.get("max_power")), 0),
        "normalized_power_w": _round(_number(activity.get("normalized_power")), 0),
        "elevation_gain_m": _round(_number(activity.get("elevation_gain_m")), 0),
        "training_load": _round(_number(activity.get("training_load")), 0),
        # TSS-scale load: from intervals.icu, or computed by trAIner (power + FTP, or HR + LTHR).
        "tss": _round(_number(activity.get("tss")), 0),
        "tss_method": activity.get("tss_method") or None,
        "variability_index": _round(_number(activity.get("variability_index")), 2),
        "aerobic_te": _round(_number(activity.get("training_effect"))),
        "anaerobic_te": _round(_number(activity.get("anaerobic_training_effect"))),
        "decoupling_pct": _round(_number(activity.get("decoupling_pct"))),
        "efficiency_factor": _round(_number(activity.get("efficiency_factor")), 2),
        "indoor": True if activity.get("indoor") else None,
    }
    speed = _speed_kmh(activity)
    if sport == "running":
        facts["pace"] = format_pace(_pace_s_per_km(activity))
    elif speed:
        facts["avg_speed_kmh"] = _round(speed)
    hr = _number(activity.get("avg_hr"))
    power = _number(activity.get("normalized_power")) or _number(activity.get("avg_power"))
    if hr and power:
        facts["watts_per_beat"] = _round(power / hr, 2)
    elif hr and speed and sport == "running":
        facts["metres_per_beat"] = _round(speed * 1000 / 60 / hr, 2)
    if ftp_w and _number(activity.get("normalized_power")):
        factor = _number(activity.get("normalized_power")) / ftp_w
        facts["intensity_factor"] = _round(factor, 2)
        facts["session_intensity"] = ("easy" if factor < 0.75 else "moderate" if factor < 0.85
                                      else "hard" if factor < 0.95 else "very_hard")
    return {key: value for key, value in facts.items() if value is not None}


def similar_activities(target: dict[str, Any], activities: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Earlier activities of the same sport and a comparable duration, newest first."""
    target_day = activity_day(target)
    duration = _number(target.get("duration_s"))
    if not target_day or not duration:
        return []
    matches = []
    for activity in activities:
        if activity is target or activity.get("id") == target.get("id"):
            continue
        day = activity_day(activity)
        other = _number(activity.get("duration_s"))
        if (activity.get("sport") != target.get("sport") or not day or day >= target_day or not other):
            continue
        if abs(other - duration) / duration <= SIMILAR_DURATION_TOLERANCE:
            matches.append(activity)
    matches.sort(key=lambda item: activity_day(item) or date.min, reverse=True)
    return matches[:SIMILAR_MAX]


_COMPARABLE = ("avg_hr", "avg_power_w", "normalized_power_w", "avg_speed_kmh", "watts_per_beat",
               "metres_per_beat", "training_load", "elevation_gain_m")


def compare_with_similar(target: dict[str, Any], activities: list[dict[str, Any]],
                         ftp_w: float | None = None) -> dict[str, Any]:
    peers = similar_activities(target, activities)
    target_facts = activity_facts(target, ftp_w)
    if not peers:
        return {"own_sessions_compared": 0, "note": "no_comparable_own_sessions"}
    peer_facts = [activity_facts(item, ftp_w) for item in peers]
    comparison: dict[str, Any] = {"own_sessions_compared": len(peers),
                                  "own_session_dates": [item["date"] for item in peer_facts]}
    for key in _COMPARABLE:
        values = [item[key] for item in peer_facts if key in item]
        if len(values) < 2 or key not in target_facts:
            continue
        reference = median(values)
        comparison[key] = {
            "this": target_facts[key], "own_median": _round(reference, 2),
            "delta_pct": _round((target_facts[key] - reference) / reference * 100) if reference else None,
        }
    if target.get("sport") == "running":
        paces = [p for p in (_pace_s_per_km(item) for item in peers) if p]
        this = _pace_s_per_km(target)
        if len(paces) >= 2 and this:
            reference = median(paces)
            comparison["pace"] = {"this": format_pace(this), "own_median": format_pace(reference),
                                  "seconds_per_km_faster": _round(reference - this, 0)}
    comparison["verdict"] = _verdict(comparison)
    return comparison


def _delta(comparison: dict[str, Any], key: str) -> float | None:
    value = comparison.get(key)
    return value.get("delta_pct") if isinstance(value, dict) else None


def _verdict(comparison: dict[str, Any]) -> dict[str, str]:
    """Plain labels so the writer cannot contradict the numbers."""
    verdict: dict[str, str] = {}
    load = _delta(comparison, "training_load")
    intensity = _delta(comparison, "normalized_power_w") or _delta(comparison, "avg_power_w") \
        or _delta(comparison, "avg_speed_kmh")
    if load is not None:
        verdict["load_vs_own"] = ("much_higher" if load > 30 else "higher" if load > 10
                                  else "much_lower" if load < -30 else "lower" if load < -10 else "similar")
    if intensity is not None:
        verdict["intensity_vs_own"] = ("higher" if intensity > 5 else "lower" if intensity < -5 else "similar")
    efficiency = _delta(comparison, "watts_per_beat") or _delta(comparison, "metres_per_beat")
    if efficiency is not None:
        verdict["efficiency_vs_own"] = ("better" if efficiency > 3 else "worse" if efficiency < -3 else "similar")
    return verdict


# --------------------------------------------------------------------------- load

def load_summary(activities: list[dict[str, Any]], day: date,
                 wellness: Any = None) -> dict[str, Any]:
    """Acute (7 d) versus chronic (28 d weekly average) load, per sport and total."""
    per_sport: dict[str, dict[str, float]] = {}
    for activity in activities:
        when = activity_day(activity)
        if not when or when > day or when <= day - timedelta(days=28):
            continue
        sport = str(activity.get("sport") or "other")
        bucket = per_sport.setdefault(sport, {"load_7d": 0.0, "load_28d": 0.0, "minutes_7d": 0.0,
                                              "minutes_28d": 0.0, "sessions_7d": 0, "missing_load_7d": 0})
        load = _number(activity.get("training_load")) or 0.0
        minutes = (_number(activity.get("duration_s")) or 0.0) / 60
        bucket["load_28d"] += load
        bucket["minutes_28d"] += minutes
        if when > day - timedelta(days=7):
            bucket["load_7d"] += load
            bucket["minutes_7d"] += minutes
            bucket["sessions_7d"] += 1
            if _number(activity.get("training_load")) is None:
                bucket["missing_load_7d"] += 1
    result: dict[str, Any] = {"window_end": day.isoformat(), "by_sport": {}}
    total_7d = total_28d = 0.0
    # Sports that never carry a training load (often running or strength from some sources) are left out of the ratio.
    loaded = {sport: bucket for sport, bucket in per_sport.items() if bucket["load_28d"] > 0}
    sessions_7d = sum(int(bucket["sessions_7d"]) for bucket in loaded.values())
    missing_7d = sum(int(bucket["missing_load_7d"]) for bucket in loaded.values())
    without_load = sorted(sport for sport in per_sport if sport not in loaded)
    if without_load:
        result["sports_without_load"] = without_load
    for sport, bucket in sorted(per_sport.items()):
        weekly_avg = bucket["load_28d"] / 4
        if sport in loaded:
            total_7d += bucket["load_7d"]
            total_28d += bucket["load_28d"]
        result["by_sport"][sport] = {
            "sessions_7d": int(bucket["sessions_7d"]),
            "minutes_7d": _round(bucket["minutes_7d"], 0),
            "load_7d": _round(bucket["load_7d"], 0),
            "weekly_avg_load_28d": _round(weekly_avg, 0),
        }
    if sessions_7d and missing_7d * 2 >= sessions_7d:
        # Most recent sessions came without a training load (e.g. Strava or MyWhoosh): a ratio would be fake.
        result["load_note"] = (f"{missing_7d} de {sessions_7d} sesiones con carga habitual de los últimos 7 días "
                               "llegaron sin carga.")
        if total_28d and loaded:
            known = sum(bucket["load_7d"] for bucket in loaded.values())
            floor = known / (sum(bucket["load_28d"] for bucket in loaded.values()) / 4)
            if floor > 1.2:
                # The known load alone is already above usual: the real ratio can only be higher.
                result["acute_chronic_ratio_min"] = _round(floor, 2)
                result["load_trend"] = "well_above_usual" if floor > 1.5 else "above_usual"
                result["load_note"] += " Aun así, la carga conocida ya supera lo habitual (cota inferior)."
            else:
                result["load_note"] += " No se calcula el ratio agudo/crónico."
    elif total_28d:
        ratio = total_7d / (total_28d / 4)
        result["acute_chronic_ratio"] = _round(ratio, 2)
        result["load_trend"] = ("well_above_usual" if ratio > 1.5 else "above_usual" if ratio > 1.2
                                else "below_usual" if ratio < 0.8 else "usual")
    effective = (wellness or {}).get("effective") if isinstance(wellness, dict) else None
    if isinstance(effective, dict):
        sources = set()
        for key in ("atl", "ctl", "tsb"):
            value = _value(effective.get(key))
            if value is not None:
                result[key] = _round(value)
                if isinstance(effective.get(key), dict) and effective[key].get("source"):
                    sources.add(str(effective[key]["source"]))
        if sources:
            result["atl_ctl_tsb_source"] = ", ".join(sorted(sources))
    return result


# --------------------------------------------------------------------------- power curve

def best_power_windows(samples: list[tuple[float, float]],
                       windows: Iterable[int] = POWER_WINDOWS_S) -> dict[str, int]:
    """Best mean power for each window, from (elapsed_seconds, watts) samples.

    Samples may be irregular: each value holds until the next sample (step function),
    and gaps longer than 10 s count as zero power, as most head units do when paused.
    """
    points = sorted((t, w) for t, w in samples if t is not None and w is not None and w >= 0)
    if len(points) < 2:
        return {}
    # Build cumulative energy at each sample time.
    times = [points[0][0]]
    energy = [0.0]
    for (t0, w0), (t1, _w1) in zip(points, points[1:]):
        step = t1 - t0
        if step <= 0:
            continue
        held = w0 if step <= 10 else 0.0
        times.append(t1)
        energy.append(energy[-1] + held * step)
    # The last sample holds for one typical recording interval.
    steps = sorted(b - a for a, b in zip(times, times[1:]) if b > a)
    last_hold = min(steps[len(steps) // 2], 10.0) if steps else 1.0
    times.append(times[-1] + last_hold)
    energy.append(energy[-1] + points[-1][1] * last_hold)
    duration = times[-1] - times[0]
    best: dict[str, int] = {}
    for window in windows:
        if window > duration:
            continue
        top = 0.0
        j = 0
        for i in range(len(times)):
            end_time = times[i] + window
            while j < len(times) - 1 and times[j + 1] <= end_time:
                j += 1
            if j + 1 >= len(times) and times[j] < end_time:
                break
            # Interpolate energy at end_time inside segment j.
            if times[j] >= end_time or j + 1 >= len(times):
                e_end = energy[j]
            else:
                span = times[j + 1] - times[j]
                e_end = energy[j] + (energy[j + 1] - energy[j]) * (end_time - times[j]) / span
            top = max(top, (e_end - energy[i]) / window)
        label = f"{window // 60}min" if window >= 60 else f"{window}s"
        best[label] = int(round(top))
    return best


# --------------------------------------------------------------------------- history

_INDOOR = ("virtual", "indoor", "rodillo", "mywhoosh", "zwift", "trainer", "cinta", "treadmill")


def _is_indoor(activity: dict[str, Any]) -> bool:
    text = f"{activity.get('name') or ''} {activity.get('type') or ''} {activity.get('sub_sport') or ''}".lower()
    return any(word in text for word in _INDOOR)


def _in_window(activity: dict[str, Any], start: date, end: date) -> bool:
    when = activity_day(activity)
    return bool(when and start <= when <= end)


def _totals(activities: list[dict[str, Any]]) -> dict[str, Any]:
    by_sport: dict[str, dict[str, float]] = {}
    for activity in activities:
        sport = str(activity.get("sport") or "other")
        bucket = by_sport.setdefault(sport, {"sessions": 0, "hours": 0.0, "km": 0.0, "load": 0.0,
                                             "sessions_without_load": 0})
        bucket["sessions"] += 1
        bucket["hours"] += (_number(activity.get("duration_s")) or 0) / 3600
        bucket["km"] += _number(activity.get("km")) or 0
        load = _number(activity.get("training_load"))
        if load is None:
            bucket["sessions_without_load"] += 1
        else:
            bucket["load"] += load
    return {sport: {"sessions": int(b["sessions"]), "hours": _round(b["hours"]), "km": _round(b["km"]),
                    "load": _round(b["load"], 0), "sessions_without_load": int(b["sessions_without_load"])}
            for sport, b in sorted(by_sport.items())}


def _pct(new: float | None, old: float | None) -> float | None:
    if new is None or not old:
        return None
    return _round((new - old) / old * 100)


def _median(values: list[float]) -> float | None:
    clean = sorted(v for v in values if v is not None)
    if not clean:
        return None
    mid = len(clean) // 2
    return clean[mid] if len(clean) % 2 else (clean[mid - 1] + clean[mid]) / 2


def _efficiency(activity: dict[str, Any]) -> tuple[str, float] | None:
    hr = _number(activity.get("avg_hr"))
    if not hr:
        return None
    if activity.get("sport") == "cycling":
        power = _number(activity.get("normalized_power")) or _number(activity.get("avg_power"))
        return ("watts_per_beat", power / hr) if power else None
    if activity.get("sport") == "running" and not _is_indoor(activity):
        speed = _speed_kmh(activity)
        return ("metres_per_beat", speed * 1000 / 60 / hr) if speed else None
    return None


def history_summary(activities: list[dict[str, Any]], today: date, window_days: int = 90,
                    sport: str | None = None, ftp_w: float | None = None,
                    compare_last: int = 3) -> dict[str, Any]:
    """Totals, weekly load, efficiency trends and best sessions over a window, computed in code."""
    pool = [a for a in activities if sport is None or a.get("sport") == sport]
    start = today - timedelta(days=window_days - 1)
    previous_start = start - timedelta(days=window_days)
    current = [a for a in pool if _in_window(a, start, today)]
    previous = [a for a in pool if _in_window(a, previous_start, start - timedelta(days=1))]
    oldest = min((activity_day(a) for a in activities if activity_day(a)), default=None)
    result: dict[str, Any] = {
        "window": {"from": start.isoformat(), "to": today.isoformat(), "days": window_days},
        "previous_window": {"from": previous_start.isoformat(), "to": (start - timedelta(days=1)).isoformat()},
        "data_from": oldest.isoformat() if oldest else None,
        "totals": _totals(current),
        "previous_totals": _totals(previous),
    }
    if oldest and oldest > previous_start:
        result["previous_window_partial"] = True
    changes = {}
    for name, now_bucket in result["totals"].items():
        before = result["previous_totals"].get(name) or {}
        changes[name] = {key: _pct(now_bucket.get(key), before.get(key)) for key in ("hours", "km", "sessions", "load")}
    result["change_pct_vs_previous"] = changes

    # Weekly load (Monday to Sunday).
    weeks: dict[date, list[dict[str, Any]]] = {}
    for activity in current:
        when = activity_day(activity)
        weeks.setdefault(when - timedelta(days=when.weekday()), []).append(activity)
    weekly = []
    for monday, items in sorted(weeks.items()):
        load = sum(_number(a.get("training_load")) or 0 for a in items)
        top = sorted(items, key=lambda a: _number(a.get("training_load")) or 0, reverse=True)[:3]
        weekly.append({"week_start": monday.isoformat(), "load": _round(load, 0),
                       "hours": _round(sum((_number(a.get("duration_s")) or 0) for a in items) / 3600),
                       "sessions": len(items),
                       "top_activities": [{"date": activity_day(a).isoformat(), "name": a.get("name"),
                                           "sport": a.get("sport"),
                                           "training_load": _round(_number(a.get("training_load")), 0)}
                                          for a in top]})
    result["weekly_load"] = weekly
    if any(w["load"] for w in weekly):
        result["peak_week"] = max(weekly, key=lambda w: w["load"] or 0)
        no_load = sorted(name for name, bucket in result["totals"].items()
                         if bucket["sessions"] and bucket["sessions_without_load"] == bucket["sessions"])
        if no_load:
            result["load_counts_only"] = sorted(set(result["totals"]) - set(no_load))

    # Efficiency trend per sport: first half of the window against the second half.
    middle = start + timedelta(days=window_days // 2)
    trends = {}
    everyone = [a for a in activities if _in_window(a, start, today)]
    for name in sorted({str(a.get("sport")) for a in everyone}):
        early, late, metric = [], [], None
        for activity in everyone:
            if activity.get("sport") != name:
                continue
            found = _efficiency(activity)
            if not found:
                continue
            metric = found[0]
            (early if activity_day(activity) < middle else late).append(found[1])
        if metric and len(early) >= 2 and len(late) >= 2:
            first, second = _median(early), _median(late)
            trends[name] = {"metric": metric, "compares": f"primera mitad frente a segunda mitad de los {window_days} días",
                            "first_half_median": _round(first, 2),
                            "second_half_median": _round(second, 2), "sessions": [len(early), len(late)],
                            "change_pct": _pct(second, first),
                            "direction": "improved" if second > first * 1.02 else
                                         "worse" if second < first * 0.98 else "stable"}
        elif metric:
            trends[name] = {"metric": metric, "note": "pocas sesiones comparables con pulso"}
    result["efficiency_trend"] = trends

    # Best session per sport, with the criterion used.
    best = {}
    rides = [a for a in current if a.get("sport") == "cycling"
             and (_number(a.get("duration_s")) or 0) >= 1800 and _number(a.get("normalized_power"))]
    if rides:
        ride = max(rides, key=lambda a: _number(a.get("normalized_power")))
        best["cycling"] = {"criterion": "mayor potencia normalizada en salidas de 30 min o más",
                           **activity_facts(ride, ftp_w)}
    runs = [a for a in current if a.get("sport") == "running" and (_number(a.get("km")) or 0) >= 5
            and _pace_s_per_km(a)]
    if runs:
        run = min(runs, key=_pace_s_per_km)
        best["running"] = {"criterion": "ritmo medio más rápido en carreras de 5 km o más",
                           **activity_facts(run, ftp_w)}
    result["best_sessions"] = best

    # The last few comparable sessions of the latest kind.
    recent = sorted(pool, key=lambda a: (activity_day(a) or date.min, str(a.get("started_at") or "")))
    if recent and sport:
        last = recent[-1]
        duration = _number(last.get("duration_s")) or 0
        similar = [a for a in recent if duration and abs((_number(a.get("duration_s")) or 0) - duration)
                   <= duration * 0.35 and _is_indoor(a) == _is_indoor(last)]
        result["last_comparable_sessions"] = [activity_facts(a, ftp_w) for a in similar[-compare_last:]]
    return result


def wellness_trend(series: dict[date, dict[str, float]], today: date) -> dict[str, Any]:
    """Last 7 days against the previous 28 days, for each wellness metric."""
    days = sorted(d for d in series if d <= today)
    out: dict[str, Any] = {"days_with_data": len(days), "first_day": days[0].isoformat() if days else None}
    for metric in _FAVOURABLE:
        last = [v[metric] for d, v in series.items() if today - timedelta(days=6) <= d <= today and metric in v]
        before = [v[metric] for d, v in series.items()
                  if today - timedelta(days=34) <= d < today - timedelta(days=6) and metric in v]
        if not last:
            continue
        entry: dict[str, Any] = {"last_7d_mean": _round(sum(last) / len(last)), "days_7d": len(last)}
        if len(before) >= 7:
            mean = sum(before) / len(before)
            entry.update({"previous_28d_mean": _round(mean), "days_28d": len(before),
                          "change_pct": _pct(entry["last_7d_mean"], mean)})
        out[metric] = entry
    return out
