"""Derived, read-only insights for the web: intensity, weekly load and form.

The thresholds mirror the coach analytics on the Mac (coach_analytics.activity_facts) so the
web and the coach never disagree about how hard a session was.
"""
from __future__ import annotations

from datetime import date, timedelta
from math import isfinite
import re
from typing import Any

LEVELS = ("easy", "moderate", "hard", "very_hard")
_PACE = re.compile(r"^[0-9]{1,2}:[0-5][0-9]$")

# document key -> output key, numbers only.
DETAIL_NUMBERS = (
    ("avg_speed_kmh", "avg_speed_kmh"),
    ("avg_power", "avg_power_w"),
    ("normalized_power", "normalized_power_w"),
    ("max_power", "max_power_w"),
    ("training_load", "training_load"),
    ("tss", "tss"),
    ("variability_index", "variability_index"),
    ("elevation_gain_m", "elevation_gain_m"),
    ("calories", "calories"),
    ("training_effect", "aerobic_te"),
    ("anaerobic_training_effect", "anaerobic_te"),
    ("decoupling_pct", "decoupling_pct"),
    ("efficiency_factor", "efficiency_factor"),
)


def number(value: Any) -> float | None:
    """Unwrap {"value": x} and reject bools, NaN and infinities."""
    if isinstance(value, dict):
        value = value.get("value")
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    try:
        result = float(value)
    except OverflowError:
        return None
    return result if isfinite(result) else None


def _positive(value: Any) -> float | None:
    result = number(value)
    return result if result is not None and result > 0 else None


def _round(value: float | None, digits: int = 0) -> float | int | None:
    if value is None:
        return None
    return int(round(value)) if digits == 0 else round(value, digits)


def intensity_factor(document: dict[str, Any]) -> float | None:
    factor = _positive(document.get("intensity_factor"))
    if factor is not None:
        return factor / 100 if factor > 3 else factor
    power = _positive(document.get("normalized_power"))
    ftp = _positive(document.get("ftp_at_activity")) or _positive(document.get("rolling_ftp"))
    return power / ftp if power and ftp else None


def intensity(document: dict[str, Any]) -> dict[str, Any] | None:
    """How hard a session was: by power (IF) when there is one, else by Garmin Training Effect."""
    if not isinstance(document, dict):
        return None
    factor = intensity_factor(document)
    if factor is not None:
        level = 0 if factor < 0.75 else 1 if factor < 0.85 else 2 if factor < 0.95 else 3
        return {"level": LEVELS[level], "basis": "intensity_factor", "value": round(factor, 2)}
    effects = [v for v in (_positive(document.get("training_effect")),
                           _positive(document.get("anaerobic_training_effect"))) if v is not None]
    if effects:
        effect = max(effects)
        level = 0 if effect < 3 else 1 if effect < 4 else 2 if effect < 5 else 3
        return {"level": LEVELS[level], "basis": "training_effect", "value": round(effect, 1)}
    return None


def training_load(document: dict[str, Any]) -> float | int | None:
    return _round(_positive(document.get("training_load"))) if isinstance(document, dict) else None


def detail_metrics(document: dict[str, Any], sport: str) -> dict[str, Any]:
    """Per-sport metrics for the activity detail; missing or invalid values are left out."""
    if not isinstance(document, dict):
        return {}
    result: dict[str, Any] = {}
    for source, output in DETAIL_NUMBERS:
        # Decoupling can be negative (HR drifting down); every other metric must be positive.
        value = number(document.get(source)) if output == "decoupling_pct" else _positive(document.get(source))
        if value is None:
            continue
        digits = 2 if output in {"intensity_factor", "efficiency_factor", "variability_index"} else 1 \
            if output in {"avg_speed_kmh", "aerobic_te", "anaerobic_te", "decoupling_pct"} else 0
        result[output] = _round(value, digits)
    if (factor := intensity_factor(document)) is not None:
        result["intensity_factor"] = round(factor, 2)
    pace = document.get("pace")
    if sport == "running" and isinstance(pace, str) and _PACE.match(pace):
        result["pace"] = pace
    if sport == "running":
        result.pop("avg_speed_kmh", None)
    if sport == "strength":
        for key in ("avg_speed_kmh", "elevation_gain_m"):
            result.pop(key, None)
    if document.get("indoor") is True:
        result["indoor"] = True
    return result


def weekly_load(week_rows: list[dict[str, Any]], previous_rows: list[dict[str, Any]],
                monday: date, weeks: int = 4) -> dict[str, Any]:
    """Load of the selected week against the average of the `weeks` weeks before it.

    Rows are (day, sport, document) projections. Weeks with no recorded load count as zero
    only after the first week that has any load, so a short history does not drag the mean.
    """
    def total(rows):
        return sum(load for row in rows if (load := training_load(row["document"])) is not None)

    per_sport: dict[str, float] = {}
    for row in week_rows:
        load = training_load(row["document"])
        if load is not None:
            per_sport[row["sport"]] = per_sport.get(row["sport"], 0) + load
    week_total = total(week_rows)
    buckets = []
    for index in range(weeks, 0, -1):
        start = monday - timedelta(days=7 * index)
        end = start + timedelta(days=7)
        buckets.append(total([row for row in previous_rows if start <= row["day"] < end]))
    while buckets and buckets[0] == 0:
        buckets.pop(0)
    average = round(sum(buckets) / len(buckets)) if buckets else None
    change = round((week_total - average) / average * 100) if average else None
    return {
        "total": round(week_total),
        "by_sport": {sport: round(value) for sport, value in per_sport.items()},
        "previous_weeks_average": average,
        "previous_weeks_counted": len(buckets),
        "change_pct": change,
        "sessions_with_load": sum(1 for row in week_rows if training_load(row["document"]) is not None),
        "sessions": len(week_rows),
    }


def form_status(tsb: float) -> str:
    """intervals.icu form zones (TSB = CTL - ATL)."""
    if tsb < -30:
        return "overreaching"
    if tsb < -10:
        return "productive"
    if tsb <= 5:
        return "balanced"
    if tsb <= 25:
        return "fresh"
    return "detraining"


def form(wellness_days: dict[str, dict[str, Any]], reference: date, max_age_days: int = 7) -> dict[str, Any] | None:
    """CTL/ATL/TSB on the latest day at or before `reference`, with the 7-day CTL change."""
    def metrics(day: date) -> dict[str, Any] | None:
        doc = wellness_days.get(day.isoformat())
        if not isinstance(doc, dict):
            return None
        ctl, atl = number(doc.get("ctl")), number(doc.get("atl"))
        if ctl is None or atl is None:
            return None
        tsb = number(doc.get("tsb"))
        source = doc["ctl"].get("source") if isinstance(doc.get("ctl"), dict) else None
        return {"ctl": ctl, "atl": atl, "tsb": tsb if tsb is not None else ctl - atl,
                "source": source if isinstance(source, str) else None}

    for offset in range(max_age_days + 1):
        day = reference - timedelta(days=offset)
        current = metrics(day)
        if current:
            break
    else:
        return None
    before = None
    for offset in range(7, 11):
        before = metrics(day - timedelta(days=offset))
        if before and before["source"] == current["source"]:
            break
        before = None
    return {
        "date": day.isoformat(),
        "ctl": round(current["ctl"], 1),
        "atl": round(current["atl"], 1),
        "tsb": round(current["tsb"], 1),
        "source": current["source"],
        "status": form_status(current["tsb"]),
        "ctl_change_7d": round(current["ctl"] - before["ctl"], 1) if before else None,
    }
