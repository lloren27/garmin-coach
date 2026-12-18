"""Cycling rules for the goal planner (Stage 6).

Implements docs/superpowers/specs/2026-12-18-cycling-training-rules.md: course profile (distance and
elevation), estimated race duration, working FTP, intensity targets by power, heart rate or feel, long
ride progression and the checks on a generated week. Deterministic: no language model decides numbers.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from datetime import date
from math import isfinite
import re
from typing import Any

BASE_SPEED_KMH = {"road": 30.0, "gravel": 24.0, "mtb": 18.0}
CLIMB_HOURS_PER_1000M = 0.3
RACE_IF = 0.75
MAX_RACE_HOURS = 9.0
LONG_MAX_MIN = 300
LONG_MIN_START = 120
LONG_UNKNOWN_START = 180
LONG_STEP_MIN = 15
LONG_SHARE = 0.45
FTP_HIGH_GAP = 0.08   # profile above evidence by more than this -> use evidence
FTP_LOW_GAP = 0.05    # evidence above profile by more than this -> use evidence
MIN_RIDES_6W = 4
MODES = ("power", "hr", "rpe")

# zone -> (% FTP low, % FTP high, RPE text)
ZONES = {
    "easy": (0.55, 0.75, "RPE 2–3, conversación fluida"),
    "endurance": (0.60, 0.75, "RPE 3, conversación fluida"),
    "tempo": (0.76, 0.87, "RPE 4–5, frases cortas"),
    "sweetspot": (0.88, 0.94, "RPE 6, pocas palabras"),
    "threshold": (0.90, 1.00, "RPE 7, solo palabras sueltas"),
    "vo2": (1.06, 1.18, "RPE 8–9"),
    "surge": (1.15, 1.25, "RPE 9"),
}


class UnsupportedRace(ValueError):
    pass


def _num(value: Any) -> float | None:
    if isinstance(value, dict):
        value = value.get("value", value.get("ftp", value.get("watts")))
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    value = float(value)
    return value if isfinite(value) else None


def _hm(minutes: float) -> str:
    minutes = int(round(minutes))
    return f"{minutes // 60} h {minutes % 60:02d}" if minutes % 60 else f"{minutes // 60} h"


# ---------------------------------------------------------------- course profile

def _kind(sports: list[str]) -> str:
    if "gravel" in sports:
        return "gravel"
    if "mtb" in sports:
        return "mtb"
    return "road"


def _target_minutes(target: Any) -> float | None:
    if not isinstance(target, dict) or target.get("kind") != "time":
        return None
    parts = str(target.get("value") or "").split(":")
    try:
        numbers = [int(p) for p in parts]
    except ValueError:
        return None
    if len(numbers) == 2:
        return numbers[0] * 60 + numbers[1]
    if len(numbers) == 3:
        return numbers[0] * 60 + numbers[1] + numbers[2] / 60
    return None


def course_profile(goal: dict[str, Any]) -> dict[str, Any]:
    """Distance, elevation, climbing density, terrain and estimated race duration of a goal.

    ``goal`` is a goal as listed by events_catalog (``course_name``, ``target``, ``event.courses``).
    """
    event = goal.get("event") or {}
    sports = list(event.get("sports") or [])
    kind = _kind(sports)
    courses = [c for c in event.get("courses") or [] if isinstance(c, dict)]
    warnings: list[str] = []
    name = event.get("name") or "Objetivo"
    course = None
    if goal.get("course_name"):
        course = next((c for c in courses if c.get("name") == goal["course_name"]), None)
    if course is None and courses:
        with_distance = [c for c in courses if _num(c.get("distance_km"))]
        course = max(with_distance, key=lambda c: _num(c["distance_km"])) if with_distance else courses[0]
        if len(courses) > 1:
            warnings.append(f"{name}: no has elegido recorrido; uso el más largo ({course.get('name')}).")
    distance = _num((course or {}).get("distance_km"))
    elevation = _num((course or {}).get("elevation_m"))
    if distance and elevation is None:
        warnings.append(f"{name}: añade el desnivel del recorrido para ajustar el plan; lo trato como llano.")
    density = round(elevation / distance, 1) if distance and elevation is not None else None
    terrain = "flat" if density is None or density < 8 else "rolling" if density <= 18 else "mountain"
    target = _target_minutes(goal.get("target"))
    if target:
        minutes = target
    elif distance:
        minutes = (distance / BASE_SPEED_KMH[kind] + (elevation or 0) / 1000 * CLIMB_HOURS_PER_1000M) * 60
    else:
        minutes = None
    if minutes and minutes > MAX_RACE_HOURS * 60:
        raise UnsupportedRace(f"{name}: una prueba de unas {_hm(minutes)} es una ultra; este planificador "
                              f"llega hasta {MAX_RACE_HOURS:g} h.")
    start, end = str(event.get("start_date") or "")[:10], str(event.get("end_date") or "")[:10]
    if end and start and end > start:
        raise UnsupportedRace(f"{name}: las pruebas por etapas no están admitidas todavía.")
    return {
        "kind": kind, "course": (course or {}).get("name"), "distance_km": distance, "elevation_m": elevation,
        "density": density, "terrain": terrain,
        "race_minutes": round(minutes) if minutes else None,
        "race_load": round(minutes / 60 * RACE_IF * RACE_IF * 100) if minutes else None,
        "warnings": warnings,
    }


# ---------------------------------------------------------------- history and FTP

def _day(value: Any) -> date | None:
    try:
        return date.fromisoformat(str(value)[:10])
    except ValueError:
        return None


def rides(activities: list[dict[str, Any]] | None) -> list[dict[str, Any]]:
    return [a for a in activities or [] if isinstance(a, dict)
            and str(a.get("sport") or "").lower() in {"cycling", "gravel", "mtb", "virtual_ride", "indoor_cycling"}]


def baseline(activities: list[dict[str, Any]] | None, today: date) -> dict[str, Any]:
    """Rides in the last 6 weeks, longest ride of the last 8 and whether recent rides have power."""
    out = {"rides_6w": 0, "longest_min": None, "power_rides_60d": 0}
    for ride in rides(activities):
        day = _day(ride.get("date"))
        if day is None or day > today:
            continue
        age = (today - day).days
        minutes = (_num(ride.get("duration_s")) or 0) / 60
        if age <= 42:
            out["rides_6w"] += 1
        if age <= 56 and minutes:
            out["longest_min"] = max(out["longest_min"] or 0, round(minutes))
        if age <= 60 and (_num(ride.get("avg_power")) or _num(ride.get("normalized_power"))):
            out["power_rides_60d"] += 1
    return out


def ftp_evidence(activities: list[dict[str, Any]] | None, today: date) -> dict[str, Any] | None:
    """Recent evidence of FTP (90 days): intervals.icu eFTP of the latest ride, else best 20 min × 0.95."""
    recent = [r for r in rides(activities) if (d := _day(r.get("date"))) and 0 <= (today - d).days <= 90]
    recent.sort(key=lambda r: str(r.get("date")), reverse=True)
    best20 = max((v for r in recent if (v := _num(r.get("best_20min_power"))) and 80 <= v <= 700),
                 default=None)
    for ride in recent:
        eftp = _num(ride.get("rolling_ftp"))
        if eftp and 50 <= eftp <= 600:
            return {"ftp": round(eftp), "source": "intervals_eftp", "best_20min": best20,
                    "date": str(ride.get("date"))[:10]}
    if best20:
        return {"ftp": round(best20 * 0.95), "source": "best_20min", "best_20min": best20}
    return None


def resolve_ftp(requested: float | None, profile: dict[str, Any] | None,
                evidence: dict[str, Any] | None) -> dict[str, Any]:
    """Working FTP for the plan, its source, a warning when sources disagree and whether to test."""
    profile = profile or {}
    if requested:
        return {"ftp": round(requested), "source": "request", "warnings": [], "test": False,
                "best_20min": (evidence or {}).get("best_20min")}
    profile_ftp = _num(profile.get("ftp")) or _num(profile.get("vt2_power"))
    best20 = (evidence or {}).get("best_20min")
    if not evidence:
        return {"ftp": round(profile_ftp) if profile_ftp else None, "source": "profile" if profile_ftp else None,
                "warnings": [], "test": False, "best_20min": None}
    evidence_ftp = evidence["ftp"]
    proof = (f"tu mejor 20 min de los últimos 90 días es {best20:.0f} W" if evidence["source"] == "best_20min"
             else f"tu eFTP de intervals.icu es {evidence_ftp} W")
    if not profile_ftp:
        return {"ftp": evidence_ftp, "source": evidence["source"], "test": False, "best_20min": best20,
                "warnings": [f"No hay FTP en tu perfil: uso {evidence_ftp} W porque {proof}."]}
    if profile_ftp > evidence_ftp * (1 + FTP_HIGH_GAP):
        return {"ftp": evidence_ftp, "source": evidence["source"], "test": True, "best_20min": best20,
                "warnings": [f"Tu perfil dice {profile_ftp:.0f} W y {proof}. Uso {evidence_ftp} W para que las "
                             f"series sean realizables y te propongo un test de 20 min. Si prefieres otro valor, "
                             f"indícalo en los ajustes del plan."]}
    if evidence_ftp > profile_ftp * (1 + FTP_LOW_GAP):
        return {"ftp": evidence_ftp, "source": evidence["source"], "test": False, "best_20min": best20,
                "warnings": [f"Has mejorado: {proof}, por encima de los {profile_ftp:.0f} W de tu perfil. Uso "
                             f"{evidence_ftp} W; actualiza el FTP del perfil."]}
    return {"ftp": round(profile_ftp), "source": "profile", "warnings": [], "test": False, "best_20min": best20}


# ---------------------------------------------------------------- heart rate zones and mode

def hr_zones(profile: dict[str, Any] | None) -> dict[str, Any] | None:
    """VT1/VT2 heart rate: from the lab test, the lactate threshold or Karvonen (max and resting HR)."""
    profile = profile or {}
    vt1, vt2 = _num(profile.get("vt1_hr")), _num(profile.get("vt2_hr"))
    if vt1 and vt2 and vt1 < vt2:
        return {"vt1": round(vt1), "vt2": round(vt2), "source": "lab"}
    lactate = _num(profile.get("lactate_hr")) or vt2
    if lactate:
        return {"vt1": round(lactate * 0.88), "vt2": round(lactate), "source": "lactate"}
    max_hr, rest = _num(profile.get("max_hr")), _num(profile.get("resting_hr"))
    if max_hr and rest and max_hr > rest:
        reserve = max_hr - rest
        return {"vt1": round(rest + reserve * 0.70), "vt2": round(rest + reserve * 0.88), "source": "karvonen"}
    return None


def choose_mode(requested: str | None, ftp: float | None, power_rides: int, zones: dict | None) -> str:
    if requested in MODES:
        if requested == "power" and not ftp:
            return "hr" if zones else "rpe"
        if requested == "hr" and not zones:
            return "rpe"
        return requested
    if ftp and power_rides:
        return "power"
    return "hr" if zones else "rpe"


def _hr_range(zone: str, zones: dict[str, Any]) -> str:
    vt1, vt2 = zones["vt1"], zones["vt2"]
    middle = round((vt1 + vt2) / 2)
    ranges = {
        "easy": f"por debajo de {vt1} lpm", "endurance": f"por debajo de {vt1} lpm",
        "tempo": f"{vt1}–{middle} lpm", "sweetspot": f"{round(vt2 * 0.92)}–{round(vt2 * 0.97)} lpm",
        "threshold": f"{round(vt2 * 0.95)}–{vt2} lpm", "vo2": f"por encima de {vt2} lpm",
        "surge": f"por encima de {vt2} lpm",
    }
    return ranges[zone]


# ---------------------------------------------------------------- context used by the planner

@dataclass
class CyclingContext:
    mode: str
    ftp: float | None
    zones: dict[str, Any] | None
    course: dict[str, Any]
    long_start_min: int
    long_ceiling_min: int
    limited_history: bool
    test_due: bool
    best_20min: float | None = None
    ftp_source: str | None = None
    warnings: list[str] = field(default_factory=list)

    def target(self, zone: str, low: float | None = None, high: float | None = None, *, short: bool = False) -> str:
        """Objective sentence for a session, in the chosen mode."""
        z_low, z_high, rpe = ZONES[zone]
        low, high = low or z_low, high or z_high
        if self.mode == "power" and self.ftp:
            return f"Potencia objetivo: {round(self.ftp * low)}–{round(self.ftp * high)} W."
        if self.mode == "hr" and self.zones:
            if short:
                return f"Objetivo: {rpe} (en series cortas manda la sensación; pulso {_hr_range(zone, self.zones)})."
            return f"Pulso objetivo: {_hr_range(zone, self.zones)} ({rpe})."
        return f"Objetivo: {rpe}."

    def without_power(self, description: str) -> str:
        """Drop the % FTP references from a session text when the plan is by heart rate or feel."""
        if self.mode == "power":
            return description
        text = re.sub(r"\s*\(\d+–\d+ % FTP\)", "", description)
        text = re.sub(r", \d+–\d+ % FTP\)", ")", text)
        text = re.sub(r" a \d+–\d+ % del FTP", "", text)
        return text.replace(" al 120 %", " muy fuertes")

    @property
    def terrain(self) -> str:
        return self.course["terrain"]

    @property
    def kind(self) -> str:
        return self.course["kind"]

    def long_elevation(self, minutes: float, rehearsal: bool) -> int | None:
        density, race_elevation = self.course.get("density"), self.course.get("elevation_m")
        if not density or density < 8 or not race_elevation:
            return None
        distance = minutes / 60 * BASE_SPEED_KMH[self.kind] * 0.85
        cap = race_elevation * (1.0 if rehearsal else 0.8)
        return int(round(min(density * distance, cap), -2))


def context(goal: dict[str, Any], *, today: date, profile: dict[str, Any] | None,
            activities: list[dict[str, Any]] | None, requested_ftp: float | None,
            requested_mode: str | None, weekly_hours: float | None) -> CyclingContext:
    course = course_profile(goal)
    known = activities is not None  # without history nothing is assumed missing
    base = baseline(activities, today)
    ftp_info = resolve_ftp(requested_ftp, profile, ftp_evidence(activities, today))
    zones = hr_zones(profile)
    power_rides = base["power_rides_60d"] if known else 1
    mode = choose_mode(requested_mode, ftp_info["ftp"], power_rides or (1 if requested_ftp else 0), zones)
    warnings = list(course["warnings"]) + list(ftp_info["warnings"])
    race_minutes = course["race_minutes"] or 240
    ceiling = round(min(race_minutes * 0.85, LONG_MAX_MIN))
    # Without history, the previous fixed start (3 h); with history, the longest recent ride (at least 2 h).
    start = max(base["longest_min"] or 0, LONG_MIN_START) if known else LONG_UNKNOWN_START
    start = min(start, ceiling)
    limited = known and base["rides_6w"] < MIN_RIDES_6W
    if limited:
        warnings.append(f"Solo {base['rides_6w']} salidas en bici en 6 semanas: planifico base, sin VO2máx, "
                        f"hasta que tengas más historial.")
    if mode == "rpe":
        warnings.append("Sin potencia ni umbrales de pulso: las sesiones van por sensaciones (RPE 1–10).")
    elif mode == "hr":
        warnings.append("El pulso sube con el calor, la deshidratación y las horas: en el fondo, si a igual "
                        "sensación el pulso sube más de 10 lpm, baja el ritmo en lugar de perseguir la zona.")
    minimum = max(6.0, race_minutes / 60 * 1.5)
    if weekly_hours and weekly_hours < minimum:
        warnings.append(f"Con {weekly_hours:g} h por semana llegarás justo a una prueba de {_hm(race_minutes)}: "
                        f"lo recomendable son unas {minimum:.0f} h y el fondo no podrá pasar de "
                        f"{_hm(min(ceiling, weekly_hours * 60 * LONG_SHARE))}.")
    return CyclingContext(mode=mode, ftp=ftp_info["ftp"], zones=zones, course=course, long_start_min=round(start),
                          long_ceiling_min=ceiling, limited_history=limited, test_due=ftp_info["test"],
                          best_20min=ftp_info["best_20min"], ftp_source=ftp_info["source"], warnings=warnings)


def summary(ctx: CyclingContext) -> dict[str, Any]:
    course = ctx.course
    return {
        "intensity_mode": ctx.mode, "ftp": ctx.ftp, "ftp_source": ctx.ftp_source, "hr_zones": ctx.zones,
        "course": {k: course[k] for k in ("kind", "course", "distance_km", "elevation_m", "density", "terrain",
                                          "race_minutes")},
        "long_start_min": ctx.long_start_min, "long_ceiling_min": ctx.long_ceiling_min,
        "ftp_test": ctx.test_due,
    }


# ---------------------------------------------------------------- checks on a generated week

HARD = {"quality", "race", "ftp_test"}


def validate(sessions: list[dict[str, Any]], ctx: CyclingContext, *, weekly_hours: float | None,
             a_goal_dates: list[date]) -> list[str]:
    """Problems found in a generated week. Never changes or saves anything."""
    problems = []
    bike = [s for s in sessions if s.get("sport") == "cycling"]
    for s in bike:
        if s["session_type"] == "long":
            if s["duration_min"] > ctx.long_ceiling_min:
                problems.append(f"el fondo del {s['date']} supera el techo de {_hm(ctx.long_ceiling_min)}")
            if weekly_hours and s["duration_min"] > weekly_hours * 60 * LONG_SHARE + 1:
                problems.append(f"el fondo del {s['date']} pasa del 45 % de tus horas")
        if s["session_type"] != "race" and "objetivo" not in s.get("description", "").lower():
            problems.append(f"la sesión del {s['date']} no tiene objetivo de intensidad")
    hard_days = sorted({date.fromisoformat(s["date"]) for s in sessions
                        if s["session_type"] in HARD or (s["session_type"] == "long" and s["title"] != "Fondo largo")})
    for first, second in zip(hard_days, hard_days[1:]):
        if (second - first).days == 1:
            problems.append(f"dos sesiones duras seguidas ({first.isoformat()} y {second.isoformat()})")
    for s in sessions:
        if s["session_type"] in {"quality", "ftp_test"}:
            day = date.fromisoformat(s["date"])
            if any(0 < (race - day).days <= 4 for race in a_goal_dates):
                problems.append(f"sesión de calidad el {s['date']}, a menos de 4 días de un objetivo A")
    if ctx.mode == "power" and ctx.ftp and ctx.best_20min and ctx.ftp * 0.9 > ctx.best_20min:
        problems.append("el umbral planificado supera tu mejor potencia de 20 min")
    return problems


def ftp_test_session() -> tuple[str, str]:
    return ("Test de FTP (20 min)",
            "Calienta 20 min con 3 aceleraciones de 1 min, 5 min fuertes y 10 min suaves. Luego 20 min a tope y "
            "constantes, en llano o subida tendida. FTP = media de los 20 min × 0,95: actualiza el perfil después. "
            "Objetivo: el máximo que puedas sostener los 20 min, sin salir demasiado fuerte.")


def week_has_rehearsal(macro: list[dict[str, Any]], index: int) -> bool:
    """The long ride of the 2 specific weeks right before a taper or race week is a race rehearsal."""
    if macro[index]["phase"] != "specific":
        return False
    for ahead in macro[index + 1:index + 3]:
        if ahead["phase"] in {"taper", "race"}:
            return True
        if ahead["phase"] != "specific":
            return False
    return False


