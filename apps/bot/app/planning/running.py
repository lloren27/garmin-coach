"""Running rules for the goal planner (Stage 5).

Implements docs/superpowers/specs/2026-12-19-running-training-rules.md: race category and estimated
duration, working threshold pace (and its sources), pace / heart-rate / feel targets, long run
progression and ceiling per distance, session templates per distance and phase, taper per distance,
the calibration test, pain and history rules, and the checks on a generated week.

Nothing here is fixed for one athlete: every number comes from the data of whoever creates the plan.
Deterministic: no language model decides numbers.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from datetime import date
from math import isfinite
import re
from typing import Any

from . import cycling

RUN_SPORTS = {"running", "trail", "run", "trail_running", "treadmill_running"}
MODES = ("pace", "hr", "rpe")
RIEGEL = 1.06
HALF_KM = 21.0975
THRESHOLD_FROM_HALF = 0.97      # threshold pace ≈ half-marathon pace × 0.97 (3 % faster)
THRESHOLD_FROM_5K_SPEED = 0.94  # threshold speed ≈ 5K speed × 0.94 (calibration with a 5 km)
FASTEST_RUN_FACTOR = 0.92       # threshold pace ≈ fastest recent training run pace × 0.92 (rough estimate)
GAP = 0.05                      # profile vs evidence disagreement that changes the working pace
STALE_DAYS = 180
TRAIL_DENSITY = 25              # m/km: above this a running course is treated as trail
TRAIL_TERRAIN = 1.15
MAX_ROAD_KM = 45
MAX_TRAIL_KM = 50
MAX_TRAIL_ELEVATION = 3000
MIN_RUNS_6W = 6
LONG_STEP_MIN = 10
LONG_MIN_START = 50
LONG_UNKNOWN_START = 75
WEEKLY_RUN_RAMP = 0.10

CATEGORY_LABELS = {"5k": "5K", "10k": "10K", "half": "media maratón", "marathon": "maratón", "trail": "trail"}
MIN_RUN_DAYS = {"5k": 3, "10k": 3, "half": 3, "marathon": 4, "trail": 3}
MIN_WEEKS = {"5k": 6, "10k": 6, "half": 8, "marathon": 12, "trail": 10}
LONG_CEILING = {"5k": 75, "10k": 90, "half": 110, "marathon": 165}
LONG_SHARE = {"5k": 0.30, "10k": 0.30, "half": 0.30, "marathon": 0.35, "trail": 0.35}
NO_QUALITY_DAYS = {"5k": 3, "10k": 3, "half": 4, "marathon": 5, "trail": 4}
REST_AFTER_RACE = {"5k": 3, "10k": 3, "half": 5, "marathon": 7, "trail": 7}
RACE_WEEK = {"5k": 0.60, "10k": 0.60, "half": 0.50, "marathon": 0.45, "trail": 0.50}

# zone -> (% of threshold speed low, high, RPE text, heart-rate key)
ZONES = {
    "easy": (0.75, 0.85, "RPE 2–3, conversación fluida", "easy"),
    "steady": (0.86, 0.92, "RPE 4–5", "marathon"),
    "threshold": (0.97, 1.02, "RPE 7, solo palabras sueltas", "threshold"),
    "vo2": (1.05, 1.10, "RPE 8–9", "vo2"),
    "strides": (1.15, 1.25, "rápido y relajado", "vo2"),
    "hills": (1.05, 1.10, "RPE 8, fuerte en la subida, trote suave al bajar", "vo2"),
}
# race pace zones: distance in km used to predict the pace with Riegel, RPE and heart-rate key
RACE_PACES = {
    "r5k": (5.0, "RPE 8–9", "vo2"),
    "r10k": (10.0, "RPE 7–8", "vo2"),
    "rhalf": (HALF_KM, "RPE 6", "half"),
    "rmarathon": (42.195, "RPE 4–5", "marathon"),
}


class UnsupportedRace(ValueError):
    pass


def _num(value: Any) -> float | None:
    if isinstance(value, dict):
        value = value.get("value")
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    value = float(value)
    return value if isfinite(value) else None


def _day(value: Any) -> date | None:
    try:
        return date.fromisoformat(str(value)[:10])
    except ValueError:
        return None


# ---------------------------------------------------------------- paces and times

def parse_pace(value: Any) -> float | None:
    """Seconds per km from "4:51", "4:51/km", 291 or {"value": ...}; None when it is not a running pace."""
    if isinstance(value, dict):
        value = value.get("value", value.get("pace"))
    if isinstance(value, str):
        match = re.search(r"(\d{1,2}):([0-5]\d)", value)
        if not match:
            try:
                value = float(value.replace(",", "."))
            except ValueError:
                return None
        else:
            value = int(match.group(1)) * 60 + int(match.group(2))
    seconds = _num(value)
    return seconds if seconds and 150 <= seconds <= 720 else None


def parse_duration(value: Any) -> float | None:
    """Seconds from "3:41:00", "45:30", "1:45" (h:mm when the first part is small) or a number of seconds."""
    if isinstance(value, str):
        parts = value.strip().split(":")
        try:
            numbers = [float(p) for p in parts]
        except ValueError:
            return None
        if len(numbers) == 3:
            return numbers[0] * 3600 + numbers[1] * 60 + numbers[2]
        if len(numbers) == 2:
            # "1:45" is 1 h 45 for a race goal; "45:30" is minutes and seconds.
            return numbers[0] * 3600 + numbers[1] * 60 if numbers[0] < 10 else numbers[0] * 60 + numbers[1]
        return None
    seconds = _num(value)
    return seconds if seconds and seconds > 0 else None


def fmt_pace(seconds: float) -> str:
    seconds = int(round(seconds))
    return f"{seconds // 60}:{seconds % 60:02d}"


def fmt_time(seconds: float) -> str:
    seconds = int(round(seconds))
    hours, rest = divmod(seconds, 3600)
    return f"{hours}:{rest // 60:02d}:{rest % 60:02d}" if hours else f"{rest // 60}:{rest % 60:02d}"


def riegel(time_s: float, from_km: float, to_km: float) -> float:
    return time_s * (to_km / from_km) ** RIEGEL


def threshold_from_result(distance_km: float, time_s: float) -> float:
    """Threshold pace (s/km) from a race result: predicted half-marathon pace × 0.97."""
    half = riegel(time_s, distance_km, HALF_KM)
    return half / HALF_KM * THRESHOLD_FROM_HALF


def predict_time(threshold_pace: float, distance_km: float) -> float:
    """Race time (s) for a distance from the threshold pace, taken as the pace for 1 hour."""
    one_hour_km = 3600 / threshold_pace
    return riegel(3600, one_hour_km, distance_km)


# ---------------------------------------------------------------- course

def _name_distance(name: str) -> float | None:
    text = name.lower()
    if "media" in text or "half" in text or "21k" in text:
        return HALF_KM
    if "maratón" in text or "maraton" in text or "marathon" in text:
        return 42.195
    match = re.search(r"\b(5|10|15)\s?k(m)?\b", text)
    return float(match.group(1)) if match else None


def category(distance_km: float, trail: bool) -> str:
    if trail:
        return "trail"
    if distance_km <= 7.5:
        return "5k"
    if distance_km <= 15:
        return "10k"
    if distance_km <= 30:
        return "half"
    return "marathon"


def course_profile(goal: dict[str, Any]) -> dict[str, Any]:
    """Distance, elevation, category and effort km of a running goal; raises UnsupportedRace."""
    event = goal.get("event") or {}
    sports = [str(s).lower() for s in event.get("sports") or []]
    name = event.get("name") or "Objetivo"
    courses = [c for c in event.get("courses") or [] if isinstance(c, dict)]
    warnings: list[str] = []
    course = None
    if goal.get("course_name"):
        course = next((c for c in courses if c.get("name") == goal["course_name"]), None)
    if course is None and courses:
        with_distance = [c for c in courses if _num(c.get("distance_km"))]
        course = max(with_distance, key=lambda c: _num(c["distance_km"])) if with_distance else courses[0]
        if len(courses) > 1:
            warnings.append(f"{name}: no has elegido recorrido; uso el más largo ({course.get('name')}).")
    distance = _num((course or {}).get("distance_km")) or _name_distance(f"{name} {(course or {}).get('name') or ''}")
    if not distance:
        raise UnsupportedRace(f"{name}: indica la distancia del recorrido para planificar la carrera.")
    elevation = _num((course or {}).get("elevation_m"))
    density = elevation / distance if elevation is not None else None
    trail = "trail" in sports or (density is not None and density > TRAIL_DENSITY)
    start, end = str(event.get("start_date") or "")[:10], str(event.get("end_date") or "")[:10]
    if end and start and end > start:
        raise UnsupportedRace(f"{name}: las carreras por etapas no están admitidas.")
    if set(sports) & {"track", "ocr", "hyrox", "obstacle"}:
        raise UnsupportedRace(f"{name}: pista y carreras de obstáculos no están admitidas todavía.")
    if trail and (distance > MAX_TRAIL_KM or (elevation or 0) > MAX_TRAIL_ELEVATION):
        raise UnsupportedRace(f"{name}: el planificador llega a trails de {MAX_TRAIL_KM} km y "
                              f"{MAX_TRAIL_ELEVATION:,} m positivos.".replace(",", "."))
    if not trail and distance > MAX_ROAD_KM:
        raise UnsupportedRace(f"{name}: más de {MAX_ROAD_KM} km es una ultra; no está admitida.")
    if trail and elevation is None:
        warnings.append(f"{name}: añade el desnivel del recorrido para ajustar el plan.")
    kind = category(distance, trail)
    effort_km = distance + (elevation or 0) / 100 if trail else distance
    target = goal.get("target") if isinstance(goal.get("target"), dict) else {}
    target_s = parse_duration(target.get("value")) if target.get("kind") == "time" else None
    return {"name": name, "category": kind, "distance_km": round(distance, 3), "elevation_m": elevation,
            "density": round(density, 1) if density is not None else None, "effort_km": round(effort_km, 2),
            "target_s": target_s, "warnings": warnings}


# ---------------------------------------------------------------- history

def runs(activities: list[dict[str, Any]] | None) -> list[dict[str, Any]]:
    return [a for a in activities or [] if isinstance(a, dict) and str(a.get("sport") or "").lower() in RUN_SPORTS]


def _minutes(activity: dict[str, Any]) -> float:
    return (_num(activity.get("duration_s")) or 0) / 60


def _km(activity: dict[str, Any]) -> float | None:
    return _num(activity.get("km")) or _num(activity.get("distance_km"))


def baseline(activities: list[dict[str, Any]] | None, today: date) -> dict[str, Any]:
    """Runs in the last 6 weeks, longest run of the last 8, weekly running minutes (4 weeks), last run."""
    out = {"runs_6w": 0, "longest_min": None, "weekly_min_4w": 0.0, "last_run": None, "runs_90d": 0,
           "longest_8w_min": 0}
    total_4w = 0.0
    for run in runs(activities):
        day = _day(run.get("date"))
        if day is None or day > today:
            continue
        age = (today - day).days
        minutes = _minutes(run)
        if age <= 90:
            out["runs_90d"] += 1
        if age <= 42:
            out["runs_6w"] += 1
        if age <= 56 and minutes:
            out["longest_min"] = max(out["longest_min"] or 0, round(minutes))
        if age < 28:
            total_4w += minutes
        if out["last_run"] is None or day > out["last_run"]:
            out["last_run"] = day
    out["weekly_min_4w"] = round(total_4w / 4, 1)
    out["longest_8w_min"] = out["longest_min"] or 0
    return out


# ---------------------------------------------------------------- threshold pace

def _prediction_seconds(value: Any) -> float | None:
    seconds = parse_duration(value) if isinstance(value, str) else _num(value)
    return seconds if seconds and 600 <= seconds <= 30000 else None


def device_threshold(physiology: dict[str, Any] | None) -> dict[str, Any] | None:
    """Garmin lactate threshold pace (pace string, s/km, or speed in m/s; Garmin sometimes sends m/s ÷ 10)."""
    lactate = (physiology or {}).get("lactate_threshold") or {}
    if not isinstance(lactate, dict):
        return None
    pace = parse_pace(lactate.get("pace"))
    if pace is None:
        speed = _num(lactate.get("speed"))
        if speed and 0.15 <= speed <= 0.7:
            speed *= 10
        if speed and 1.5 <= speed <= 7:
            pace = 1000 / speed
    if pace is None:
        return None
    return {"pace": pace, "source": "garmin_lactate", "date": str(lactate.get("date") or "")[:10] or None,
            "hr": _num(lactate.get("heart_rate"))}


def evidence(activities: list[dict[str, Any]] | None, goals: list[dict[str, Any]] | None,
             physiology: dict[str, Any] | None, today: date) -> dict[str, Any] | None:
    """Recent evidence of threshold pace: Garmin race predictions, own race results, else fastest 20–60 min run."""
    predictions = (physiology or {}).get("race_predictions") or {}
    if isinstance(predictions, dict):
        for key, km in (("half_marathon", HALF_KM), ("ten_k", 10.0), ("marathon", 42.195), ("five_k", 5.0)):
            seconds = _prediction_seconds(predictions.get(key))
            if seconds:
                return {"pace": threshold_from_result(km, seconds), "source": "garmin_prediction",
                        "detail": f"Garmin predice {CATEGORY_LABELS.get(_cat_for(km), key)} en {fmt_time(seconds)}"}
    results = race_results(activities, goals, today)
    recent = [r for r in results if (today - r["date"]).days <= 90] or results[:1]
    if recent:
        best = recent[0]
        return {"pace": threshold_from_result(best["km"], best["time_s"]), "source": "race_result",
                "date": best["date"].isoformat(),
                "detail": f"hiciste {best['name']} ({best['km']:g} km) en {fmt_time(best['time_s'])}"}
    candidates = []
    for run in runs(activities):
        day, km, minutes = _day(run.get("date")), _km(run), _minutes(run)
        if day and km and 20 <= minutes <= 60 and 0 <= (today - day).days <= 56:
            candidates.append((minutes * 60 / km, km, minutes * 60, day))
    if candidates:
        # A training run is not a maximal effort: its pace is only a rough estimate (≈ 8 % slower than threshold).
        pace, km, seconds, day = min(candidates)
        return {"pace": pace * FASTEST_RUN_FACTOR, "source": "fastest_run", "date": day.isoformat(),
                "detail": f"tu carrera más rápida de 20–60 min de las últimas 8 semanas ({km:g} km a {fmt_pace(pace)}/km)"}
    return None


def _cat_for(km: float) -> str:
    return category(km, False)


def race_results(activities: list[dict[str, Any]] | None, goals: list[dict[str, Any]] | None,
                 today: date) -> list[dict[str, Any]]:
    """Runs on the day of a past running goal (or marked as a race) with a distance close to it, newest first."""
    past = []
    for goal in goals or []:
        event = (goal or {}).get("event") or {}
        when = _day(event.get("start_date"))
        if when is None or when > today or not set(map(str.lower, event.get("sports") or [])) & RUN_SPORTS:
            continue
        try:
            profile = course_profile(goal)
        except UnsupportedRace:
            continue
        past.append((when, profile))
    out = []
    for run in runs(activities):
        day, km, seconds = _day(run.get("date")), _km(run), _num(run.get("duration_s"))
        if not (day and km and seconds) or km < 3:
            continue
        match = next((p for d, p in past if d == day and abs(km - p["distance_km"]) <= p["distance_km"] * 0.1), None)
        if match or run.get("is_race") is True or run.get("race") is True:
            out.append({"date": day, "km": km, "time_s": seconds,
                        "name": (match or {}).get("name") or run.get("name") or "una carrera"})
    return sorted(out, key=lambda r: r["date"], reverse=True)


def _profile_pace(profile: dict[str, Any]) -> float | None:
    for key in ("running_threshold_pace", "threshold_pace", "vt2_pace"):
        pace = parse_pace(profile.get(key))
        if pace:
            return pace
    return None


def resolve_threshold(requested: float | None, profile: dict[str, Any] | None, device: dict[str, Any] | None,
                      proof: dict[str, Any] | None, today: date) -> dict[str, Any]:
    """Working threshold pace, its source, warnings and whether a calibration test is advisable (and why)."""
    profile = profile or {}
    if requested:
        return {"pace": requested, "source": "request", "warnings": [], "calibration": None}
    declared, source, declared_date = _profile_pace(profile), "profile", _day(profile.get("lab_test_date"))
    if declared is None and device:
        declared, source, declared_date = device["pace"], device["source"], _day(device.get("date"))
    if declared is None and proof is None:
        return {"pace": None, "source": None, "calibration": "missing",
                "warnings": ["No hay ritmo umbral en tu perfil ni en tus relojes: te propongo una prueba de "
                             "calibración para conocer tus zonas."]}
    rough = proof is not None and proof["source"] == "fastest_run"
    if declared is None:
        return {"pace": proof["pace"], "source": proof["source"], "calibration": "estimate" if rough else None,
                "warnings": [f"No hay ritmo umbral en tu perfil: uso {fmt_pace(proof['pace'])}/km porque "
                             f"{proof['detail']}." + (" Es una estimación: te propongo una prueba de calibración."
                                                      if rough else "")]}
    if rough:
        proof = None  # a training run never overrides a declared threshold
    label = "Tu perfil" if source == "profile" else "Garmin"
    stale = declared_date is not None and (today - declared_date).days > STALE_DAYS
    if proof is not None:
        if declared < proof["pace"] * (1 - GAP):
            return {"pace": proof["pace"], "source": proof["source"], "calibration": "discrepancy",
                    "warnings": [f"{label} dice {fmt_pace(declared)}/km y {proof['detail']} (umbral ≈ "
                                 f"{fmt_pace(proof['pace'])}/km). Uso {fmt_pace(proof['pace'])}/km para que las series "
                                 f"sean realizables. Si prefieres otro ritmo, indícalo en los ajustes del plan."]}
        if proof["pace"] < declared * (1 - GAP):
            return {"pace": proof["pace"], "source": proof["source"], "calibration": None,
                    "warnings": [f"Has mejorado: {proof['detail']} (umbral ≈ {fmt_pace(proof['pace'])}/km), más rápido "
                                 f"que los {fmt_pace(declared)}/km de {'tu perfil' if source == 'profile' else 'Garmin'}. Uso el "
                                 f"ritmo nuevo; actualiza el perfil."]}
    warnings = []
    if stale:
        warnings.append("Tu ritmo umbral es de hace más de 6 meses: te propongo una prueba de calibración.")
    return {"pace": declared, "source": source, "calibration": "stale" if stale else None, "warnings": warnings}


# ---------------------------------------------------------------- heart rate and mode

def hr_zones(profile: dict[str, Any] | None, device: dict[str, Any] | None = None) -> dict[str, Any] | None:
    zones = cycling.hr_zones(profile)
    if zones is None and device and device.get("hr"):
        lactate = device["hr"]
        zones = {"vt1": round(lactate * 0.88), "vt2": round(lactate), "source": "garmin_lactate"}
    return zones


def _hr_range(key: str, zones: dict[str, Any]) -> str:
    vt1, vt2 = zones["vt1"], zones["vt2"]
    middle = round((vt1 + vt2) / 2)
    return {
        "easy": f"por debajo de {vt1} lpm", "marathon": f"{vt1}–{middle} lpm",
        "half": f"{round(vt2 * 0.95)}–{round(vt2 * 0.98)} lpm", "threshold": f"{round(vt2 * 0.95)}–{vt2} lpm",
        "vo2": f"por encima de {vt2} lpm",
    }[key]


def choose_mode(requested: str | None, pace: float | None, zones: dict | None, trail: bool) -> str:
    if requested in MODES:
        if requested == "pace" and not pace:
            return "hr" if zones else "rpe"
        if requested == "hr" and not zones:
            return "pace" if pace else "rpe"
        return requested
    if trail and zones:
        return "hr"
    if pace:
        return "pace"
    return "hr" if zones else "rpe"


# ---------------------------------------------------------------- templates

@dataclass(frozen=True)
class Template:
    title: str
    description: str      # may contain {pace}
    zone: str             # key of ZONES or RACE_PACES
    intensity_factor: float
    minutes: int = 70
    in_long: bool = False  # the work is done inside the long run (no separate session)


T = Template
STRIDES = "Rodaje suave con 6 rectas de 20 s (rápido y relajado, recuperando andando o trotando)."
TEMPLATES: dict[str, dict[str, list[Template]]] = {
    "5k": {
        "base": [T("Fartlek suave", "8×1 min alegre con 2 min suaves.", "r10k", 0.78, 50)],
        "build": [T("VO2máx", "5×3 min a ritmo VO2máx, recuperando 2 min trotando.", "vo2", 0.86, 60),
                  T("Umbral", "3×8 min a umbral, recuperando 2 min.", "threshold", 0.84, 60)],
        "specific": [T("Específico 5K", "5×1000 m a ritmo 5K, recuperando 2 min.", "r5k", 0.86, 60),
                     T("Series cortas", "10×400 m algo más rápido que ritmo 5K, recuperando 200 m trotando.",
                       "vo2", 0.86, 60)],
        "taper": [T("Recordatorio 5K", "4×1000 m a ritmo 5K, recuperando 2 min.", "r5k", 0.8, 50)],
    },
    "10k": {
        "base": [T("Fartlek suave", "8×1 min alegre con 2 min suaves.", "r10k", 0.78, 50)],
        "build": [T("Umbral", "3×10 min a umbral, recuperando 2 min.", "threshold", 0.84, 65),
                  T("VO2máx", "5×1000 m a ritmo 5K, recuperando 2 min.", "r5k", 0.86, 60)],
        "specific": [T("Específico 10K", "4×2 km a ritmo 10K, recuperando 2 min.", "r10k", 0.86, 70),
                     T("Umbral largo", "2×15 min a umbral, recuperando 3 min.", "threshold", 0.84, 65)],
        "taper": [T("Recordatorio 10K", "3×2 km a ritmo 10K, recuperando 2 min.", "r10k", 0.8, 55)],
    },
    "half": {
        "base": [T("Tempo progresivo", "20 min de menos a más, terminando a umbral.", "threshold", 0.8, 55)],
        "build": [T("Umbral", "3×10 min a umbral, recuperando 2 min.", "threshold", 0.84, 65),
                  T("VO2máx", "5×1000 m a ritmo 5K, recuperando 2 min.", "r5k", 0.86, 60)],
        "specific": [T("Específico media", "3×4 km a ritmo de media, recuperando 3 min.", "rhalf", 0.85, 80),
                     T("Fondo con final a ritmo", "Los últimos 5 km del fondo a ritmo de media.", "rhalf", 0.78,
                       in_long=True)],
        "taper": [T("Recordatorio media", "2×3 km a ritmo de media, recuperando 3 min.", "rhalf", 0.8, 55)],
    },
    "marathon": {
        "base": [T("Tempo progresivo", "20 min de menos a más, terminando a umbral.", "threshold", 0.8, 55)],
        "build": [T("Umbral", "3×10 min a umbral, recuperando 2 min.", "threshold", 0.84, 65),
                  T("Fondo con ritmo maratón", "2×15 min a ritmo maratón dentro del fondo.", "rmarathon", 0.76,
                    in_long=True)],
        "specific": [T("Umbral largo", "2×15 min a umbral, recuperando 3 min.", "threshold", 0.84, 65),
                     T("Fondo con ritmo maratón", "{mp_block} a ritmo maratón dentro del fondo.", "rmarathon", 0.78,
                       in_long=True)],
        "taper": [T("Recordatorio maratón", "2×5 km a ritmo maratón, recuperando 3 min.", "rmarathon", 0.8, 60)],
    },
    "trail": {
        "base": [T("Cuestas cortas", "8×30 s cuesta arriba fuerte, bajando al trote.", "hills", 0.78, 50)],
        "build": [T("Cuestas largas", "6×3 min cuesta arriba, bajando al trote.", "hills", 0.85, 65),
                  T("Umbral en llano", "3×10 min a umbral por llano, recuperando 2 min.", "threshold", 0.84, 65)],
        "specific": [T("Subida a ritmo de carrera", "3×10 min en subida larga a ritmo de carrera, bajando suave.",
                       "threshold", 0.84, 70),
                     T("Fondo técnico", "Fondo con el desnivel de la prueba y bajadas técnicas a ritmo controlado.",
                       "easy", 0.72, in_long=True)],
        "taper": [T("Recordatorio en subida", "3×5 min en subida a ritmo de carrera, bajando suave.", "threshold",
                    0.8, 50)],
    },
}
LIMITED_SWAP = {"vo2", "r5k"}  # without enough history, VO2 work becomes threshold
WARM = " Calienta 15 min con 4 rectas y termina con 10 min suaves."
MP_BLOCKS = ("2×6 km", "2×8 km", "14–16 km seguidos")


# ---------------------------------------------------------------- context used by the planner

@dataclass
class RunningContext:
    mode: str
    threshold: float | None
    threshold_source: str | None
    zones: dict[str, Any] | None
    course: dict[str, Any] | None       # None when running is only the secondary sport of a bike plan
    race_s: float | None = None          # estimated race time (target or prediction)
    specific_pace: float | None = None   # race pace used in the specific sessions
    long_start_min: int = LONG_UNKNOWN_START
    long_ceiling_min: int = 90
    weekly_run_cap_min: float | None = None
    limited_history: bool = False
    returning: bool = False
    pain: bool = False
    calibration: dict[str, Any] | None = None
    max_run_days: int | None = None
    warnings: list[str] = field(default_factory=list)

    @property
    def category(self) -> str:
        return (self.course or {}).get("category", "10k")

    @property
    def trail(self) -> bool:
        return self.category == "trail"

    # ---- paces
    def zone_pace(self, zone: str) -> tuple[float, float] | None:
        if not self.threshold:
            return None
        if zone in RACE_PACES:
            pace = self.race_pace(zone)
            return (pace * 0.99, pace * 1.01)
        low, high = ZONES[zone][0], ZONES[zone][1]
        return (self.threshold / high, self.threshold / low)

    def race_pace(self, zone: str) -> float:
        km = RACE_PACES[zone][0]
        if self.course and self.specific_pace and abs(km - self.course["distance_km"]) <= km * 0.3 \
                and not self.trail:
            return self.specific_pace
        return predict_time(self.threshold, km) / km

    def target(self, zone: str, *, short: bool = False) -> str:
        if zone in RACE_PACES:
            _km, rpe, hr_key = RACE_PACES[zone]
        else:
            _l, _h, rpe, hr_key = ZONES[zone]
        if zone == "strides":
            return "Objetivo: rápido y relajado, sin llegar a esprintar."
        if self.mode == "pace" and self.threshold and zone != "hills":
            fast, slow = self.zone_pace(zone)
            return f"Ritmo objetivo: {fmt_pace(fast)}–{fmt_pace(slow)}/km ({rpe})."
        if self.mode in {"hr", "pace"} and self.zones:
            if short or zone == "hills":
                return f"Objetivo: {rpe} (en series cortas manda la sensación; pulso {_hr_range(hr_key, self.zones)})."
            return f"Pulso objetivo: {_hr_range(hr_key, self.zones)} ({rpe})."
        return f"Objetivo: {rpe}."

    def minutes_for_km(self, km: float) -> float:
        easy = self.zone_pace("easy")
        pace = (easy[0] + easy[1]) / 2 if easy else 360
        return km * pace / 60


def _rest_or_cross() -> str:
    return "Bici o elíptica en zona suave, a la misma duración, sin impacto."


def calibration_test(kind: str) -> tuple[str, str, int]:
    """Title, description and minutes of the calibration test."""
    if kind == "5k":
        return ("Prueba de calibración: 5 km",
                "Calienta 15 min con 4 rectas. Corre 5 km a tope y constantes, por llano (vale una carrera popular). "
                "Pulsa vuelta al empezar los 5 km. Con el resultado calculo tu ritmo umbral y tus zonas. "
                "Objetivo: el máximo que puedas sostener los 5 km, sin salir demasiado fuerte.", 50)
    if kind == "talk":
        return ("Prueba de calibración: 30 min de conversación",
                "30 min suaves por llano, a un ritmo que te permita hablar en frases completas, sin esfuerzo máximo. "
                "Sirve para conocer tu zona suave. Objetivo: RPE 2–3, conversación fluida.", 30)
    return ("Prueba de calibración: 30 min",
            "Calienta 15 min con 4 rectas. Pulsa vuelta y corre 30 min a tope y constantes, por llano. Con el ritmo y el "
            "pulso de los últimos 20 min calculo tu ritmo umbral y tus zonas. Objetivo: el máximo que puedas "
            "sostener 30 min, sin salir demasiado fuerte.", 55)


def choose_test(base: dict[str, Any], *, pain: bool, returning: bool, age: float | None,
                requested: str | None) -> str:
    if requested in {"30min", "5k", "talk"}:
        return requested
    if pain or returning or base["runs_6w"] < MIN_RUNS_6W or (age and age > 60 and not base["runs_90d"]):
        return "talk"
    return "30min"


def context(goal: dict[str, Any] | None, *, today: date, profile: dict[str, Any] | None,
            activities: list[dict[str, Any]] | None, physiology: dict[str, Any] | None = None,
            goals: list[dict[str, Any]] | None = None, requested_pace: float | None = None,
            requested_mode: str | None = None, weekly_hours: float | None = None,
            run_days: int | None = None, limits: dict[str, Any] | None = None, pain: bool = False,
            calibration: str | None = None, calibration_test_kind: str | None = None,
            weeks_to_race: int | None = None) -> RunningContext:
    """Everything the planner needs for running, from this athlete's own data.

    ``goal`` is the first running A goal, or None when running is the secondary sport of a bike plan.
    ``calibration`` is "first" (test before the plan) or "provisional" (plan now, test in the first quality).
    """
    profile = profile or {}
    limits = limits or {}
    course = course_profile(goal) if goal else None
    known = activities is not None
    base = baseline(activities, today)
    device = device_threshold(physiology)
    proof = evidence(activities, goals, physiology, today)
    info = resolve_threshold(requested_pace, profile, device, proof, today)
    zones = hr_zones(profile, device)
    trail = bool(course and course["category"] == "trail")
    mode = choose_mode(requested_mode, info["pace"], zones, trail)
    warnings = list((course or {}).get("warnings") or [])
    ctx = RunningContext(mode=mode, threshold=info["pace"], threshold_source=info["source"], zones=zones,
                         course=course, pain=pain)
    returning = known and base["runs_90d"] > 0 and (base["last_run"] is None or (today - base["last_run"]).days > 21)
    ctx.returning = returning
    if course:
        warnings.extend(info["warnings"])
    elif info["source"] not in {None, "profile", "request"}:
        warnings.extend(w for w in info["warnings"] if not w.startswith("No hay ritmo umbral en tu perfil ni"))

    # ---- calibration (spec 2 bis): asked by the athlete or advisable from the data
    reason = info["calibration"] if course else None
    if calibration in {"first", "provisional"} or reason:
        kind = choose_test(base, pain=pain, returning=returning, age=_num(profile.get("age")),
                           requested=calibration_test_kind)
        ctx.calibration = {"reason": reason or "requested", "test": kind,
                           "mode": calibration if calibration in {"first", "provisional"} else "provisional",
                           "suggested": calibration is None}

    # ---- race estimate and specific pace
    if course:
        km = course["effort_km"]
        predicted = predict_time(ctx.threshold, km) * (TRAIL_TERRAIN if trail else 1) if ctx.threshold else None
        ctx.race_s = course["target_s"] or predicted
        ctx.specific_pace = ctx.race_s / course["distance_km"] if ctx.race_s else None
        if course["target_s"] and predicted and not trail:
            goal_pace, pred_pace = course["target_s"] / km, predicted / km
            gap = (pred_pace - goal_pace) / pred_pace
            if gap > 0.10:
                ctx.specific_pace = pred_pace
                warnings.append(f"La meta pide {fmt_pace(goal_pace)}/km y tu predicción es {fmt_pace(pred_pace)}/km: "
                                f"las sesiones específicas van al ritmo de la predicción y la meta queda como reto.")
            elif gap > 0.05:
                warnings.append(f"Meta ambiciosa: pide {fmt_pace(goal_pace)}/km y tu predicción es "
                                f"{fmt_pace(pred_pace)}/km.")

    # ---- long run
    if course:
        cat = course["category"]
        if cat == "trail":
            ceiling = min((ctx.race_s or 4 * 3600) / 60 * 0.7, 210)
        else:
            ceiling = LONG_CEILING[cat]
            if cat == "marathon":
                ceiling = min(ceiling, ctx.minutes_for_km(32))
    else:
        ceiling = 75
    if limits.get("max_long_min"):
        ceiling = min(ceiling, float(limits["max_long_min"]))
    start = max(base["longest_min"] or 0, LONG_MIN_START) if known else LONG_UNKNOWN_START
    ctx.long_ceiling_min = round(ceiling)
    ctx.long_start_min = round(min(start, ceiling))
    ctx.max_run_days = limits.get("max_run_days")

    # ---- weekly running time: at most +10 % on the last 4 weeks
    if known and base["weekly_min_4w"]:
        ctx.weekly_run_cap_min = base["weekly_min_4w"] * (1 + WEEKLY_RUN_RAMP)
    if returning:
        ctx.weekly_run_cap_min = base["weekly_min_4w"] * 0.5 if base["weekly_min_4w"] else 90
        warnings.append("Llevas más de 3 semanas sin correr: empiezo con 2 semanas de base al 50 % del tiempo "
                        "de carrera anterior, sin series.")

    # ---- history and minimums (spec 9)
    if course and known and base["runs_6w"] < MIN_RUNS_6W and not returning:
        ctx.limited_history = True
        warnings.append(f"Solo {base['runs_6w']} carreras en 6 semanas: planifico base y construcción suave, sin "
                        f"VO2máx, hasta que tengas más historial.")
    if course:
        cat = course["category"]
        if weeks_to_race is not None and 3 <= weeks_to_race < MIN_WEEKS[cat]:
            warnings.append(f"Para {CATEGORY_LABELS[cat]} lo recomendable son {MIN_WEEKS[cat]} semanas y quedan "
                            f"{weeks_to_race}: recorto la construcción.")
        if cat == "marathon" and known and base["longest_8w_min"] < 75 and (weeks_to_race or 0) < 12:
            warnings.append("No hay ninguna carrera de 1 h 15 o más en 8 semanas y quedan menos de 12: te propongo "
                            "la meta «terminar».")
        days = min(run_days or 7, ctx.max_run_days or 7)
        if days < MIN_RUN_DAYS[cat]:
            warnings.append(f"Para {CATEGORY_LABELS[cat]} se recomiendan al menos {MIN_RUN_DAYS[cat]} días de "
                            f"carrera por semana y el plan tiene {days}.")
    if pain and not course:
        warnings.append("Indicas dolor: esta semana no hay carreras; la bici sigue igual si no te molesta. Si el dolor "
                        "sigue más de 3 días, ve al fisio.")
    elif pain:
        warnings.append("Indicas dolor: durante 7 días cambio las carreras por bici o elíptica suave, sin calidad. "
                        "Si el dolor sigue más de 3 días, ve al fisio. Al volver, la primera semana corre al 50 % y "
                        "sin series.")
    if course and mode == "rpe":
        warnings.append("Sin ritmo umbral ni umbrales de pulso: las sesiones van por sensaciones (RPE 1–10).")
    ctx.warnings = warnings
    return ctx


def template(ctx: RunningContext, phase: str, index: int) -> Template | None:
    rows = TEMPLATES[ctx.category].get(phase) or []
    if index >= len(rows):
        return None
    chosen = rows[index]
    if ctx.limited_history and chosen.zone in LIMITED_SWAP:
        return T("Umbral", "3×8 min a umbral, recuperando 2 min.", "threshold", 0.82, 60)
    return chosen


def session_load(minutes: float, intensity_factor: float) -> int:
    return round(minutes / 60 * intensity_factor * intensity_factor * 100)


def taper_weeks(ctx: RunningContext, horizon: int) -> int:
    return {"5k": 0, "10k": 0, "half": 1, "trail": 1}.get(ctx.category, 2 if horizon >= 12 else 1)


def taper_factor(ctx: RunningContext, weeks_out: int, horizon: int) -> float:
    if ctx.category == "marathon":
        if horizon >= 12:
            return 0.80 if weeks_out >= 2 else 0.65
        return 0.70
    return 0.75 if ctx.category == "half" else 0.70


def race_load(ctx: RunningContext) -> int | None:
    if not ctx.race_s:
        return None
    hours = ctx.race_s / 3600
    factor = {"5k": 1.05, "10k": 1.0, "half": 0.95, "marathon": 0.85, "trail": 0.8}[ctx.category]
    return round(hours * factor * factor * 100)


def mark_marathon_blocks(macro: list[dict[str, Any]]) -> None:
    """The 3 last specific weeks before a taper or race get growing marathon-pace blocks in the long run."""
    for index, row in enumerate(macro):
        if row["phase"] != "specific":
            continue
        ahead = 0
        for later in macro[index + 1:]:
            if later["phase"] == "specific":
                ahead += 1
            else:
                break
        if ahead < 3:
            row["mp_block"] = MP_BLOCKS[2 - ahead]


def summary(ctx: RunningContext) -> dict[str, Any]:
    zones = {}
    if ctx.threshold:
        for zone in ("easy", "threshold", "vo2"):
            fast, slow = ctx.zone_pace(zone)
            zones[zone] = f"{fmt_pace(fast)}–{fmt_pace(slow)}"
    return {
        "intensity_mode": ctx.mode,
        "threshold_pace": fmt_pace(ctx.threshold) if ctx.threshold else None,
        "threshold_source": ctx.threshold_source, "hr_zones": ctx.zones, "pace_zones": zones,
        "course": ({k: ctx.course[k] for k in ("category", "distance_km", "elevation_m", "effort_km")}
                   if ctx.course else None),
        "race_time": fmt_time(ctx.race_s) if ctx.race_s else None,
        "race_pace": fmt_pace(ctx.specific_pace) if ctx.specific_pace else None,
        "long_start_min": ctx.long_start_min, "long_ceiling_min": ctx.long_ceiling_min,
        "weekly_run_cap_min": round(ctx.weekly_run_cap_min) if ctx.weekly_run_cap_min else None,
        "calibration": ctx.calibration, "pain": ctx.pain,
    }


# ---------------------------------------------------------------- checks on a generated week

HARD = {"quality", "race", "ftp_test", "run_test"}


def _is_hard(session: dict[str, Any]) -> bool:
    if session["session_type"] in HARD:
        return session["session_type"] != "run_test" or "conversación" not in session["title"]
    return session["session_type"] == "long" and session["title"] not in {"Fondo largo", "Fondo suave"}


def validate(sessions: list[dict[str, Any]], ctx: RunningContext, *, a_goal_dates: list[date],
             run_days: int | None = None) -> list[str]:
    """Problems found in a generated week. Never changes or saves anything."""
    problems = []
    run = [s for s in sessions if s.get("sport") == "running" and s["session_type"] != "race"]
    total = sum(s["duration_min"] for s in run)
    if ctx.weekly_run_cap_min and total > ctx.weekly_run_cap_min + 5:
        problems.append(f"el tiempo de carrera ({total} min) sube más de un 10 % sobre tus últimas 4 semanas")
    share = LONG_SHARE.get(ctx.category, 0.3) if ctx.course else 1
    for s in run:
        if s["session_type"] == "long":
            if s["duration_min"] > ctx.long_ceiling_min:
                problems.append(f"el fondo del {s['date']} supera el techo de {ctx.long_ceiling_min} min")
            week_time = max(total, ctx.weekly_run_cap_min or 0)
            if ctx.course and week_time >= 150 and s["duration_min"] > week_time * share + 1:
                problems.append(f"el fondo del {s['date']} pasa del {share:.0%} del tiempo de carrera semanal")
        if "objetivo" not in s.get("description", "").lower():
            problems.append(f"la sesión del {s['date']} no tiene objetivo de intensidad")
    hard_days = sorted({date.fromisoformat(s["date"]) for s in sessions if _is_hard(s)})
    for first, second in zip(hard_days, hard_days[1:]):
        if (second - first).days == 1:
            problems.append(f"dos sesiones duras seguidas ({first.isoformat()} y {second.isoformat()})")
    if ctx.course:
        limit = NO_QUALITY_DAYS[ctx.category]
        for s in run:
            if s["session_type"] in {"quality", "run_test"}:
                day = date.fromisoformat(s["date"])
                if any(0 < (race - day).days <= limit for race in a_goal_dates):
                    problems.append(f"sesión de calidad el {s['date']}, a menos de {limit} días de un objetivo A")
        days = len({s["date"] for s in run})
        if days < MIN_RUN_DAYS[ctx.category] and not ctx.pain and run_days and run_days >= MIN_RUN_DAYS[ctx.category]:
            problems.append(f"solo {days} días de carrera, menos de los {MIN_RUN_DAYS[ctx.category]} recomendados")
    if ctx.threshold:
        fastest = ctx.threshold / 1.10
        for s in run:
            for minutes, seconds in re.findall(r"Ritmo objetivo: (\d+):(\d\d)", s.get("description", "")):
                if int(minutes) * 60 + int(seconds) < fastest - 2 and s["session_type"] != "race":
                    problems.append(f"la sesión del {s['date']} pide un ritmo más rápido que el 110 % del umbral")
    return problems


# ---------------------------------------------------------------- calibration result

def calibration_result(activity: dict[str, Any], test: str, *, previous_pace: float | None = None,
                       previous_hr: float | None = None) -> dict[str, Any]:
    """Threshold pace and heart rate from a calibration activity (spec 2 bis). Nothing is saved here.

    Uses the laps when the activity has them (``laps``: duration_s, km or distance_m, avg_hr,
    elevation_gain_m); otherwise the whole activity, only if it lasted no more than the test itself.
    """
    warnings: list[str] = []
    laps = [lap for lap in activity.get("laps") or [] if isinstance(lap, dict) and _num(lap.get("duration_s"))]

    def lap_km(lap: dict[str, Any]) -> float:
        return _num(lap.get("km")) or (_num(lap.get("distance_m")) or 0) / 1000

    duration = _num(activity.get("duration_s")) or 0
    km = _km(activity) or 0
    elevation = _num(activity.get("elevation_gain_m")) or 0
    result: dict[str, Any] = {"test": test, "valid": True, "warnings": warnings}
    if test == "talk":
        if not km or not duration:
            return {**result, "valid": False, "warnings": ["La actividad no tiene distancia o duración."]}
        result["easy_pace"] = fmt_pace(duration / km)
        if _num(activity.get("avg_hr")):
            result["easy_hr"] = round(_num(activity.get("avg_hr")))
        result["next"] = "Repite la prueba de 30 min tras 4 semanas de base para fijar tu umbral."
        return result
    segment: list[dict[str, Any]] = []
    if laps:
        if test == "30min":
            # The test lap is the one closest to 30 min; its last 20 min are the laps after the first 10.
            test_lap = min(laps, key=lambda lap: abs(_num(lap["duration_s"]) - 1800))
            segment = [test_lap] if abs(_num(test_lap["duration_s"]) - 1800) <= 300 else []
        else:
            test_lap = min(laps, key=lambda lap: abs(lap_km(lap) - 5))
            segment = [test_lap] if abs(lap_km(test_lap) - 5) <= 0.3 else []
        if not segment:
            # Laps of 1 km: take consecutive laps adding up to the test.
            total, chosen = 0.0, []
            for lap in reversed(laps):
                chosen.insert(0, lap)
                total += _num(lap["duration_s"]) if test == "30min" else lap_km(lap)
                if total >= (1800 if test == "30min" else 5) * 0.98:
                    break
            segment = chosen if total >= (1800 if test == "30min" else 5) * 0.98 else []
    elif (test == "30min" and 1700 <= duration <= 2100) or (test == "5k" and 4.8 <= km <= 5.3):
        segment = [{"duration_s": duration, "km": km, "avg_hr": activity.get("avg_hr"),
                    "elevation_gain_m": elevation}]
        warnings.append("Sin vueltas: uso el ritmo y el pulso medios de toda la actividad.")
    if not segment:
        return {**result, "valid": False,
                "warnings": ["No encuentro el tramo de la prueba: pulsa vuelta al empezar o graba la prueba como "
                             "una actividad aparte."]}
    seg_time = sum(_num(lap["duration_s"]) for lap in segment)
    seg_km = sum(lap_km(lap) for lap in segment)
    seg_elev = sum(_num(lap.get("elevation_gain_m")) or 0 for lap in segment)
    if not seg_km:
        return {**result, "valid": False, "warnings": ["El tramo de la prueba no tiene distancia."]}
    if seg_elev / seg_km > 10:
        return {**result, "valid": False,
                "warnings": [f"La prueba tiene {seg_elev / seg_km:.0f} m de desnivel por km: repítela por llano."]}
    if len(segment) >= 2:
        half = len(segment) // 2
        first, second = segment[:half], segment[half:]
        pace1 = sum(_num(l["duration_s"]) for l in first) / max(sum(lap_km(l) for l in first), 0.01)
        pace2 = sum(_num(l["duration_s"]) for l in second) / max(sum(lap_km(l) for l in second), 0.01)
        if abs(pace2 - pace1) / pace1 > 0.08:
            return {**result, "valid": False,
                    "warnings": ["El ritmo cambió más de un 8 % entre la primera y la segunda mitad (salida demasiado "
                                 "rápida o pausa): repite la prueba más constante."]}
    if test == "30min":
        # With several laps only the last 20 min count; with a single lap, the whole 30 min.
        while len(segment) > 1 and sum(_num(l["duration_s"]) for l in segment[1:]) >= 1200 * 0.98:
            segment = segment[1:]
        seg_time = sum(_num(lap["duration_s"]) for lap in segment)
        seg_km = sum(lap_km(lap) for lap in segment)
        threshold = seg_time / seg_km
        if len(segment) == 1:
            warnings.append("Con una sola vuelta uso los 30 min completos; con vueltas de 1 km usaría los últimos 20.")
        hr_values = [(_num(l.get("avg_hr")), _num(l["duration_s"])) for l in segment if _num(l.get("avg_hr"))]
        hr = sum(h * d for h, d in hr_values) / sum(d for _h, d in hr_values) if hr_values else None
    else:
        threshold = 1000 / ((seg_km * 1000 / seg_time) * THRESHOLD_FROM_5K_SPEED)
        hr = _num(segment[-1].get("avg_hr"))
    result.update({"threshold_pace": fmt_pace(threshold), "threshold_pace_s": round(threshold, 1)})
    if hr:
        result.update({"lactate_hr": round(hr), "vt1_hr": round(hr * 0.88)})
    if previous_pace:
        result["previous_threshold_pace"] = fmt_pace(previous_pace)
    if previous_hr:
        result["previous_lactate_hr"] = round(previous_hr)
    return result
