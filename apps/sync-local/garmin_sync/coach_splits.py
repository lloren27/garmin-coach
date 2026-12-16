"""Conservative normalization and integrity checks for Garmin lap records."""
from __future__ import annotations

import math
import re
from collections import Counter
from typing import Any


DISTANCE_TOLERANCE_M = 1.0
DURATION_TOLERANCE_S = 1.0
SPEED_ABS_TOLERANCE_MPS = 0.002
SPEED_REL_TOLERANCE = 0.0005
DURATION_FIELDS = ("duration", "movingDuration", "elapsedDuration")
GARMIN_UNITS = {
    "distance": "m",
    "duration": "s",
    "speed": "m/s",
    "heart_rate": "bpm",
    "power": "W",
}
def _number(record: dict[str, Any], key: str, issues: list[str], warnings: list[str]) -> float | None:
    if key not in record:
        return None
    value = record[key]
    if value is None:
        warnings.append(f"{key}_null")
        return None
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        issues.append(f"{key}_not_numeric")
        return None
    value = float(value)
    if not math.isfinite(value) or value < 0:
        issues.append(f"{key}_invalid")
        return None
    return value


def _records(response: dict[str, Any], key: str) -> list[dict[str, Any]]:
    value = response.get(key)
    if isinstance(value, dict):
        value = value.get(key)
    if not isinstance(value, list):
        return []
    return [item for item in value if isinstance(item, dict)]


def _duration_evidence(lap: dict[str, Any]) -> dict[str, Any]:
    distance = lap["distance_m"]
    average_speed = lap["average_speed_mps"]
    matches = []
    candidates = {}
    if distance is None or distance <= 0 or average_speed is None or average_speed <= 0:
        return {"status": "insufficient_metrics", "candidates": candidates, "matching_fields": matches}
    tolerance = max(SPEED_ABS_TOLERANCE_MPS, abs(average_speed) * SPEED_REL_TOLERANCE)
    for field in DURATION_FIELDS:
        duration = lap[f"{field}_s"]
        if duration is None or duration <= 0:
            continue
        calculated_speed = distance / duration
        difference = abs(calculated_speed - average_speed)
        candidates[field] = {
            "calculated_speed_mps": calculated_speed,
            "garmin_speed_mps": average_speed,
            "difference_mps": difference,
            "tolerance_mps": tolerance,
            "matches": difference <= tolerance,
        }
        if difference <= tolerance:
            matches.append(field)
    status = "unique_match" if len(matches) == 1 else "ambiguous" if matches else "no_match"
    return {"status": status, "candidates": candidates, "matching_fields": matches}


def _lap_completeness(record: dict[str, Any], lap: dict[str, Any]) -> str:
    for key in ("isIncomplete", "isPartial", "partial"):
        value = record.get(key)
        if type(value) is bool:
            return "incomplete" if value else "complete"
    return "indeterminate"


def _resolve_completeness(laps: list[dict[str, Any]], issues: list[str]) -> None:
    distances = [lap["distance_m"] for lap in laps if lap["distance_m"] and lap["distance_m"] > 0]
    if len(distances) < 3:
        return
    rounded = [round(distance, 1) for distance in distances]
    common_distance, occurrences = Counter(rounded).most_common(1)[0]
    if occurrences < 2:
        return
    final = max(laps, key=lambda lap: lap["lap_index"] or -1)
    if final["completeness"] != "indeterminate" or final["distance_m"] is None:
        return
    if final["distance_m"] < common_distance * 0.5 and final["lap_index"] is not None:
        final["candidate_incomplete"] = True


def normalize_garmin_splits(
    activity: dict[str, Any],
    summary: dict[str, Any],
    response: dict[str, Any],
    *,
    units: dict[str, str] | None = None,
) -> dict[str, Any]:
    """Normalize a trusted activity's lapDTOs without inferring their semantics."""
    if activity.get("sport") not in {"running", "cycling"}:
        raise ValueError("unsupported_sport")
    if activity.get("has_conflict"):
        raise ValueError("activity_identity_conflict")
    sources = activity.get("source_records")
    garmin_ids = {
        str(item.get("source_activity_id"))
        for item in sources or []
        if isinstance(item, dict) and item.get("source") == "garmin" and item.get("source_activity_id")
    }
    if len(garmin_ids) != 1:
        raise ValueError("garmin_identity_missing_or_ambiguous")

    issues: list[str] = []
    warnings: list[str] = []
    unit_values = dict(GARMIN_UNITS)
    if units is not None:
        for name, value in units.items():
            if name in GARMIN_UNITS and value != GARMIN_UNITS[name]:
                issues.append(f"unknown_{name}_unit")
            elif name not in GARMIN_UNITS:
                issues.append("unknown_unit_key")
            else:
                unit_values[name] = value

    raw_laps = _records(response, "lapDTOs")
    expected_count = summary.get("lapCount")
    if isinstance(expected_count, bool) or not isinstance(expected_count, int) or expected_count < 0:
        issues.append("lap_count_invalid")
        expected_count = None
    count_matches = expected_count is not None and expected_count == len(raw_laps)
    if expected_count is not None and not count_matches:
        issues.append("lap_count_mismatch")

    laps = []
    indices = []
    for position, raw in enumerate(raw_laps):
        lap_issues: list[str] = []
        lap_warnings: list[str] = []
        index_value = raw.get("lapIndex")
        if isinstance(index_value, bool) or not isinstance(index_value, int) or index_value < 0:
            issues.append("lap_index_invalid")
            lap_index = None
        else:
            lap_index = index_value
            indices.append(lap_index)
        metrics = {
            "distance_m": _number(raw, "distance", lap_issues, lap_warnings),
            "duration_s": _number(raw, "duration", lap_issues, lap_warnings),
            "movingDuration_s": _number(raw, "movingDuration", lap_issues, lap_warnings),
            "elapsedDuration_s": _number(raw, "elapsedDuration", lap_issues, lap_warnings),
            "average_speed_mps": _number(raw, "averageSpeed", lap_issues, lap_warnings),
            "heart_rate_bpm": _number(raw, "averageHR", lap_issues, lap_warnings),
            "max_heart_rate_bpm": _number(raw, "maxHR", lap_issues, lap_warnings),
            "power_w": _number(raw, "averagePower", lap_issues, lap_warnings),
            "max_power_w": _number(raw, "maxPower", lap_issues, lap_warnings),
            "normalized_power_w": _number(raw, "normalizedPower", lap_issues, lap_warnings),
        }
        metric_status = {}
        for field, source in (
            ("distance_m", "distance"), ("duration_s", "duration"),
            ("movingDuration_s", "movingDuration"), ("elapsedDuration_s", "elapsedDuration"),
            ("average_speed_mps", "averageSpeed"), ("heart_rate_bpm", "averageHR"),
            ("max_heart_rate_bpm", "maxHR"), ("power_w", "averagePower"),
            ("max_power_w", "maxPower"), ("normalized_power_w", "normalizedPower"),
        ):
            # Distinguish a field Garmin did not send, an explicit null and an unusable value;
            # zero is a valid reported value and stays "present".
            if source not in raw:
                metric_status[field] = "not_reported"
            elif raw[source] is None:
                metric_status[field] = "null"
            elif metrics[field] is None:
                metric_status[field] = "invalid"
            else:
                metric_status[field] = "present"
        if metrics["distance_m"] is None or metrics["distance_m"] <= 0:
            issues.append(f"lap_{position + 1}_distance_unavailable")
        for issue in lap_issues:
            issues.append(f"lap_{position + 1}_{issue}")
        warnings.extend(f"lap_{position + 1}_{warning}" for warning in lap_warnings)
        section = raw.get("sectionTypeDTO")
        section_type = None
        if isinstance(section, dict):
            section_type = section.get("sectionTypeKey") or section.get("key")
        if not isinstance(section_type, str):
            section_type = None
        completeness = _lap_completeness(raw, metrics)
        lap = {
            "lap_index": lap_index,
            "message_index": raw.get("messageIndex") if type(raw.get("messageIndex")) is int else None,
            "record_type": "recorded_lap",
            "section_type": section_type,
            **metrics,
            "metric_status": metric_status,
            "completeness": completeness,
            "candidate_incomplete": False,
            "metric_provenance": {
                key: f"garmin.lapDTOs.{source}"
                for key, source in (
                    ("distance_m", "distance"), ("duration_s", "duration"),
                    ("movingDuration_s", "movingDuration"), ("elapsedDuration_s", "elapsedDuration"),
                    ("average_speed_mps", "averageSpeed"), ("heart_rate_bpm", "averageHR"),
                    ("max_heart_rate_bpm", "maxHR"),
                    ("power_w", "averagePower"), ("max_power_w", "maxPower"),
                    ("normalized_power_w", "normalizedPower"),
                )
            },
        }
        lap["duration_evidence"] = _duration_evidence(lap)
        matches = lap["duration_evidence"]["matching_fields"]
        lap["duration_basis"] = matches[0] if len(matches) == 1 else None
        if lap["duration_basis"]:
            lap["calculated_speed_mps"] = lap["distance_m"] / lap[f"{lap['duration_basis']}_s"]
            lap["calculated_speed_provenance"] = "python.distance_m / selected_duration_s"
        else:
            lap["calculated_speed_mps"] = None
            lap["calculated_speed_provenance"] = None
        laps.append(lap)

    indices_complete = False
    if len(indices) == len(raw_laps):
        if len(set(indices)) != len(indices):
            issues.append("lap_index_duplicate")
        else:
            zero_based = list(range(len(raw_laps)))
            one_based = list(range(1, len(raw_laps) + 1))
            indices_complete = sorted(indices) in (zero_based, one_based)
            if not indices_complete:
                issues.append("lap_index_gap_or_unexpected_range")

    total_distance = _number(summary, "distance", issues, warnings)
    lap_distances = [lap["distance_m"] for lap in laps]
    distance_sum = sum(lap_distances) if lap_distances and all(value is not None for value in lap_distances) else None
    distance_delta = abs(distance_sum - total_distance) if distance_sum is not None and total_distance is not None else None
    distance_matches = distance_delta is not None and distance_delta <= DISTANCE_TOLERANCE_M
    if distance_delta is None:
        issues.append("distance_reconciliation_unavailable")
    elif not distance_matches:
        issues.append("distance_total_mismatch")

    duration_totals: dict[str, dict[str, Any]] = {}
    for field in DURATION_FIELDS:
        summary_value = _number(summary, field, issues, warnings)
        lap_values = [lap[f"{field}_s"] for lap in laps]
        summed = sum(lap_values) if lap_values and all(value is not None for value in lap_values) else None
        delta = abs(summed - summary_value) if summed is not None and summary_value is not None else None
        matches = delta is not None and delta <= DURATION_TOLERANCE_S
        duration_totals[field] = {
            "lap_sum_s": summed,
            "summary_s": summary_value,
            "difference_s": delta,
            "matches": matches if delta is not None else None,
            "tolerance_s": DURATION_TOLERANCE_S,
        }
        if summary_value is not None and delta is None:
            issues.append(f"{field}_reconciliation_unavailable")
        elif delta is not None and not matches:
            issues.append(f"{field}_total_mismatch")

    _resolve_completeness(laps, issues)
    integrity_verified = not issues and count_matches and indices_complete and distance_matches
    if expected_count == 0 and not raw_laps:
        integrity_verified = not issues

    eligible = [lap for lap in laps if lap["completeness"] == "complete"]
    bases = {lap["duration_basis"] for lap in eligible}
    ranking = {"available": False, "reason": "insufficient_verified_data", "scope": "confirmed_complete_laps"}
    if not integrity_verified:
        ranking["reason"] = "lap_integrity_unverified"
    elif len(eligible) < 2:
        ranking["reason"] = "fewer_than_two_confirmed_complete_laps"
    elif len(bases) != 1 or None in bases:
        ranking["reason"] = "duration_basis_not_comparable"
    else:
        basis = next(iter(bases))
        values = []
        for lap in eligible:
            duration = lap[f"{basis}_s"]
            distance = lap["distance_m"]
            if duration is None or duration <= 0 or distance is None or distance <= 0:
                continue
            ratio = duration / distance
            values.append((ratio, lap))
        if len(values) == len(eligible):
            fastest, slowest = (min(values, key=lambda item: item[0]), max(values, key=lambda item: item[0]))
            if activity["sport"] == "running":
                metric = "pace_s_per_km"
                fastest_value, slowest_value = fastest[0] * 1000, slowest[0] * 1000
            else:
                metric = "speed_kmh"
                fastest_value, slowest_value = 3.6 / fastest[0], 3.6 / slowest[0]
            ranking = {
                "available": True,
                "scope": "confirmed_complete_laps_only",
                "duration_basis": basis,
                "metric": metric,
                "fastest_lap_index": fastest[1]["lap_index"],
                "fastest_value": fastest_value,
                "slowest_lap_index": slowest[1]["lap_index"],
                "slowest_value": slowest_value,
                "excluded_lap_count": len(laps) - len(eligible),
            }

    fastest_splits = []
    for key, raw_value in summary.items():
        match = re.fullmatch(r"fastestSplit_(\d+)", key)
        if not match:
            continue
        if isinstance(raw_value, bool) or not isinstance(raw_value, (int, float)) or not math.isfinite(float(raw_value)) or raw_value <= 0:
            warnings.append(f"{key}_invalid")
            continue
        distance_m = int(match.group(1))
        equivalent = [
            lap for lap in eligible
            if lap["distance_m"] is not None
            and abs(lap["distance_m"] - distance_m) <= DISTANCE_TOLERANCE_M
        ] if integrity_verified else []
        bases = {lap["duration_basis"] for lap in equivalent}
        comparable = bool(equivalent) and len(bases) == 1 and None not in bases
        contradictions = []
        basis = equivalent[0]["duration_basis"] if comparable else None
        if basis:
            contradictions = [
                lap["lap_index"] for lap in equivalent
                if lap[f"{basis}_s"] is not None and lap[f"{basis}_s"] < float(raw_value) - DURATION_TOLERANCE_S
            ]
        fastest_splits.append({
            "distance_m": distance_m,
            "time_s": float(raw_value),
            "semantic": "garmin_best_by_distance_method_unverified",
            "position_in_activity": None,
            "equivalent_complete_laps": [lap["lap_index"] for lap in equivalent],
            "comparison_duration_basis": basis,
            "contradictory_faster_laps": contradictions,
            "comparison_status": "contradiction" if contradictions else "comparable" if comparable else "incomparable",
        })

    event_records = _records(response, "eventDTOs")
    event_value = response.get("eventDTOs")
    event_count = len(event_records) if isinstance(event_value, list) else (
        event_value.get("count") if isinstance(event_value, dict) else None
    )
    return {
        "activity": {
            "activity_ref": activity.get("activity_ref"),
            "provider": "garmin",
            "sport": activity["sport"],
        },
        "units": unit_values,
        "laps": laps,
        "record_semantics": {
            "lapDTOs_are_recorded_laps": True,
            "hasSplits": summary.get("hasSplits"),
            "hasIntensityIntervals": summary.get("hasIntensityIntervals"),
            "eventDTO_count": event_count,
            "intervals_inferred": False,
        },
        "integrity": {
            "verified": integrity_verified,
            "lap_count_expected": expected_count,
            "lap_count_received": len(raw_laps),
            "lap_count_matches": count_matches,
            "indices_complete": indices_complete,
            "distance_sum_m": distance_sum,
            "activity_distance_m": total_distance,
            "distance_difference_m": distance_delta,
            "distance_tolerance_m": DISTANCE_TOLERANCE_M,
            "duration_totals": duration_totals,
            "issues": list(dict.fromkeys(issues)),
            "warnings": list(dict.fromkeys(warnings)),
        },
        "ranking": ranking,
        "fastest_splits_by_distance": fastest_splits,
        "best_continuous_segment": {"available": False, "reason": "lapDTOs_are_not_trackpoint_windows"},
    }