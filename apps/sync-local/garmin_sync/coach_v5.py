"""Coach V5: deterministic analysis packet + local model that writes the assessment.

Flow (one model call, plus at most one corrective retry):

1. Python resolves the dates and sport of the question and builds an *analysis
   packet*: the activities involved, comparisons with similar earlier sessions,
   wellness against the athlete's own 28-day baseline, acute/chronic load, FTP
   intensity, best power windows (optional Garmin detail fetch) and plan sessions.
2. The local Ollama model receives the question and the packet and writes a
   conclusion with a recommendation, in Spanish, as structured JSON.
3. Every number in the answer is checked against the packet. Ungrounded numbers
   trigger one retry with feedback; a second failure raises `V5Failure` so the
   worker falls back to the existing engines.

V5 never modifies the training plan. Plan-change requests stay on their
explicit proposal/approval flow and are skipped here.
"""
from __future__ import annotations

import json
import os
import re
import time
import unicodedata
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta
from pathlib import Path
from typing import Any, Callable, Protocol
from zoneinfo import ZoneInfo

from pydantic import BaseModel, Field, ValidationError

from .coach_analytics import (
    activity_day,
    activity_facts,
    best_power_windows,
    compare_with_similar,
    history_summary,
    load_summary,
    recovery_status,
    wellness_series,
    wellness_trend,
)
from .coach_intent import DateResolutionScope, InvalidDateError, resolve_dates

MADRID = ZoneInfo("Europe/Madrid")
MAX_TARGET_ACTIVITIES = 3
MAX_WEEK_DAYS = 14
ANSWER_MAX_CHARS = 3000


def v5_enabled() -> bool:
    return os.getenv("COACH_V5_ENABLED", "").strip().lower() in {"1", "true", "on"}


class V5Failure(RuntimeError):
    def __init__(self, code: str, event: dict[str, Any] | None = None):
        super().__init__(code)
        self.code = code
        self.event = event or {}


class V5Answer(BaseModel):
    direct_answer: str = Field(min_length=10, max_length=500)
    interpretation: str = Field(min_length=20, max_length=1200)
    conclusion: str = Field(min_length=10, max_length=500)
    recommendation: str = Field(min_length=10, max_length=1400)
    score: str = Field(default="", max_length=300)
    confidence: str = Field(pattern="^(alta|media|baja)$")
    missing_data: list[str] = Field(default_factory=list, max_length=6)

    def text(self) -> str:
        parts = [self.direct_answer.strip(), self.interpretation.strip()]
        if self.score.strip():
            parts.append(self.score.strip())
        parts.append("Conclusión: " + _strip_label(self.conclusion, "conclusion"))
        parts.append("Recomendación: " + _strip_label(self.recommendation, "recomendacion"))
        if self.missing_data:
            parts.append("Faltan datos: " + "; ".join(_FIELD_NAMES_ES.get(item.strip(), item.strip())
                                                      for item in self.missing_data if item.strip()) + ".")
        return "\n\n".join(part for part in parts if part)[:ANSWER_MAX_CHARS]


_FIELD_NAMES_ES = {"sleep_minutes": "horas de sueño", "sleep_score": "puntuación de sueño", "hrv_ms": "VFC",
                   "resting_hr": "pulso en reposo", "stress_avg": "estrés medio", "training_load": "carga de entrenamiento", "tss": "TSS", "variability_index": "índice de variabilidad",
                   "normalized_power_w": "potencia normalizada", "max_power_w": "potencia máxima", "laps": "vueltas"}


def _strip_label(value: str, label: str) -> str:
    text = value.strip()
    if _normalize(text).startswith(label):
        text = text[len(label):].lstrip(" :.-")
    return text[:1].upper() + text[1:] if text else text


@dataclass
class V5Result:
    answer: str
    structured_output: dict[str, Any]
    event: dict[str, Any] = field(default_factory=dict)


class PowerSamplesProvider(Protocol):
    def get_power_samples(self, activity_id: str, *, timeout_seconds: float) -> list[tuple[float, float]]:
        ...


ModelCall = Callable[[list[dict[str, str]], float, dict[str, Any]], dict[str, Any]]


# --------------------------------------------------------------------------- question parsing

def _normalize(text: str) -> str:
    return "".join(ch for ch in unicodedata.normalize("NFKD", text.lower()) if not unicodedata.combining(ch))


_SPORT_PATTERNS = (
    ("cycling", r"\b(?:bici\w*|ciclis\w*|gravel|mtb|rodillo|zwift|ciclismo|pedal\w*)\b"),
    ("swimming", r"\b(?:nad\w+|natacion|piscina)\b"),
    ("strength", r"\b(?:fuerza|gimnasio|gym|pesas)\b"),
    ("running", r"\b(?:corr\w+|running|rodaje|trote|series|carrera a pie|tirada)\b"),
)


def detect_sport(question: str) -> str | None:
    normalized = _normalize(question)
    for sport, pattern in _SPORT_PATTERNS:
        if re.search(pattern, normalized):
            return sport
    # "carrera" alone is ambiguous (a race or a run). Treat it as running only
    # when no other sport was named.
    if re.search(r"\bcarrera\b", normalized):
        return "running"
    return None


_CHANGE_REQUEST = re.compile(
    r"\b(?:cambia|cambiame|modifica|mueve|sustituye|reemplaza|quita|anade|crea)\b.*\b(?:plan|sesion|entreno)\b")
_POWER_CURVE = re.compile(r"\b(?:sostenid\w*|mejor(?:es)? (?:esfuerzo|potencia)|curva de potencia|"
                          r"\d+\s*(?:min|minutos)\b.*potencia|potencia.*\d+\s*(?:min|minutos)\b|ftp)")


_LAP_QUESTION = re.compile(r"\b(?:parcial\w*|vueltas?|laps?|splits?|kilometro mas rapido|km mas rapido|mitad(?:es)?|"
                           r"perdiendo rendimiento|conforme pasaban|hasta el final)\b")


def is_lap_question(question: str) -> bool:
    """Lap/split questions are answered by V4.1, which reads Garmin laps."""
    return bool(_LAP_QUESTION.search(_normalize(question)))


def is_change_request(question: str) -> bool:
    return bool(_CHANGE_REQUEST.search(_normalize(question)))


def wants_power_curve(question: str) -> bool:
    return bool(_POWER_CURVE.search(_normalize(question)))


# --------------------------------------------------------------------------- packet

def _payload(context: dict[str, Any]) -> dict[str, Any]:
    return ((context.get("sync") or {}).get("payload") or {})


def _activities(context: dict[str, Any]) -> list[dict[str, Any]]:
    summary = _payload(context).get("summary") or {}
    return [item for item in summary.get("activities") or [] if isinstance(item, dict)]


def _registered_ftp(context: dict[str, Any]) -> float | None:
    ftp = ((_payload(context).get("physiology") or {}).get("cycling_ftp") or {})
    for key in ("ftp", "watts"):
        value = ftp.get(key)
        if isinstance(value, (int, float)) and not isinstance(value, bool) and value > 0:
            return float(value)
    return None


def _rolling_ftp(context: dict[str, Any]) -> float | None:
    """The newest FTP estimated from the rides themselves (intervals.icu), if any."""
    rides = [a for a in _activities(context) if a.get("sport") == "cycling"
             and isinstance(a.get("rolling_ftp"), (int, float)) and a["rolling_ftp"] > 0]
    if not rides:
        return None
    newest = max(rides, key=lambda a: (activity_day(a) or date.min, str(a.get("started_at") or "")))
    return float(newest["rolling_ftp"])


def _ftp(context: dict[str, Any]) -> float | None:
    return _rolling_ftp(context) or _registered_ftp(context)


def _plan_sessions(context: dict[str, Any], days: set[date]) -> list[dict[str, Any]]:
    plan = context.get("training_plan")
    if not isinstance(plan, dict):
        return []
    sessions = []
    for session in plan.get("sessions") or []:
        if not isinstance(session, dict):
            continue
        when = activity_day(session)
        if when in days:
            sessions.append({key: session[key] for key in (
                "date", "sport", "title", "type", "description", "duration_min", "distance_km",
                "intensity", "status") if session.get(key) not in (None, "")})
    return sessions


_DONE_STATUSES = {"completed_as_planned", "partially_completed", "manually_completed", "completed"}


def _sport_family(value: Any) -> str:
    text = str(value or "").lower()
    if "strength" in text or "fuerza" in text:
        return "strength"
    if "run" in text or "trail" in text:
        return "running"
    if any(word in text for word in ("cycl", "bike", "ride", "gravel", "mtb")):
        return "cycling"
    return text or "other"


def _load(value: Any) -> float | None:
    if isinstance(value, dict):
        value = value.get("value")
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    return float(value)


def goal_plan_status(context: dict[str, Any], activities: list[dict[str, Any]], today: date) -> dict[str, Any] | None:
    """Where the athlete is in the goal plan and how well this week follows it. Deterministic; None without a goal plan."""
    plan = context.get("training_plan")
    goal_plan = plan.get("goal_plan") if isinstance(plan, dict) else None
    if not isinstance(goal_plan, dict) or not goal_plan.get("macro"):
        return None
    macro = [w for w in goal_plan["macro"] if isinstance(w, dict) and w.get("week_start")]
    monday = today - timedelta(days=today.weekday())
    current = next((w for w in macro if w["week_start"] == monday.isoformat()), None)
    following = next((w for w in macro if w["week_start"] == (monday + timedelta(days=7)).isoformat()), None)
    by_day: dict[date, set[str]] = {}
    load_done = 0.0
    for item in activities:
        when = activity_day(item)
        if when is None:
            continue
        by_day.setdefault(when, set()).add(_sport_family(item.get("sport")))
        if monday <= when <= today:
            load_done += _load(item.get("training_load")) or 0.0
    done, missed, upcoming = [], [], []
    sessions = sorted((x for x in plan.get("sessions") or [] if isinstance(x, dict) and activity_day(x)),
                      key=lambda x: activity_day(x))
    for session in sessions:
        when = activity_day(session)
        label = {"date": when.isoformat(), "title": session.get("title"), "sport": session.get("sport"),
                 "duration_min": session.get("duration_min")}
        status = str(session.get("status") or "planned")
        family = _sport_family(session.get("sport"))
        matched = status in _DONE_STATUSES or bool(session.get("activity_ids") or session.get("completed_activity_id")) \
            or (family in by_day.get(when, set()) and family != "strength")
        if when > today or (when == today and not matched):
            upcoming.append(label)
        elif matched:
            done.append(label)
        elif not session.get("optional") and status != "skipped":
            missed.append(label)
        elif status == "skipped":
            missed.append({**label, "skipped_by_athlete": True})
    status: dict[str, Any] = {
        "objective": plan.get("objective"),
        "plan_dates": {"start": plan.get("start_date"), "end": plan.get("end_date")},
        "plan_outdated": bool(plan.get("end_date") and str(plan["end_date"]) < today.isoformat()),
        "sessions_done": done,
        "sessions_missed": missed,
        "next_sessions": upcoming[:4],
        "readiness_when_planned": goal_plan.get("readiness"),
    }
    if current:
        target = current.get("target_load") or 0
        status["this_week"] = {
            "phase": current.get("label"), "goal": current.get("goal"), "weeks_to_goal": current.get("weeks_to_goal"),
            "target_load": target, "load_done_so_far": round(load_done),
            "load_done_pct": round(load_done / target * 100) if target else None,
            "days_left_in_week": 6 - today.weekday(),
        }
    if following:
        status["next_week"] = {"phase": following.get("label"), "target_load": following.get("target_load")}
    races = [e for w in macro for e in (w.get("events") or []) if str(e.get("date") or "") >= today.isoformat()]
    if races:
        status["next_goal_race"] = races[0]
    planned_past = len(done) + len(missed)
    status["adherence"] = (None if not planned_past else
                           "on_track" if not missed else
                           "behind" if len(missed) >= max(2, planned_past / 2) else "slightly_behind")
    return status


_DAY_MONTH = re.compile(r"\b\d{1,2} de (?:enero|febrero|marzo|abril|mayo|junio|julio|agosto|septiembre|setiembre|"
                        r"octubre|noviembre|diciembre)\b|\b\d{4}-\d{2}-\d{2}\b")
_ONE_ACTIVITY = re.compile(r"\b(?:actividad|entreno|entrenamiento|carrera|salida|sesion|rodaje|ruta)\w*"
                           r"(?: \w+){0,4} (?:de |del )?(?:hoy|ayer|anteayer)\b|\b(?:hoy|ayer)\b.{0,30}\b(?:actividad|entreno|salida)")
_PLANNING = re.compile(r"\b(?:previst\w*|planific\w*|prepar\w*|prioriz\w*|distribui\w*|reorganiz\w*|traslad\w*|"
                       r"plantearias|deberia (?:realizar|hacer|entrenar)|si (?:esta semana )?solo pudiera|"
                       r"proxim\w* (?:carreras?|competicion\w*|semanas?)|"
                       r"(?:voy|vamos|llevo|cumpl\w*|sigo|siguiendo)(?: \w+){0,3} (?:el |mi )?plan|"
                       r"(?:que|cual) (?:\w+ )?(?:toca|hago|entreno)(?: \w+){0,2} (?:hoy|manana|esta semana))\b")
_WELLNESS = re.compile(r"\b(?:dormido|duermo|sueno|recuperacion|estres|pulso en reposo|frecuencia cardiaca en reposo|"
                       r"bienestar|vfc|hrv)\b")
_HISTORY = re.compile(r"\b(?:ultim[oa]s? (?:\d+|dos|tres|cuatro|seis|siete|doce) (?:dias|semanas|meses|entrenamientos|"
                      r"sesiones|carreras|salidas|actividades)|evolucion\w*|tendencia\w*|mejorad\w*|estancad\w*|"
                      r"mayor carga|mejor actividad|cuantas horas|puntos fuertes|debilidad\w*|ftp|zonas)\b")
_NUMBER_WORDS = {"dos": 2, "tres": 3, "cuatro": 4, "seis": 6, "siete": 7, "doce": 12}


def question_kind(question: str) -> str:
    """activity, history, wellness or planning: decides what the packet is built around."""
    normalized = _normalize(question)
    future_event = bool(_EVENT_IN_QUESTION.search(normalized) or _EVENT_NAME_FIRST.search(normalized))
    specific = not future_event and bool(_DAY_MONTH.search(normalized) or _ONE_ACTIVITY.search(normalized))
    if _PLANNING.search(normalized) and (not specific or re.search(r"\bprevist\w*", normalized)):
        return "planning"
    if specific:
        return "activity"
    if _WELLNESS.search(normalized) and not re.search(r"\b(?:carga|kilometros|km|horas)\b", normalized):
        return "wellness"
    if _HISTORY.search(normalized):
        return "history"
    if _WELLNESS.search(normalized):
        return "wellness"
    return "activity"


def history_window(question: str) -> tuple[int, int]:
    """Days of history the question asks for, and how many recent sessions to compare."""
    normalized = _normalize(question)
    days, compare = 90, 3
    match = re.search(r"\bultim[oa]s? (\d+|dos|tres|cuatro|seis|siete|doce) (dias|semanas|meses|entrenamientos|sesiones|"
                      r"carreras|salidas|actividades)\b", normalized)
    if match:
        count = _NUMBER_WORDS.get(match.group(1)) or int(match.group(1))
        unit = match.group(2)
        if unit == "dias":
            days = count
        elif unit == "semanas":
            days = count * 7
        elif unit == "meses":
            days = count * 30
        else:
            compare = count
    return max(7, min(days, 180)), max(2, min(compare, 6))


def resolve_scope(question: str, context: dict[str, Any], now: datetime) -> tuple[list[date], str]:
    """Dates the question is about, and how they were chosen."""
    try:
        resolved = list(resolve_dates(question, now=now, scope=DateResolutionScope.OBSERVED))
    except InvalidDateError as exc:
        raise V5Failure("INVALID_DATE") from exc
    today = now.astimezone(MADRID).date()
    resolved = sorted({day for day in resolved if day <= today})
    if resolved:
        return resolved[-MAX_WEEK_DAYS:], "explicit"
    sport = detect_sport(question)
    days = [activity_day(item) for item in _activities(context)
            if (sport is None or item.get("sport") == sport)]
    days = [day for day in days if day and day <= today]
    if days:
        return [max(days)], "latest_activity"
    return [today], "today"


_FATIGUE_REPORT = re.compile(
    r"\b(?:cansad\w*|agotad\w*|reventad\w*|fatigad\w*|sin fuerzas|duermo mal|durmiendo mal|dormido mal|"
    r"mal(?:a)? (?:noche|sueno)|no (?:he )?dormido|dolor\w*|molestia\w*|enferm\w*|resfriad\w*)\b")
_MONTHS = {"enero": 1, "febrero": 2, "marzo": 3, "abril": 4, "mayo": 5, "junio": 6, "julio": 7, "agosto": 8,
           "septiembre": 9, "setiembre": 9, "octubre": 10, "noviembre": 11, "diciembre": 12}
_EVENT_IN_QUESTION = re.compile(
    r"(?:el\s+)?(\d{1,2}) de (" + "|".join(_MONTHS) + r")(?: de (\d{4}))?\s+(?:tengo|es|corro|hago)?\s*(?:la|el)?\s*"
    r"([a-z0-9 ]{3,60}?(?:race|carrera|marat\w*|fondo|gravel|triatl\w*|trail|media|10k|21k|42k))\b")
_EVENT_NAME_FIRST = re.compile(
    r"\b(?:tengo|corro|hago)\s+(?:la|el)\s+([a-z0-9 ]{3,60}?)\s+el\s+(\d{1,2}) de (" + "|".join(_MONTHS)
    + r")(?: de (\d{4}))?")


def reports_fatigue(question: str) -> bool:
    return bool(_FATIGUE_REPORT.search(_normalize(question)))


def _event(name: str, when: date, today: date, **extra: Any) -> dict[str, Any]:
    days = (when - today).days
    return {"name": name.strip(), "date": when.isoformat(), "status": "past" if days < 0 else "upcoming",
            "days_until": days if days >= 0 else None, "days_since": -days if days < 0 else None,
            "weeks_until": round(days / 7, 1) if days >= 0 else None, **extra}


def race_calendar(question: str, context: dict[str, Any], today: date) -> list[dict[str, Any]]:
    """Races from the profile and from the question, each marked past or upcoming from today."""
    events: list[dict[str, Any]] = []
    payload = _payload(context)
    stored = (goals_to_races(context.get("goals") or []) + [payload.get("race")] + list(payload.get("races") or [])
              + list(context.get("saved_races") or []))
    for race in stored:
        if not isinstance(race, dict) or not race.get("date"):
            continue
        try:
            when = date.fromisoformat(str(race["date"])[:10])
        except ValueError:
            continue
        extra = {k: race[k] for k in ("target", "target_pace", "priority", "course", "distance_km", "sports")
                 if race.get(k)}
        if any(item["date"] == when.isoformat() for item in events):
            continue
        events.append(_event(str(race.get("name") or "carrera"), when, today,
                             source=str(race.get("source") or "perfil"), **extra))
    normalized = _normalize(question)
    found = [(m.group(4), m.group(1), m.group(2), m.group(3)) for m in _EVENT_IN_QUESTION.finditer(normalized)]
    found += [(m.group(1), m.group(2), m.group(3), m.group(4)) for m in _EVENT_NAME_FIRST.finditer(normalized)]
    for name, day, month, year in found:
        try:
            when = date(int(year) if year else today.year, _MONTHS[month], int(day))
        except ValueError:
            continue
        if not year and when < today:
            when = when.replace(year=today.year + 1)
        if not any(item["date"] == when.isoformat() for item in events):
            events.append(_event(name, when, today, source="pregunta"))
    events.sort(key=lambda item: item["date"])
    upcoming = [item for item in events if item["status"] == "upcoming"]
    for before, after in zip(upcoming, upcoming[1:]):
        gap = (date.fromisoformat(after["date"]) - date.fromisoformat(before["date"])).days
        after["weeks_after_previous"] = round(gap / 7, 1)
        after["previous_race"] = before["name"]
    return events


def _clock_seconds(text: str) -> int | None:
    parts = [int(p) for p in re.findall(r"\d+", str(text))]
    if len(parts) == 3:
        return parts[0] * 3600 + parts[1] * 60 + parts[2]
    if len(parts) == 2:
        return parts[0] * 60 + parts[1]
    return None


def race_vs_target(facts: dict[str, Any], race: dict[str, Any]) -> dict[str, Any]:
    """Finish time and pace against the targets, computed so the writer never does the subtraction."""
    out: dict[str, Any] = {}
    minutes = facts.get("duration_min")
    target = _clock_seconds(race.get("target") or "")
    if minutes and target:
        actual = round(minutes * 60)
        hours, rest = divmod(actual, 3600)
        out["finish_time"] = f"{hours}:{rest // 60:02d}:{rest % 60:02d}"
        diff = actual - target
        out["vs_target_time"] = (f"{abs(diff) // 60} min {abs(diff) % 60} s "
                                 + ("más lento" if diff > 0 else "más rápido") + " que el objetivo")
    pace, target_pace = _clock_seconds(facts.get("pace") or ""), _clock_seconds(race.get("target_pace") or "")
    if pace and target_pace:
        diff = pace - target_pace
        out["vs_target_pace"] = f"{abs(diff)} s/km " + ("más lento" if diff > 0 else "más rápido") + " que el objetivo"
    return out


def goals_to_races(goals: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Athlete goals from the backend (Stage 4) in the race-calendar shape. Goals win over other sources."""
    races = []
    for goal in goals:
        event = goal.get("event") if isinstance(goal, dict) else None
        if not isinstance(event, dict) or not event.get("start_date") or goal.get("status", "active") != "active":
            continue
        race: dict[str, Any] = {"name": event.get("name") or "carrera", "date": event["start_date"],
                                "source": "objetivo", "priority": goal.get("priority"),
                                "sports": event.get("sports")}
        course = next((c for c in event.get("courses") or [] if c.get("name") == goal.get("course_name")), None)
        if goal.get("course_name"):
            race["course"] = goal["course_name"]
        if course and course.get("distance_km"):
            race["distance_km"] = course["distance_km"]
        target = goal.get("target") or {}
        if target.get("kind") == "time" and target.get("value"):
            race["target"] = target["value"]
        races.append(race)
    return races


def races_to_remember(packet: dict[str, Any]) -> list[dict[str, str]]:
    """Upcoming races named in a question, to keep for later questions."""
    return [{"name": r["name"], "date": r["date"], "source": "pregunta anterior"}
            for r in (packet.get("athlete") or {}).get("races") or []
            if r.get("source") == "pregunta" and r.get("status") == "upcoming"]


def load_saved_races(path: Path) -> list[dict[str, Any]]:
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return []
    return [item for item in data if isinstance(item, dict)] if isinstance(data, list) else []


def save_races(path: Path, races: list[dict[str, str]]) -> None:
    if not races:
        return
    known = {item.get("date"): item for item in load_saved_races(path)}
    for race in races:
        known[race["date"]] = race
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(sorted(known.values(), key=lambda r: str(r.get("date"))), ensure_ascii=False,
                               indent=1), encoding="utf-8")


def power_zones(ftp: float | None) -> list[dict[str, Any]] | None:
    """Classic 7-zone model from FTP (Coggan percentages)."""
    if not ftp:
        return None
    bands = (("Z1 recuperación", 0, 0.55), ("Z2 resistencia", 0.56, 0.75), ("Z3 tempo", 0.76, 0.90),
             ("Z4 umbral", 0.91, 1.05), ("Z5 VO2max", 1.06, 1.20), ("Z6 anaeróbica", 1.21, 1.50),
             ("Z7 neuromuscular", 1.51, None))
    zones, start = [], 0
    for name, _low, high in bands:
        end = round(ftp * high) if high else None
        zones.append({"zone": name, "from_w": start, "to_w": end})
        start = (end or 0) + 1
    return zones


def is_ftp_question(question: str) -> bool:
    normalized = _normalize(question)
    if _ANALYSIS_WORDS.search(normalized) and not re.search(r"\bcalcul\w*\b[^.?]{0,40}\b(?:ftp|zonas)\b", normalized):
        return False  # an analysis that only mentions the FTP as a reference
    return bool(re.search(r"\b(?:calcul\w*|estim\w*|cual (?:es|seria)|dime|actualiz\w*|mis zonas)\b[^.?]{0,40}"
                          r"\b(?:ftp|zonas)\b|\bzonas? de (?:entrenamiento|potencia)\b", normalized))


def ftp_answer(packet: dict[str, Any]) -> str | None:
    ftp = (packet.get("athlete") or {}).get("ftp_w")
    zones = packet.get("power_zones")
    if not ftp or not zones:
        return None
    listed = "; ".join(f"{z['zone']}: {z['from_w']}-{z['to_w']} W" if z["to_w"] else f"{z['zone']}: más de {z['from_w'] - 1} W"
                       for z in zones)
    athlete = packet.get("athlete") or {}
    origin = athlete.get("ftp_source") or "Garmin (registrado)"
    lines = [f"Tu FTP actual es {ftp} W, según {origin}. Con ese valor, tus zonas de potencia son: {listed}."]
    if athlete.get("garmin_registered_ftp_w"):
        lines.append(f"En Garmin tienes registrado {athlete['garmin_registered_ftp_w']} W; conviene actualizarlo.")
    best20 = (packet.get("history") or {}).get("best_20min")
    if best20:
        estimate = round(best20["watts"] * 0.95)
        lines.append(f"Tu mejor media de 20 minutos reciente es de {best20['watts']} W ({best20['date']}), "
                     f"que daría un FTP aproximado de {estimate} W (95 %).")
        if abs(estimate - ftp) > ftp * 0.05:
            lines.append("La diferencia con el FTP registrado es grande: conviene confirmarlo con una prueba.")
    lines.append("Para calcular tu FTP actual con fiabilidad, haz una prueba de 20 minutos a tope tras un buen "
                 "calentamiento (FTP aproximado = 95 % de la media) o un test de rampa en rodillo.")
    return " ".join(lines)


def tsb_meaning(tsb: float | None) -> str | None:
    if tsb is None:
        return None
    if tsb < -20:
        return "fatiga alta (TSB muy negativo)"
    if tsb < -5:
        return "fatiga moderada (TSB negativo)"
    if tsb <= 5:
        return "equilibrio, ligera fatiga si es negativo (TSB cerca de cero)"
    return "fresco (TSB positivo)"


def build_packet(question: str, context: dict[str, Any], *, now: datetime,
                 power_provider: PowerSamplesProvider | None = None,
                 deadline: float | None = None) -> dict[str, Any]:
    now = now.astimezone(MADRID)
    kind = question_kind(question)
    if kind == "activity":
        days, how = resolve_scope(question, context, now)
    else:
        days, how = [now.date()], kind
    sport = detect_sport(question)
    activities = _activities(context)
    ftp = _ftp(context)
    wellness_now = _payload(context).get("wellness")
    series = wellness_series(context.get("history") or [], wellness_now, now.date(),
                             daily=context.get("wellness_days") or {})
    focus_day = days[-1]
    notes: list[str] = []

    on_days = [item for item in activities if activity_day(item) in set(days)] if kind == "activity" else []
    targets = [item for item in on_days if sport is None or item.get("sport") == sport]
    if sport and on_days and not targets:
        notes.append(f"No hay actividades de {sport} en las fechas pedidas; se muestran las de otros deportes.")
        targets = on_days
    targets.sort(key=lambda item: (activity_day(item) or date.min, str(item.get("started_at") or "")))

    packet: dict[str, Any] = {
        "current_time": now.isoformat(timespec="minutes"),
        "question_scope": {"kind": kind, "dates": [day.isoformat() for day in days], "chosen_by": how,
                           "sport": sport,
                           "asks_for_rest": bool(re.search(r"\b(?:recuper\w*|descans\w*)\b", _normalize(question))) or None},
        "athlete": {"ftp_w": int(ftp) if ftp else None,
                    "ftp_source": ("intervals.icu (estimado con tus salidas)" if _rolling_ftp(context)
                                   else "Garmin (registrado)" if ftp else None),
                    "garmin_registered_ftp_w": int(_registered_ftp(context)) if _rolling_ftp(context)
                    and _registered_ftp(context) else None,
                    "races": race_calendar(question, context, now.date()),
                    "reports_fatigue_or_poor_sleep": reports_fatigue(question) or None},
    }
    race_days = {item["date"] for item in packet["athlete"]["races"]}
    if re.search(r"\b(?:ftp|zonas?)\b", _normalize(question)) and ftp:
        packet["power_zones"] = power_zones(ftp)

    week_mode = len(days) > 1
    if week_mode:
        packet["activities"] = [activity_facts(item, ftp) for item in targets]
    else:
        detailed = []
        for item in targets[-MAX_TARGET_ACTIVITIES:]:
            facts = activity_facts(item, ftp)
            facts["comparison_with_similar_sessions"] = compare_with_similar(item, activities, ftp)
            if facts.get("date") in race_days:
                facts["is_race"] = True
                race = next(r for r in packet["athlete"]["races"] if r["date"] == facts["date"])
                facts["race"] = {k: race[k] for k in ("name", "target", "target_pace") if race.get(k)}
                facts["race"].update(race_vs_target(facts, facts["race"]))
            detailed.append(facts)
        packet["activities"] = detailed
    if not targets and kind == "activity":
        notes.append("No hay actividades registradas en las fechas pedidas.")
    if kind in {"history", "planning"}:
        window, compare = history_window(question)
        packet["history"] = history_summary(activities, now.date(), window, sport, ftp, compare)
        if kind == "planning":
            packet["history"].pop("weekly_load", None)
            packet["history"].pop("last_comparable_sessions", None)
    if is_ftp_question(question) and power_provider is not None:
        window_start = now.date() - timedelta(days=90)
        rides = sorted((a for a in activities if a.get("sport") == "cycling" and a.get("source") == "garmin"
                        and (activity_day(a) or date.min) >= window_start
                        and (a.get("duration_s") or 0) >= 1500 and a.get("normalized_power")),
                       key=lambda a: a.get("normalized_power") or 0, reverse=True)
        longest = sorted(rides, key=lambda a: a.get("duration_s") or 0, reverse=True)[:2]
        rides = rides[:3] + [a for a in longest if a not in rides[:3]]
        curves = _best_power(rides, power_provider, deadline, notes)
        best = max((c for c in curves if (c.get("best_mean_power_w") or {}).get("20min")),
                   key=lambda c: c["best_mean_power_w"]["20min"], default=None)
        if best:
            packet.setdefault("history", {})["best_20min"] = {"watts": best["best_mean_power_w"]["20min"],
                                                               "date": best["date"]}
    if kind in {"wellness", "planning"} or (kind == "history" and _WELLNESS.search(_normalize(question))):
        packet["wellness_trend"] = wellness_trend(series, now.date())
    if kind == "history" and _WELLNESS.search(_normalize(question)) and re.search(
            r"\b(?:relacion|relaciona\w*|influ\w*|afect\w*|coincid\w*)\b", _normalize(question)):
        weekly = history_summary(activities, now.date(), 90, None, ftp).get("weekly_load") or []
        packet.setdefault("history", {})["load_wellness_relation"] = load_wellness_relation(weekly, series)
    normalized_question = _normalize(question)
    if re.search(r"\bpotencia\s+maxima\b", normalized_question) and not wants_power_curve(question):
        if targets and not any(item.get("max_power") for item in targets):
            notes.append("La potencia máxima puntual no está en el resumen de esta actividad. "
                         "max_hr es pulso, no potencia.")
    if is_lap_question(question):
        laps = _activity_laps(targets, power_provider, deadline, notes)
        if laps:
            packet["laps"] = laps
        else:
            notes.append("El paquete NO contiene parciales ni vueltas: no se puede decir cuál fue el más rápido. "
                         "El ritmo de la actividad es el ritmo medio, no un parcial.")

    asks_max_power = bool(re.search(r"\bpotencia\s+maxima\b", _normalize(question)))
    lacks_max_power = targets and not any(item.get("max_power") for item in targets)
    cycling_analysis = (not week_mode and power_provider is not None and _ANALYSIS_WORDS.search(_normalize(question))
                        and any(item.get("sport") == "cycling" for item in targets))
    if (wants_power_curve(question) or cycling_analysis
            or (asks_max_power and lacks_max_power and power_provider is not None)):
        packet["best_power"] = _best_power(targets, power_provider, deadline, notes)

    packet["recovery"] = recovery_status(series, focus_day)
    if packet["recovery"]["overall"] == "not_assessable":
        known = sum(1 for day in series if day < focus_day)
        notes.append(f"Solo hay {known} días previos de bienestar; la línea base necesita al menos 7.")
    packet["load"] = load_summary(activities, focus_day, wellness_now)
    if focus_day < now.date() - timedelta(days=1):
        for key in ("atl", "ctl", "tsb", "atl_ctl_tsb_source"):
            packet["load"].pop(key, None)  # these values are today's: they say nothing about a past date.
    meaning = tsb_meaning(packet["load"].get("tsb"))
    if meaning:
        packet["load"]["tsb_meaning"] = meaning
    if not week_mode and packet["activities"]:
        packet["assessment"] = assessment_labels(packet["activities"][-1], packet["load"],
                                                 fatigue_reported=reports_fatigue(question))
    else:
        packet["assessment"] = week_assessment(packet["load"], fatigue_reported=reports_fatigue(question))
    plan_days = set(days)
    if kind == "planning":
        plan_days = {now.date() + timedelta(days=offset) for offset in range(8)}
    packet["plan_sessions"] = _plan_sessions(context, plan_days)
    goal_status = goal_plan_status(context, activities, now.date())
    if goal_status:
        packet["goal_plan"] = goal_status
        if goal_status["plan_outdated"]:
            notes.append("El plan guardado ya terminó: recomienda crear el de esta semana en Objetivos (Crear mi plan).")
    if kind == "planning" and not packet["plan_sessions"]:
        notes.append("No hay sesiones planificadas guardadas para los próximos días.")
    packet["data_notes"] = notes
    return packet


def _clock(seconds: float) -> str:
    seconds = int(round(seconds))
    hours, rest = divmod(seconds, 3600)
    return f"{hours}:{rest // 60:02d}:{rest % 60:02d}" if hours else f"{rest // 60}:{rest % 60:02d}"


def compact_laps(activity: dict[str, Any], normalized: dict[str, Any]) -> dict[str, Any] | None:
    """Garmin laps as the coach reads them: time, pace or speed and heart rate per lap, plus the fastest full lap."""
    running = activity.get("sport") == "running"
    rows = []
    for position, lap in enumerate(normalized.get("laps") or [], start=1):
        distance, duration = lap.get("distance_m"), lap.get("movingDuration_s") or lap.get("duration_s")
        if not distance or not duration or distance <= 0 or duration <= 0:
            continue
        row: dict[str, Any] = {"lap": position, "distance_km": round(distance / 1000, 2), "time": _clock(duration)}
        if running:
            row["pace_min_km"] = _clock(duration / (distance / 1000))
        else:
            row["speed_kmh"] = round(distance / duration * 3.6, 1)
        if lap.get("heart_rate_bpm"):
            row["avg_hr"] = round(lap["heart_rate_bpm"])
        if lap.get("power_w"):
            row["avg_power_w"] = round(lap["power_w"])
        row["_speed"] = distance / duration
        rows.append(row)
    if not rows:
        return None
    longest = max(r["distance_km"] for r in rows)
    full = [r for r in rows if r["distance_km"] >= longest * 0.95]
    fastest = max(full, key=lambda r: r["_speed"])
    slowest = min(full, key=lambda r: r["_speed"])
    for row in rows:
        row.pop("_speed")
    result = {"source": "Garmin (vueltas registradas)", "laps": rows[:60],
              "fastest_full_lap": fastest["lap"], "slowest_full_lap": slowest["lap"],
              "full_lap_distance_km": longest}
    if len(full) < len(rows):
        result["note"] = "Las vueltas más cortas (por ejemplo, la última) no cuentan para la más rápida."
    for split in normalized.get("fastest_splits_by_distance") or []:
        if split.get("distance_m") == 1000 and running and split.get("time_s"):
            result["garmin_fastest_1km"] = _clock(split["time_s"])
    return result


def _activity_laps(targets: list[dict[str, Any]], provider: Any, deadline: float | None,
                   notes: list[str]) -> list[dict[str, Any]]:
    get_laps = getattr(provider, "get_laps", None)
    if get_laps is None:
        return []
    results = []
    for activity in targets[-MAX_TARGET_ACTIVITIES:]:
        if activity.get("source") != "garmin" or not activity.get("id") or activity.get("sport") not in {"running", "cycling"}:
            continue
        remaining = (deadline - time.monotonic()) if deadline else 20.0
        if remaining < 3:
            notes.append("No dio tiempo a leer las vueltas de Garmin.")
            break
        try:
            summary, splits = get_laps(str(activity["id"]), timeout_seconds=min(20.0, remaining))
            from .coach_splits import normalize_garmin_splits
            normalized = normalize_garmin_splits(
                {"sport": activity["sport"], "source_records": [{"source": "garmin", "source_activity_id": str(activity["id"])}]},
                summary, splits)
            laps = compact_laps(activity, normalized)
        except Exception:  # noqa: BLE001 - a Garmin failure must not break the answer
            notes.append("No se pudieron leer las vueltas de Garmin de esta actividad.")
            continue
        if laps:
            results.append({"date": str(activity_day(activity) or ""), "activity": activity.get("name"), **laps})
    return results


def _best_power(targets: list[dict[str, Any]], provider: PowerSamplesProvider | None,
                deadline: float | None, notes: list[str]) -> list[dict[str, Any]]:
    rides = [item for item in targets if item.get("sport") == "cycling"]
    if not rides:
        notes.append("La curva de potencia solo se calcula para actividades de ciclismo.")
        return []
    if provider is None:
        notes.append("La lectura segundo a segundo de Garmin está desactivada; no se puede calcular la mejor potencia por duración.")
        return []
    results = []
    for ride in rides[-MAX_TARGET_ACTIVITIES:]:
        if ride.get("source") != "garmin" or not ride.get("id"):
            notes.append(f"La actividad {ride.get('name')} no viene de Garmin; no hay datos de potencia segundo a segundo.")
            continue
        remaining = (deadline - time.monotonic()) if deadline else 20.0
        if remaining < 5:
            notes.append("No quedó tiempo para leer la potencia segundo a segundo.")
            break
        try:
            samples = provider.get_power_samples(str(ride["id"]), timeout_seconds=min(20.0, remaining - 3))
        except Exception as exc:  # provider errors must not break the answer
            notes.append(f"No se pudo leer la potencia detallada de Garmin ({type(exc).__name__}).")
            continue
        best = best_power_windows(samples)
        if best:
            results.append({"activity_id": ride.get("id"), "date": (activity_day(ride) or date.min).isoformat(),
                            "best_mean_power_w": best})
        else:
            notes.append(f"La actividad {ride.get('name')} no tiene registro de potencia.")
    return results


def _prune(value: Any) -> Any:
    if isinstance(value, dict):
        return {k: _prune(v) for k, v in value.items() if v not in (None, [], {}, "")}
    if isinstance(value, list):
        return [_prune(v) for v in value]
    return value


# --------------------------------------------------------------------------- prompt

SYSTEM_PROMPT = """Eres un entrenador de resistencia (carrera y ciclismo) que habla en español de España.
Recibes una pregunta del atleta y un PAQUETE de análisis en JSON calculado por el sistema.

Reglas:
- Usa SOLO las cifras del paquete. No inventes ni calcules cifras nuevas; si una cifra no está, di que falta.
- Empieza con la respuesta directa a la pregunta en una frase.
- Después interpreta: compara con sus sesiones similares y con su línea base personal, y explica qué significa.
- Termina con una conclusión clara y una recomendación práctica para los próximos días.
- Si "recovery.overall" es "not_assessable" o faltan datos, dilo en una frase y baja la confianza, pero da igualmente la mejor conclusión posible con lo que hay.
- Si el atleta pide una puntuación (por ejemplo de 1 a 5), dala y justifícala con las cifras.
- No des consejos médicos. Si ves señales de sobrecarga (pulso en reposo alto y VFC baja varios días), recomienda consultar a un profesional.
- No propongas cambios en el plan guardado: puedes sugerir, pero el cambio lo aprueba el atleta en su flujo.
- "assessment" ya decide el veredicto: session_cost (coste de la sesión), week_load (carga de la semana),
  effort_score_1_5 (úsalo si piden una nota de 1 a 5) y recommended_focus. Redáctalos; no los cambies.
  continue_normal_training = seguir entrenando normal; one_or_two_easy_days_then_normal = uno o dos días suaves;
  recovery_with_easy_activity = semana de recuperación con actividad suave (bici o carrera muy suave), nunca solo descanso.
- Distingue la SESIÓN de la SEMANA: el coste de la sesión se juzga con session_intensity, intensity_factor,
  training_load y verdict; el acumulado se juzga con acute_chronic_ratio y load_trend. No mezcles uno con otro.
- La conclusión debe concordar con "verdict" (load_vs_own, intensity_vs_own, efficiency_vs_own) y con "load_trend". No digas "exigente" si load_vs_own es lower o much_lower.
- effort_score_1_5 mide el ESFUERZO de la sesión, no el rendimiento. Si piden notas de rendimiento (por ejemplo de 0 a 10),
  no uses effort_score: da cada nota a partir de verdict, delta_pct y best_power, y explica en qué se basa.
- Si hay best_power, cita al menos un mejor esfuerzo (por ejemplo 5 o 20 min) al analizar la sesión.
- question_scope.kind dice de qué va la pregunta:
  activity = una sesión concreta (activities); history = historial (history: totals, previous_totals,
  change_pct_vs_previous, weekly_load, peak_week, efficiency_trend, best_sessions, last_comparable_sessions);
  wellness = bienestar (wellness_trend: media de 7 días frente a 28 días; recovery.today_values: valores de hoy);
  planning = planificación (history, wellness_trend, plan_sessions, athlete.races con semanas hasta cada carrera).
  En history, wellness y planning NO bases la respuesta en una sola sesión: usa los agregados.
  Si previous_window_partial es true, avisa de que el periodo anterior tiene datos incompletos.
- En planning, responde con un plan concreto por días o por semanas, según lo que pida, con el número de días pedido.
- Habla siempre de tú al atleta. Si hay que proponer una semana, propónla tú.
- athlete.races trae weeks_after_previous: úsalo para la distancia entre carreras, no las semanas desde hoy.
- Si una actividad tiene race, nómbrala y usa finish_time, vs_target_time y vs_target_pace tal cual; no restes tú.
- No afirmes tendencias, estabilidad ni relaciones causales que no estén calculadas en el paquete.
- Si plan_sessions está vacío y piden mover o reorganizar sesiones, dilo en la primera frase y propone una semana tipo.
- Si history.load_counts_only existe, aclara que la carga solo cuenta esos deportes.
- Si athlete.reports_fatigue_or_poor_sleep es true, el atleta dice estar cansado o dormir mal: eso manda sobre la carga.
  Recomienda recuperar o una sesión muy suave hoy, nunca "haz el entrenamiento previsto".
- athlete.races: usa status, days_until y weeks_until tal cual. Una carrera "past" ya se corrió; no la presentes como próxima.
  Si una actividad tiene is_race, es esa carrera: trátala como competición.
- efficiency_trend.direction manda: improved = mejora, worse = empeora. No la inviertas.
- VFC (hrv) más alta es mejor; pulso en reposo más alto es peor.
- Eficiencia: menos pulso para la misma o mayor velocidad o potencia es MÁS eficiente. No uses velocidad de rodillo para eficiencia.
- Si hay power_zones, da las zonas tal cual. Si load.load_note existe, di que falta la carga reciente y no hables del ratio.
- Usa load.tsb_meaning para explicar el TSB; no lo interpretes tú.
- En missing_data escribe nombres en español para el atleta (sueño, pulso en reposo, VFC), nunca nombres de campos.
- Pon "score" solo si el atleta pide una puntuación o nota. Si pide un formato (notas, puntos fuertes y a mejorar), cúmplelo entero.
- ATL, CTL y TSB no tienen unidades. No escribas porcentajes ni cifras que no estén en el paquete.
- Si hay goal_plan, el atleta entrena con un plan hacia sus objetivos. Úsalo siempre:
  nombra la fase (this_week.phase) y lo que queda para el objetivo (weeks_to_goal o next_goal_race),
  compara load_done_so_far con target_load de la semana y comenta sessions_done y sessions_missed.
  adherence: on_track = va según el plan; slightly_behind = le falta alguna sesión; behind = va claramente por detrás.
  Tu recomendación debe servir para cumplir el plan y llegar al objetivo: di qué sesión de next_sessions hacer, o cuál suavizar o saltar si hay cansancio.
  Si recomiendas cambiar sesiones (cansancio, sesiones perdidas, recuperación mala), dile que lo aplique en Objetivos,
  en «¿Cambia algo esta semana?»: allí se propone el ajuste y él lo confirma. Tú no cambias el plan.
  No recomiendes recuperar en un solo día la carga perdida.
- Tono directo, sin halagos. Máximo 220 palabras. Sin tablas ni Markdown complejo.

Glosario del paquete: avg_hr pulso medio; max_hr pulso máximo; avg_power_w potencia media; max_power_w potencia máxima;
normalized_power_w potencia normalizada; intensity_factor potencia normalizada / FTP; tss carga de la sesión en
escala TSS (tss_method: power = potencia y FTP, hr = pulso y umbral, intervals = intervals.icu); variability_index
potencia normalizada / media (1,00-1,05 esfuerzo uniforme, >1,15 muy variable); watts_per_beat vatios por latido
(eficiencia, más es mejor); metres_per_beat metros por latido; delta_pct diferencia en % frente a la mediana de sesiones
similares; own_median mediana de SUS PROPIAS sesiones anteriores parecidas (no son otras personas); recovery.metrics.*.position above/below/usual frente a su rango habitual (p25–p75) de 28 días;
acute_chronic_ratio carga 7 días / media semanal de 28 días (0,8–1,2 habitual, >1,5 muy alta);
atl/ctl/tsb fatiga, forma y balance (fuente en atl_ctl_tsb_source); decoupling_pct deriva del pulso frente a la
potencia o el ritmo (menos de 5 % = buena resistencia aeróbica); athlete.ftp_source dice de dónde sale el FTP; best_mean_power_w mejor potencia media por duración.

Responde SOLO con JSON con estos campos, todos en frases completas:
- "direct_answer": la respuesta directa a la pregunta, con su cifra.
- "interpretation": 2 a 4 frases que comparan con sus propias sesiones similares (own_median, delta_pct), su carga y su recuperación, y explican qué significa.
- "score": solo si el atleta pide una puntuación o nota; la puntuación y su justificación. Si no, cadena vacía.
- "conclusion": una frase con el veredicto (bien, normal, flojo, exigente...).
- "recommendation": 1 a 3 frases con qué hacer los próximos días. Si pide una semana, propón los días.
- "confidence": "alta", "media" o "baja".
- "missing_data": lista corta de datos que faltan para responder mejor."""


RESPONSE_SCHEMA = {
    "type": "object",
    "properties": {
        "direct_answer": {"type": "string"},
        "interpretation": {"type": "string"},
        "score": {"type": "string"},
        "conclusion": {"type": "string"},
        "recommendation": {"type": "string"},
        "confidence": {"type": "string", "enum": ["alta", "media", "baja"]},
        "missing_data": {"type": "array", "items": {"type": "string"}},
    },
    "required": ["direct_answer", "interpretation", "score", "conclusion", "recommendation",
                 "confidence", "missing_data"],
}


_SCORE_REQUEST = re.compile(r"\b(?:puntu\w*|nota\w*|califica\w*|del 1 al|de 1 a|0 ?- ?10|1 ?- ?5|horquilla|escala)\b")
_WEEK_REQUEST = re.compile(r"\b(?:semana (?:posterior|siguiente|que viene|proxima)|proxima semana|"
                           r"proximos 7 dias|siete dias|7 dias)\b")


def asks_score(question: str) -> bool:
    return bool(_SCORE_REQUEST.search(_normalize(question)))


def build_messages(question: str, packet: dict[str, Any]) -> list[dict[str, str]]:
    reminders = []
    if not asks_score(question):
        reminders.append('No pidió puntuación: deja "score" vacío.')
    if wants_week_plan(question):
        reminders.append('Pide una semana: en "recommendation" propone los 7 días, uno a uno (lunes a domingo o día 1 a 7).')
    normalized = _normalize(question)
    kind = (packet.get("question_scope") or {}).get("kind")
    if kind in {"history", "planning", "wellness"}:
        reminders.append(f"Es una pregunta de tipo {kind}: responde con los agregados del paquete, no con una sola sesión.")
    days_asked = re.search(r"\b(?:solo )?(?:pudiera|puedo|podria) entrenar (\w+) dias\b", normalized)
    if days_asked:
        reminders.append(f"Propón exactamente {days_asked.group(1)} días de entrenamiento, ni uno más.")
    if (packet.get("athlete") or {}).get("reports_fatigue_or_poor_sleep"):
        reminders.append("Dice que está cansado o duerme mal: prioriza recuperar hoy.")
    if packet.get("best_power"):
        reminders.append("Cita best_power (mejores esfuerzos por duración) en el análisis.")
    if re.search(r"\b(?:0 ?(?:-|a) ?10|del 0 al 10|de 0 a 10)\b", normalized):
        reminders.append("Las notas de 0 a 10 son de rendimiento: no uses effort_score_1_5 para ellas.")
    if re.search(r"\bpuntos? fuertes?|a mejorar|debilidad", normalized):
        count = re.search(r"\b(tres|3|dos|2|cuatro|4)\b[^.?]{0,40}puntos? fuertes?", normalized)
        how_many = f" Da exactamente {count.group(1)} de cada." if count else ""
        reminders.append("Incluye puntos fuertes y puntos a mejorar, cada uno con su cifra." + how_many)
    reminders.append("No compares con niveles «esperados» ni con otros deportistas: solo con sus propias sesiones del paquete.")
    return [
        {"role": "system", "content": SYSTEM_PROMPT},
        {"role": "user", "content": "PREGUNTA:\n" + question.strip() + "\n\nPAQUETE:\n"
         + json.dumps(_prune(packet), ensure_ascii=False, separators=(",", ":"))
         + ("\n\nRECUERDA: " + " ".join(reminders) if reminders else "")},
    ]


# --------------------------------------------------------------------------- grounding

_DATE = re.compile(r"\b\d{4}-\d{2}-\d{2}\b|\b\d{1,2}/\d{1,2}(?:/\d{2,4})?\b")
_CLOCK = re.compile(r"\b\d{1,2}:\d{2}\b")
_NUMBER = re.compile(r"(?<![\w.])\d+(?:[.,]\d+)?(?![\w])")
_SUGGESTED_DURATION = re.compile(
    r"\b(?:1[5-9]|[2-9]\d|1[01]\d|120)(?:\s*(?:-|a|–)\s*(?:1[5-9]|[2-9]\d|1[01]\d|120))?\s*(?:min|minutos)\b",
    re.IGNORECASE)
_MONTH_DAY = re.compile(r"\b\d{1,2}\s+de\s+(?:enero|febrero|marzo|abril|mayo|junio|julio|agosto|"
                        r"septiembre|setiembre|octubre|noviembre|diciembre)\b", re.IGNORECASE)


def _numbers(text: str) -> list[float]:
    values = []
    for raw in _NUMBER.findall(text):
        try:
            values.append(float(raw.replace(",", ".")))
        except ValueError:
            continue
    return values


def ungrounded_numbers(answer: str, packet: dict[str, Any], question: str) -> list[str]:
    """Numbers in the answer that appear neither in the packet nor in the question."""
    source = json.dumps(packet, ensure_ascii=False)
    clocks_allowed = set(_CLOCK.findall(source)) | set(_CLOCK.findall(question))
    allowed = _numbers(_DATE.sub(" ", source)) + _numbers(question)
    # Day numbers of the dates in scope may be written as "9 de diciembre".
    for day_text in set(re.findall(r"\d{4}-\d{2}-\d{2}", source)):
        allowed.extend([float(day_text[8:10]), float(day_text[5:7]), float(day_text[:4])])
    # Durations may be written as "1 h 30 min".
    for minutes in re.findall(r'"(?:duration_min|minutes_7d)":\s*(\d+(?:\.\d+)?)', source):
        total = round(float(minutes))
        allowed.extend([float(total // 60), float(total % 60), round(total / 60, 1)])
    text = _DATE.sub(" ", answer)
    problems = []
    for clock in _CLOCK.findall(text):
        if clock not in clocks_allowed:
            problems.append(clock)
    text = _CLOCK.sub(" ", text)
    text = _MONTH_DAY.sub(" ", text)
    # Suggested session durations ("45 min", "30-60 minutos") are advice, not data.
    text = _SUGGESTED_DURATION.sub(" ", text)
    for value in _numbers(text):
        if value <= 10 and value == int(value):
            continue  # scales (1-5), counts of days or sessions
        integer = value == int(value)
        if any(abs(value - abs(ref)) <= max(0.06, abs(ref) * 0.006)
               or (integer and abs(ref) >= 10 and abs(value - abs(ref)) < 1)
               or value == round(abs(ref), 1) for ref in allowed):
            continue
        problems.append(f"{value:g}")
    return problems


_LAP_CLAIM = re.compile(r"\b(?:parcial\w*|vuelta\w*|ultimo km|ultimo kilometro|primer km|"
                        r"primer kilometro|km \d+|kilometro \d+)\b")
_PEOPLE_CLAIM = re.compile(r"\b(?:companer\w+|otros (?:atletas|ciclistas|corredores)|rivales)\b")


def unsupported_claims(answer: str, packet: dict[str, Any]) -> list[str]:
    """Statements the packet cannot support, whatever numbers they carry."""
    normalized = _normalize(answer)
    problems = []
    has_laps = "laps" in json.dumps(packet)
    for match in _LAP_CLAIM.finditer(normalized):
        # Saying that laps are missing is fine; describing one is not.
        window = normalized[max(0, match.start() - 40):match.end() + 40]
        if not has_laps and not re.search(r"\b(?:no (?:hay|tengo|dispongo|consta|aparece)\w*|sin|faltan?)\b", window):
            problems.append("se describe un parcial o vuelta que no está en el paquete")
            break
    if _PEOPLE_CLAIM.search(normalized):
        problems.append("las sesiones similares son del propio atleta, no de compañeros")
    assessment = packet.get("assessment") or {}
    cost = assessment.get("session_cost")
    # Easy sessions suggested for the coming days describe the plan, not the session just done.
    described = re.split(r"\b(?:recomendacion|semana propuesta)\s*:", normalized)[0]
    if cost in {"low", "moderate"} and re.search(
            r"\b(?:coste (?:fisiologico )?(?:muy )?alto|muy (?:dura|exigente|intensa)|sesion (?:muy )?exigente)\b",
            normalized):
        problems.append(f"session_cost es {cost}: no la describas como alta o muy exigente")
    if cost in {"high", "very_high"} and re.search(r"\b(?:muy (?:facil|suave|ligera)|coste (?:fisiologico )?bajo)\b",
                                                   described):
        problems.append(f"session_cost es {cost}: no la describas como suave")
    if (packet.get("athlete") or {}).get("reports_fatigue_or_poor_sleep") and re.search(
            r"\b(?:si,? puedes (?:realizar|hacer|entrenar)|realiza (?:la sesion|el entreno|el entrenamiento)|"
            r"(?:continua|sigue|manten)\w* (?:con )?(?:el |tu )?entrenamiento normal)\b", normalized):
        problems.append("el atleta dice estar cansado o dormir mal: recomienda recuperar, no entrenar normal")
    for race in (packet.get("athlete") or {}).get("races") or []:
        name = _normalize(race.get("name") or "").split()
        key = next((word for word in name if len(word) > 4 and word not in {"carrera", "maraton", "gravel", "race"}), None)
        if race.get("status") == "past" and key and re.search(
                key + r"[^.]{0,60}\b(?:en menos de|faltan|quedan|proxim\w*|dentro de)\b|"
                r"\b(?:en menos de|faltan|quedan|proxim\w*|dentro de)\b[^.]{0,60}" + key, normalized):
            problems.append(f"{race['name']} ya se corrió el {race['date']}: no es una carrera próxima")
    if assessment.get("recommended_focus") == "continue_normal_training" and not (
            packet.get("question_scope") or {}).get("asks_for_rest") and re.search(r"\bdescanso total\b", normalized):
        problems.append("recommended_focus es seguir entrenando normal: no recomiendes descanso total")
    problems += _claims_against_labels(normalized, packet)
    return problems


def _claims_against_labels(normalized: str, packet: dict[str, Any]) -> list[str]:
    problems = []
    assessment = packet.get("assessment") or {}
    week = assessment.get("week_load") or (packet.get("load") or {}).get("load_trend")
    week_claim = r"carga (?:semanal|de (?:la|esta) semana|acumulada|de los ultimos 7 dias)[^.]{0,50}"
    if week in {"usual", "below_usual", "unknown", None} and re.search(
            week_claim + r"\b(?:mucho )?(?:mas alta|superior|por encima|muy alta|elevada)\b", normalized):
        problems.append(f"week_load es {week or 'desconocida'}: no digas que la carga semanal es alta")
    if week in {"above_usual", "well_above_usual"} and re.search(
            week_claim + r"\b(?:por debajo|inferior|baja)\b", normalized):
        problems.append(f"week_load es {week}: la carga semanal está por encima de lo habitual")
    if re.search(r"\bcarga (?:\w+ ){0,3}(?:es |fue )?(?:nula|de 0|cero)\b", normalized) and (
            packet.get("load") or {}).get("load_note"):
        problems.append("las sesiones recientes existen pero llegaron sin carga: no digas que la carga es nula")
    recovery = packet.get("recovery") or {}
    if recovery.get("overall") == "not_assessable" and re.search(
            r"(?:dentro de|en) (?:tu|su) (?:rango|nivel) habitual|dentro de lo (?:normal|habitual)|"
            r"valores (?:normales|habituales)", normalized):
        problems.append("no hay línea base de bienestar: no digas que un valor está en tu rango habitual")
    if "laps" not in json.dumps(packet) and not packet.get("best_power") and (
            packet.get("question_scope") or {}).get("kind") == "activity" and re.search(
            r"\b(?:ritmo|esfuerzo|potencia) (?:fue |se mantuvo |muy )?(?:estable|constante|regular)\b|"
            r"\bsin caida (?:de|del) (?:rendimiento|ritmo)\b", normalized):
        problems.append("sin parciales ni muestras no se puede decir si el ritmo fue estable")
    kind = (packet.get("question_scope") or {}).get("kind")
    if kind == "activity" and "laps" not in json.dumps(packet) and re.search(
            r"\b(?:segunda mitad|primera mitad|al final)\b[^.]{0,60}\b(?:cayo|bajo|empeoro|subio|mejoro|se mantuvo)\b|"
            r"\b(?:cayo|bajo|empeoro|subio|mejoro|se mantuvo)\b[^.]{0,60}\b(?:segunda mitad|primera mitad)\b|"
            r"\besfuerzo (?:bastante |muy )?(?:constante|estable|regular)\b", normalized):
        problems.append("sin parciales no se puede decir cómo evolucionó el esfuerzo dentro de la sesión")
    wellness_days = (packet.get("wellness_trend") or {}).get("days_with_data")
    if wellness_days is not None and wellness_days < 14 and re.search(
            r"\b(?:bienestar|sueno|descanso)\b[^.]{0,40}\btendencia (?:negativa|positiva|a la baja|al alza|clara)\b",
            normalized):
        problems.append(f"con {wellness_days} días de bienestar no hay tendencia")
    if wellness_days is not None and wellness_days < 14 and re.search(
            r"\b(?:bienestar|sueno|recuperacion)\b[^.]{0,30}\b(?:es |esta |parece )?(?:preocupante|estable|bueno|malo|"
            r"excelente|deficiente|normal)\b", normalized):
        problems.append(f"con {wellness_days} días de bienestar y sin línea base no califiques el bienestar")
    if kind == "activity" and "laps" not in json.dumps(packet) and re.search(
            r"\b(?:se mantuvo|fue) (?:estable|constante)\b|\bsin caida\b", normalized):
        problems.append("sin parciales no se puede decir si el rendimiento se mantuvo")
    for race in (packet.get("athlete") or {}).get("races") or []:
        weeks = race.get("weeks_after_previous")
        match = re.search(r"\b(una|dos|tres|cuatro|cinco|seis|\d+) semanas? de (?:diferencia|separacion)\b", normalized)
        if weeks is not None and match:
            said = _NUMBER_WORDS.get(match.group(1)) or ({"una": 1, "cinco": 5}.get(match.group(1))) or (
                int(match.group(1)) if match.group(1).isdigit() else None)
            if said is not None and abs(said - weeks) >= 1:
                problems.append(f"entre {race.get('previous_race')} y {race['name']} hay {_number_es(weeks)} semanas")
    ctl = (packet.get("load") or {}).get("ctl")
    if ctl is not None and ctl < 30 and re.search(r"\bbase aerobica (?:solida|buena|alta|amplia)\b|forma (?:alta|buena|solida)", normalized):
        problems.append(f"un CTL de {_number_es(ctl)} es bajo: no es una base sólida")
    if re.search(r"\bpotencia maxima[^.]{0,40}\bnormalizad", normalized):
        problems.append("la potencia normalizada no es potencia máxima")
    if (packet.get("load") or {}).get("load_note") and re.search(
            r"\bcarga (?:actual|semanal|reciente|de (?:la|esta) semana) (?:es |esta )?(?:baja|alta|insuficiente)\b|"
            r"\bconfirma que no (?:estas )?acumul", normalized):
        problems.append("la carga reciente es desconocida (faltan datos): no la califiques de baja o alta")
    if re.search(r"\b(?:debes|tienes que|deberias) proponer\b|\bpropon (?:una|tu)\b", normalized):
        problems.append("propón tú la semana: no le pidas al atleta que la proponga")
    for sport, trend in ((packet.get("history") or {}).get("efficiency_trend") or {}).items():
        direction = trend.get("direction")
        word = {"cycling": r"(?:bici\w*|ciclismo)", "running": r"(?:carrera|running|correr)"}.get(sport)
        if not word or not direction:
            continue
        better = r"(?:ha mejorado|mejora\w*|mas eficiente|mayor eficiencia|ha subido)"
        worse = r"(?:ha empeorado|empeora\w*|menos eficiente|menor eficiencia|ha bajado|ha caido)"
        said_better = re.search(r"eficiencia[^.]{0,60}" + better + "|" + better + r"[^.]{0,40}eficiencia", normalized)
        said_worse = re.search(r"eficiencia[^.]{0,60}" + worse + "|" + worse + r"[^.]{0,40}eficiencia", normalized)
        only_sport = len((packet.get("history") or {}).get("efficiency_trend") or {}) == 1 or re.search(word, normalized)
        if only_sport and direction == "worse" and said_better and not said_worse:
            problems.append(f"la eficiencia en {sport} ha empeorado (direction worse): no digas que mejora")
        if only_sport and direction == "improved" and said_worse and not said_better:
            problems.append(f"la eficiencia en {sport} ha mejorado (direction improved): no digas que empeora")
    if re.search(r"\b(?:vfc|hrv)\b[^.]{0,40}\b(?:mas alta|subio|aumento)\b[^.]{0,60}\b(?:fatiga|peor|mal)", normalized):
        problems.append("una VFC más alta es buena señal, no fatiga")
    for match in re.finditer(r"(\d+(?:[.,]\d+)?) (?:vatios|w) por latido", normalized):
        if float(match.group(1).replace(",", ".")) > 6:
            problems.append(f"{match.group(1)} vatios por latido no es posible: mezcla pulso y eficiencia")
    first = (packet.get("wellness_trend") or {}).get("first_day")
    if first:
        months = ("enero", "febrero", "marzo", "abril", "mayo", "junio", "julio", "agosto", "septiembre",
                  "octubre", "noviembre", "diciembre")
        before = [m for i, m in enumerate(months, 1) if i < int(first[5:7]) and int(first[5:7]) - i <= 3]
        if before and re.search(r"\b(?:" + "|".join(before) + r")\b[^.]{0,80}\b(?:estres|sueno|pulso en reposo)\b|"
                                r"\b(?:estres|sueno|pulso en reposo)\b[^.]{0,80}\b(?:" + "|".join(before) + r")\b",
                                normalized):
            problems.append(f"solo hay bienestar desde {first}: no hay sueño ni estrés de meses anteriores")
    if re.search(r"\bel atleta\b", normalized):
        problems.append("háblale de tú, no en tercera persona")
    return problems


_WEEKDAYS = ("lunes", "martes", "miercoles", "jueves", "viernes", "sabado", "domingo")


def wants_week_plan(question: str) -> bool:
    return bool(_WEEK_REQUEST.search(_normalize(question))) and question_kind(question) not in {"wellness", "history"}


def format_problems(question: str, recommendation: str) -> list[str]:
    """Check that a requested 7-day plan has seven days."""
    if not wants_week_plan(question):
        return []
    text = _normalize(recommendation)
    days = {day for day in _WEEKDAYS if day in text} | set(re.findall(r"\bdia (\d)\b", text))
    return [] if len(days) >= 7 else [f"la semana pedida tiene {len(days)} días; deben ser 7"]


def week_assessment(load: dict[str, Any], *, fatigue_reported: bool = False) -> dict[str, Any]:
    """Focus for questions not about one session: weekly load and what the athlete reports."""
    week = load.get("load_trend") or "unknown"
    focus = ("recovery_with_easy_activity" if fatigue_reported or week == "well_above_usual"
             else "one_or_two_easy_days_then_normal" if week == "above_usual" else "continue_normal_training")
    return {"fatigue_reported": fatigue_reported or None, "week_load": week, "recommended_focus": focus}


_EFFORT_SCORE = {"moderate": 3, "high": 4, "very_high": 5}
_INTENSITY_POINTS = {"easy": 0, "moderate": 1, "hard": 2, "very_hard": 3}
_LOAD_POINTS = {"much_lower": -1, "lower": 0, "similar": 1, "higher": 2, "much_higher": 3}


def assessment_labels(facts: dict[str, Any], load: dict[str, Any], *, fatigue_reported: bool = False) -> dict[str, Any]:
    """Session cost, weekly load and focus, decided in code so the writer cannot contradict them."""
    verdict = (facts.get("comparison_with_similar_sessions") or {}).get("verdict") or {}
    points = _INTENSITY_POINTS.get(str(facts.get("session_intensity")), 1)
    points += _LOAD_POINTS.get(str(verdict.get("load_vs_own")), 1)
    if (facts.get("duration_min") or 0) >= 240:
        points += 1
    if (facts.get("aerobic_te") or 0) >= 4:
        points += 1
    long_run = facts.get("sport") == "running" and ((facts.get("distance_km") or 0) >= 30
                                                     or (facts.get("duration_min") or 0) >= 150)
    if facts.get("is_race") or long_run:
        points = max(points, 6)  # a race or a marathon-length run is always very costly
    session_cost = "low" if points <= 1 else "moderate" if points <= 3 else "high" if points <= 5 else "very_high"
    week = load.get("load_trend") or "unknown"
    if session_cost == "very_high" or week == "well_above_usual":
        focus = "recovery_with_easy_activity"
    elif session_cost == "high" or week == "above_usual":
        focus = "one_or_two_easy_days_then_normal"
    else:
        focus = "continue_normal_training"
    if fatigue_reported:
        focus = "recovery_with_easy_activity"
    return {"fatigue_reported": fatigue_reported or None, "session_cost": session_cost, "effort_score_1_5": _EFFORT_SCORE[session_cost] if session_cost != "low" else (1 if points <= 0 else 2),
            "week_load": week, "recommended_focus": focus}


# --------------------------------------------------------------------------- deterministic factual answers

_ANALYSIS_WORDS = re.compile(r"\b(?:analiz\w*|que tal|valora\w*|compar\w*|como (?:fue|ha ido|me fue)|evalu\w*|"
                             r"resumen|recomiend\w*|semana|recuper\w*|esperad\w*|puntua\w*|deberia)\b")
_METRIC_QUESTION = re.compile(r"\b(?:potencia (?:maxima|media|normalizada)|pulso (?:maximo|medio)|"
                              r"frecuencia cardiaca (?:maxima|media)|distancia|cuantos (?:km|kilometros)|"
                              r"cuanto (?:dure|duro|tiempo)|desnivel|sostenid\w*)\b")


def is_simple_factual(question: str) -> bool:
    normalized = _normalize(question)
    if _ANALYSIS_WORDS.search(normalized):
        return False
    return bool(_METRIC_QUESTION.search(normalized) or is_lap_question(question))


def _number_es(value: Any) -> str:
    text = f"{value:g}" if isinstance(value, float) else str(value)
    return text.replace(".", ",")


def _activity_label(facts: dict[str, Any]) -> str:
    sport = {"cycling": "salida en bici", "running": "carrera", "swimming": "sesión de natación",
             "strength": "sesión de fuerza"}.get(str(facts.get("sport")), "actividad")
    parts = [f"tu {sport} del {facts.get('date')}"]
    if facts.get("distance_km"):
        parts.append(f"{_number_es(facts['distance_km'])} km")
    if facts.get("duration_min"):
        parts.append(f"{_number_es(facts['duration_min'])} min")
    return parts[0] + (f" ({', '.join(parts[1:])})" if len(parts) > 1 else "")


def _comparison_line(facts: dict[str, Any], key: str, label: str) -> str:
    entry = (facts.get("comparison_with_similar_sessions") or {}).get(key)
    if not isinstance(entry, dict) or entry.get("delta_pct") is None:
        return ""
    delta = entry["delta_pct"]
    direction = "más" if delta > 0 else "menos"
    return (f" Es un {_number_es(abs(delta))} % {direction} que la mediana de tus sesiones parecidas "
            f"({_number_es(entry['own_median'])}{label}).")


def _lap_text(lap: dict[str, Any]) -> str:
    value = f"{lap['pace_min_km']} min/km" if lap.get("pace_min_km") else f"{_number_es(lap['speed_kmh'])} km/h"
    text = f"la vuelta {lap['lap']} ({_number_es(lap['distance_km'])} km en {lap['time']}): {value}"
    if lap.get("avg_hr"):
        text += f", {lap['avg_hr']} ppm"
    return text


def lap_answer(facts: dict[str, Any], lap_data: dict[str, Any]) -> str:
    laps = {lap["lap"]: lap for lap in lap_data["laps"]}
    fastest, slowest = laps[lap_data["fastest_full_lap"]], laps[lap_data["slowest_full_lap"]]
    lines = [f"En {_activity_label(facts)}, la vuelta más rápida fue {_lap_text(fastest)}."]
    if slowest is not fastest:
        lines.append(f"La más lenta, {_lap_text(slowest)}.")
    if lap_data.get("garmin_fastest_1km") and facts.get("sport") == "running":
        lines.append(f"Garmin marca como tu mejor kilómetro {lap_data['garmin_fastest_1km']}.")
    if len(laps) <= 12:
        values = [lap.get("pace_min_km") or f"{_number_es(lap['speed_kmh'])} km/h" for lap in lap_data["laps"]]
        lines.append("Todas las vueltas: " + ", ".join(values) + ".")
    if lap_data.get("note"):
        lines.append(lap_data["note"])
    return " ".join(lines)


def factual_answer(question: str, packet: dict[str, Any]) -> str | None:
    """Template answer for a single-metric question, straight from the packet."""
    activities = packet.get("activities") or []
    if not activities:
        return None
    facts = activities[-1]
    normalized = _normalize(question)
    lines: list[str] = []
    lap_data = next((item for item in packet.get("laps") or [] if item.get("date") == facts.get("date")), None)
    if is_lap_question(question) and lap_data:
        return lap_answer(facts, lap_data)
    if is_lap_question(question):
        if re.search(r"\b(?:mitad\w*|perdiendo|conforme|hasta el final)\b", normalized):
            lines.append(f"No tengo los parciales por vuelta de {_activity_label(facts)}, así que no puedo comparar "
                         "cómo fue el principio con el final ni decir si hubo caída de rendimiento.")
        else:
            lines.append(f"No tengo los parciales por vuelta de {_activity_label(facts)}, así que no puedo decirte cuál fue el más rápido.")
        if facts.get("pace"):
            lines.append(f"Lo que sí tengo es el ritmo medio: {facts['pace']}.")
        elif facts.get("avg_speed_kmh"):
            lines.append(f"Lo que sí tengo es la velocidad media: {_number_es(facts['avg_speed_kmh'])} km/h.")
        if facts.get("source") == "garmin":
            lines.append("Los parciales están en Garmin; puedo leerlos cuando se active la lectura de vueltas.")
        else:
            lines.append("Esta actividad llegó desde " + str(facts.get("source") or "otra plataforma").capitalize()
                         + ", que no me envía los parciales.")
        return " ".join(lines)
    if wants_power_curve(question):
        best = next((item for item in packet.get("best_power") or [] if item.get("date") == facts.get("date")), None)
        if not best:
            return None
        windows = best["best_mean_power_w"]
        minutes = re.search(r"(\d+)\s*(?:min|minutos)", normalized)
        wanted = f"{minutes.group(1)}min" if minutes and f"{minutes.group(1)}min" in windows else None
        listing = ", ".join(f"{label.replace('min', ' min')}: {watts} W" for label, watts in windows.items())
        if wanted:
            lines.append(f"Tu mejor potencia media sostenida durante {minutes.group(1)} minutos en "
                         f"{_activity_label(facts)} fue de {windows[wanted]} W.")
        else:
            lines.append(f"Tus mejores potencias medias en {_activity_label(facts)}: {listing}.")
        if packet.get("athlete", {}).get("ftp_w") and wanted:
            ftp = packet["athlete"]["ftp_w"]
            origin = packet["athlete"].get("ftp_source") or "Garmin (registrado)"
            lines.append(f"Tu FTP es {ftp} W, según {origin}.")
        if wanted:
            rest = ", ".join(f"{label.replace('min', ' min')}: {watts} W" for label, watts in windows.items()
                             if label != wanted)
            if rest:
                lines.append(f"Otras duraciones: {rest}.")
        return " ".join(lines)
    metrics = [
        (r"potencia maxima", "max_power_w", "potencia máxima", " W"),
        (r"potencia normalizada", "normalized_power_w", "potencia normalizada", " W"),
        (r"potencia media", "avg_power_w", "potencia media", " W"),
        (r"(?:pulso|frecuencia cardiaca) maxim", "max_hr", "pulso máximo", " ppm"),
        (r"(?:pulso|frecuencia cardiaca) medi", "avg_hr", "pulso medio", " ppm"),
        (r"desnivel", "elevation_gain_m", "desnivel positivo", " m"),
        (r"distancia|cuantos (?:km|kilometros)", "distance_km", "distancia", " km"),
        (r"cuanto (?:dure|duro|tiempo)", "duration_min", "duración", " min"),
    ]
    for pattern, key, label, unit in metrics:
        if re.search(pattern, normalized):
            if key == "max_power_w" and key not in facts:
                best = next((item for item in packet.get("best_power") or []
                             if item.get("date") == facts.get("date")), None)
                one_minute = (best or {}).get("best_mean_power_w", {}).get("1min")
                if one_minute:
                    return (f"Garmin no me da la potencia máxima puntual de {_activity_label(facts)}, pero tu "
                            f"mejor minuto fue de {one_minute} W.")
            if key not in facts:
                return (f"No tengo la {label} de {_activity_label(facts)} en el resumen sincronizado."
                        if label.startswith(("potencia", "distancia", "duración")) else
                        f"No tengo el {label} de {_activity_label(facts)} en el resumen sincronizado.")
            article = "La" if label.startswith(("potencia", "distancia", "duración")) else "El"
            return (f"{article} {label} de {_activity_label(facts)} fue de {_number_es(facts[key])}{unit}."
                    + _comparison_line(facts, key, unit))
    return None


_COST_TEXT = {"low": "suave", "moderate": "moderada", "high": "exigente", "very_high": "muy exigente"}
_WEEK_TEXT = {"usual": "en tu nivel habitual", "below_usual": "por debajo de lo habitual",
              "above_usual": "por encima de lo habitual", "well_above_usual": "muy por encima de lo habitual"}
_FOCUS_TEXT = {
    "continue_normal_training": "Puedes seguir con tu entrenamiento normal.",
    "one_or_two_easy_days_then_normal": "Haz uno o dos días suaves antes de volver a cargar.",
    "recovery_with_easy_activity": "Plantea unos días de recuperación con actividad suave (rodaje o bici muy fácil), sin intensidad.",
}


def assessment_answer(packet: dict[str, Any], question: str = "") -> str | None:
    """Deterministic assessment from the computed labels, used when the model fails."""
    assessment = packet.get("assessment")
    activities = packet.get("activities") or []
    if not assessment or not activities:
        return None
    facts = activities[-1]
    lines = [f"Valoración de {_activity_label(facts)}: sesión {_COST_TEXT.get(assessment['session_cost'], 'normal')}."]
    details = []
    for key, label, unit in (("training_load", "carga", ""), ("normalized_power_w", "potencia normalizada", " W"),
                             ("avg_hr", "pulso medio", " ppm"), ("pace", "ritmo medio", ""),
                             ("avg_speed_kmh", "velocidad media", " km/h")):
        if key in facts:
            details.append(f"{label} {_number_es(facts[key])}{unit}")
    if details:
        lines.append("Datos: " + ", ".join(details) + ".")
    for key, label, unit in (("training_load", "La carga", ""), ("normalized_power_w", "La potencia normalizada", " W")):
        line = _comparison_line(facts, key, unit)
        if line:
            lines.append(label + " " + line.replace(" Es un", "es un", 1).lstrip())
    week = (packet.get("load") or {}).get("acute_chronic_ratio")
    if week is not None:
        lines.append(f"La carga de los últimos 7 días está {_WEEK_TEXT.get(assessment['week_load'], 'sin referencia')} "
                     f"(ratio {_number_es(week)}).")
    lines.append(_FOCUS_TEXT.get(assessment["recommended_focus"], ""))
    if asks_score(question):
        lines.append(f"Esfuerzo de la sesión: {assessment['effort_score_1_5']} de 5.")
    if wants_week_plan(question):
        lines.append(week_skeleton(assessment["recommended_focus"], _sport_of(facts)))
    return " ".join(line for line in lines if line)


_WEEK_TEMPLATES = {
    "recovery_with_easy_activity": ("descanso o paseo", "{easy} muy suave 30-45 min", "descanso",
                                    "{easy} suave 45 min", "descanso o movilidad", "{easy} suave 60 min",
                                    "{easy} suave 45-60 min"),
    "one_or_two_easy_days_then_normal": ("descanso", "{easy} suave 45 min", "{easy} normal 60 min",
                                         "{easy} con algún cambio de ritmo 60 min", "descanso",
                                         "{easy} larga a ritmo cómodo", "{easy} suave 45 min"),
    "continue_normal_training": ("{easy} suave 45 min", "{easy} con series o tempo 60 min", "descanso",
                                 "{easy} normal 60 min", "descanso o movilidad", "{easy} larga a ritmo cómodo",
                                 "{easy} suave 45 min"),
}
_WEEKDAY_NAMES = ("Lunes", "Martes", "Miércoles", "Jueves", "Viernes", "Sábado", "Domingo")


def _sport_of(facts: dict[str, Any]) -> str:
    sport = _normalize(str(facts.get("sport") or facts.get("type") or ""))
    return "rodaje" if any(word in sport for word in ("run", "carrera", "correr")) else "bici"


def week_skeleton(focus: str, easy: str = "bici") -> str:
    """A 7-day outline that follows the focus decided in code."""
    days = _WEEK_TEMPLATES.get(focus, _WEEK_TEMPLATES["continue_normal_training"])
    return "Semana propuesta: " + "; ".join(
        f"{name}: {day.format(easy=easy)}" for name, day in zip(_WEEKDAY_NAMES, days)) + "."


_SPORT_ES = {"cycling": "bici", "running": "carrera", "strength": "fuerza", "walking": "caminar", "other": "otros"}


def history_answer(packet: dict[str, Any]) -> str | None:
    """Deterministic summary of the history aggregates, used when the model fails."""
    history = packet.get("history")
    if not history:
        return None
    window = history["window"]
    lines = [f"Del {window['from']} al {window['to']} ({window['days']} días):"]
    for sport, totals in (history.get("totals") or {}).items():
        change = (history.get("change_pct_vs_previous") or {}).get(sport) or {}
        text = (f"{_SPORT_ES.get(sport, sport)}: {totals['sessions']} sesiones, {_number_es(totals['hours'])} h, "
                f"{_number_es(totals['km'])} km")
        diffs = [f"{'+' if change[key] > 0 else ''}{_number_es(change[key])} % de {label}"
                 for key, label in (("hours", "horas"), ("km", "km")) if change.get(key) is not None]
        if diffs:
            text += f" ({', '.join(diffs)} frente al periodo anterior)"
        lines.append(text + ".")
    recent = history.get("last_comparable_sessions") or []
    if len(recent) >= 2:
        def describe(item: dict[str, Any]) -> str:
            parts = [item.get("date", ""), item.get("pace") or (f"{_number_es(item['avg_speed_kmh'])} km/h"
                                                                 if item.get("avg_speed_kmh") else "")]
            if item.get("avg_hr"):
                parts.append(f"{_number_es(item['avg_hr'])} ppm")
            for key, label in (("metres_per_beat", "m/latido"), ("watts_per_beat", "W/latido")):
                if item.get(key):
                    parts.append(f"{_number_es(item[key])} {label}")
            return " ".join(p for p in parts if p)
        lines.append("Últimas sesiones comparables: " + "; ".join(describe(item) for item in recent) + ".")
        key = "metres_per_beat" if any(i.get("metres_per_beat") for i in recent) else "watts_per_beat"
        scored = [i for i in recent if i.get(key)]
        if scored:
            top = max(scored, key=lambda i: i[key])
            lines.append(f"La más eficiente fue la del {top['date']} ({_number_es(top[key])} "
                         f"{'m' if key == 'metres_per_beat' else 'W'} por latido): es el criterio que uso para elegir la mejor.")
    peak = history.get("peak_week")
    if peak:
        names = ", ".join(f"{a['name']} ({a['date']})" for a in peak.get("top_activities") or [])
        lines.append(f"Semana de más carga: la del {peak['week_start']}, con carga {_number_es(peak['load'])}"
                     + (f"; sobre todo {names}." if names else "."))
    for sport, trend in (history.get("efficiency_trend") or {}).items():
        if trend.get("direction"):
            word = {"improved": "ha mejorado", "worse": "ha empeorado", "stable": "se mantiene"}[trend["direction"]]
            lines.append(f"Eficiencia en {_SPORT_ES.get(sport, sport)} ({trend['metric'].replace('_', ' ')}): {word} "
                         f"({_number_es(trend['first_half_median'])} a {_number_es(trend['second_half_median'])}).")
    if history.get("previous_window_partial"):
        lines.append("El periodo anterior tiene datos incompletos.")
    focus = (packet.get("assessment") or {}).get("recommended_focus")
    if focus:
        lines.append(_FOCUS_TEXT.get(focus, ""))
    return " ".join(line for line in lines if line)


_WELLNESS_ES = {"sleep_minutes": ("sueño", " min"), "sleep_score": ("puntuación de sueño", ""),
                "resting_hr": ("pulso en reposo", " ppm"), "hrv_ms": ("VFC", " ms"), "stress_avg": ("estrés medio", "")}
WELLNESS_MIN_DAYS = 14


def wellness_answer(packet: dict[str, Any], question: str = "") -> str | None:
    """Deterministic wellness answer when there is not enough history for the model to compare."""
    trend = packet.get("wellness_trend")
    if trend is None:
        return None
    days = trend.get("days_with_data") or 0
    lines = []
    values = []
    for metric, (label, unit) in _WELLNESS_ES.items():
        entry = trend.get(metric)
        if entry:
            text = f"{label} {_number_es(entry['last_7d_mean'])}{unit}"
            if entry.get("previous_28d_mean") is not None:
                text += f" (antes {_number_es(entry['previous_28d_mean'])}{unit})"
            values.append(text)
    if values:
        lines.append("Media de los últimos 7 días: " + ", ".join(values) + ".")
    today_values = (packet.get("recovery") or {}).get("today_values") or {}
    today = [f"{_WELLNESS_ES[m][0]} {_number_es(v)}{_WELLNESS_ES[m][1]}" for m, v in today_values.items() if m in _WELLNESS_ES]
    if today:
        lines.append("Hoy: " + ", ".join(today) + ".")
    if days < WELLNESS_MIN_DAYS:
        since = f" (desde el {trend['first_day']})" if trend.get("first_day") else ""
        lines.append(f"Solo tengo {days} días de datos de bienestar{since}, así que todavía no puedo compararlos con "
                     "tus cuatro semanas anteriores ni relacionarlos con tus semanas de más carga. "
                     f"Necesito al menos {WELLNESS_MIN_DAYS} días para decirte si hay una tendencia.")
    if re.search(r"\b(?:entren\w*|carga|actividad\w*)\b", _normalize(question)):
        by_sport = (packet.get("load") or {}).get("by_sport") or {}
        recent = [f"{_SPORT_ES.get(sport, sport)} {item['sessions_7d']} sesiones ({_number_es(item['minutes_7d'])} min)"
                  for sport, item in by_sport.items() if item.get("sessions_7d")]
        if recent:
            lines.append("Entrenamiento de los últimos 7 días: " + ", ".join(recent) + ".")
        trend = (packet.get("load") or {}).get("load_trend")
        if trend:
            lines.append(f"La carga de la semana está {_WEEK_TEXT.get(trend, 'sin referencia')}.")
    focus = (packet.get("assessment") or {}).get("recommended_focus")
    if (packet.get("athlete") or {}).get("reports_fatigue_or_poor_sleep"):
        lines.append(_FOCUS_TEXT["recovery_with_easy_activity"])
    elif focus and len(lines) > 1:
        lines.append(_FOCUS_TEXT.get(focus, ""))
    return " ".join(line for line in lines if line) if lines else None


def load_wellness_relation(weekly: list[dict[str, Any]], series: dict[date, dict[str, float]]) -> dict[str, Any]:
    """Wellness in the heaviest third of the weeks against the rest: a comparison, not a cause."""
    rows = []
    for week in weekly:
        start = date.fromisoformat(week["week_start"])
        days = [series[start + timedelta(days=i)] for i in range(7) if start + timedelta(days=i) in series]
        if len(days) >= 4:
            means = {}
            for metric in ("resting_hr", "hrv_ms", "sleep_minutes", "sleep_score", "stress_avg"):
                values = [d[metric] for d in days if metric in d]
                if len(values) >= 3:
                    means[metric] = sum(values) / len(values)
            rows.append((week, means))
    if len(rows) < 4:
        return {"weeks_with_wellness": len(rows)}
    rows.sort(key=lambda row: row[0].get("load") or 0, reverse=True)
    top = rows[:max(2, len(rows) // 3)]
    rest = rows[len(top):]
    out: dict[str, Any] = {"weeks_with_wellness": len(rows), "heavy_weeks": [w["week_start"] for w, _ in top],
                           "metrics": {}}
    for metric in ("resting_hr", "hrv_ms", "sleep_minutes", "sleep_score", "stress_avg"):
        heavy = [m[metric] for _, m in top if metric in m]
        light = [m[metric] for _, m in rest if metric in m]
        if len(heavy) >= 2 and len(light) >= 2:
            a, b = sum(heavy) / len(heavy), sum(light) / len(light)
            out["metrics"][metric] = {"heavy_weeks_mean": round(a, 1), "other_weeks_mean": round(b, 1),
                                      "difference": round(a - b, 1)}
    return out


def relation_answer(packet: dict[str, Any]) -> str | None:
    relation = (packet.get("history") or {}).get("load_wellness_relation")
    if relation is None:
        return None
    if not relation.get("metrics"):
        return (f"Solo tengo bienestar suficiente en {relation.get('weeks_with_wellness', 0)} semanas, así que todavía "
                "no puedo comparar tus semanas de más carga con el resto.")
    weeks = ", ".join(relation["heavy_weeks"])
    labels = {"resting_hr": ("pulso en reposo", " ppm"), "hrv_ms": ("VFC", " ms"), "sleep_minutes": ("sueño", " min"),
              "sleep_score": ("puntuación de sueño", ""), "stress_avg": ("estrés medio", "")}
    parts = [f"{labels[m][0]} {_number_es(v['heavy_weeks_mean'])}{labels[m][1]} frente a "
             f"{_number_es(v['other_weeks_mean'])}{labels[m][1]}" for m, v in relation["metrics"].items()]
    lines = [f"En tus semanas de más carga ({weeks}) tuviste de media: " + "; ".join(parts) + ", comparado con el resto de semanas."]
    good = {"resting_hr": -1, "hrv_ms": 1, "sleep_minutes": 1, "sleep_score": 1, "stress_avg": -1}
    worse = [labels[m][0] for m, v in relation["metrics"].items() if v["difference"] * good[m] < 0
             and abs(v["difference"]) >= max(1.0, abs(v["other_weeks_mean"]) * 0.03)]
    if worse:
        lines.append("En esas semanas empeoró: " + ", ".join(worse) + ".")
    else:
        lines.append("No se ve un empeoramiento claro del bienestar en esas semanas.")
    lines.append(f"Es una comparación de {relation['weeks_with_wellness']} semanas, no demuestra causa y efecto.")
    return " ".join(lines)


def needs_wellness_template(packet: dict[str, Any], question: str) -> bool:
    trend = packet.get("wellness_trend")
    if trend is None or (trend.get("days_with_data") or 0) >= WELLNESS_MIN_DAYS:
        return False
    kind = (packet.get("question_scope") or {}).get("kind")
    return kind == "wellness" or (kind == "history" and bool(_WELLNESS.search(_normalize(question))))


def planning_answer(packet: dict[str, Any], question: str = "") -> str | None:
    """Deterministic planning outline from the races, the weekly load and the focus decided in code."""
    if (packet.get("question_scope") or {}).get("kind") != "planning":
        return None
    lines = []
    upcoming = [r for r in (packet.get("athlete") or {}).get("races") or [] if r.get("status") == "upcoming"]
    for race in upcoming:
        lines.append(f"{race['name']}: faltan {race['days_until']} días ({_number_es(race['weeks_until'])} semanas).")
    if not packet.get("plan_sessions"):
        lines.append("No tengo sesiones planificadas guardadas para los próximos días, así que te propongo una semana tipo.")
    focus = (packet.get("assessment") or {}).get("recommended_focus") or "continue_normal_training"
    lines.append(_FOCUS_TEXT.get(focus, ""))
    days_asked = re.search(r"\b(?:pudiera|puedo|podria) entrenar (\w+) dias\b", _normalize(question))
    count = None
    if days_asked:
        word = days_asked.group(1)
        count = _NUMBER_WORDS.get(word) or (int(word) if word.isdigit() else None)
    template = _WEEK_TEMPLATES.get(focus, _WEEK_TEMPLATES["continue_normal_training"])
    sessions = [day for day in template if "descanso" not in day]
    if count:
        sessions = (sessions + ["fuerza 45 min"])[:count]
        lines.append(f"Con {count} días: " + "; ".join(f"día {i}: {d.format(easy='bici')}" for i, d in enumerate(sessions, 1))
                     + ". El resto, descanso o movilidad.")
    else:
        lines.append(week_skeleton(focus, "bici"))
    lines.append("No cambio tu plan guardado: si te encaja, apruébalo desde tu flujo de plan.")
    return " ".join(line for line in lines if line)


def fallback_answer(question: str, packet: dict[str, Any]) -> str | None:
    """Template answer chosen by the kind of question, used when the model fails."""
    kind = (packet.get("question_scope") or {}).get("kind")
    if is_ftp_question(question) and packet.get("power_zones"):
        return ftp_answer(packet)
    if kind == "activity":
        if is_simple_factual(question) or is_lap_question(question):
            return factual_answer(question, packet) or assessment_answer(packet, question)
        return assessment_answer(packet, question) or factual_answer(question, packet)
    if kind == "wellness" or needs_wellness_template(packet, question):
        return wellness_answer(packet, question)
    if kind == "planning":
        return planning_answer(packet, question)
    return history_answer(packet)


def _prune_sentences(text: str, problems: list[str]) -> str:
    numbers = [p for p in problems if re.fullmatch(r"[\d:.,]+", p)]
    kept = []
    for sentence in re.split(r"(?<=[.!?])\s+", text.strip()):
        tokens = set(re.findall(r"\d+(?::\d{2})?(?:[.,]\d+)?", sentence))
        tokens |= {t.replace(",", ".") for t in tokens}
        if not any(number in tokens or number.replace(".", ",") in tokens for number in numbers):
            kept.append(sentence)
    return " ".join(kept)


# --------------------------------------------------------------------------- run

def _content(response: dict[str, Any]) -> str:
    if response.get("done_reason") == "length":
        raise V5Failure("MODEL_TRUNCATED")
    return str((response.get("message") or {}).get("content") or response.get("response") or "")


def run_coach_v5(question: str, context: dict[str, Any], *, now: datetime, model_call: ModelCall,
                 power_provider: PowerSamplesProvider | None = None,
                 budget_seconds: float = 100.0) -> V5Result:
    started = time.monotonic()
    deadline = started + budget_seconds
    event: dict[str, Any] = {"engine": "v5", "model_calls": 0, "phase_seconds": {}}
    if is_change_request(question):
        raise V5Failure("PLAN_CHANGE_REQUEST", event)
    packet = build_packet(question, context, now=now, power_provider=power_provider, deadline=deadline)
    event["phase_seconds"]["packet"] = round(time.monotonic() - started, 3)
    event["scope"] = packet["question_scope"]
    early = None
    if (packet.get("history") or {}).get("load_wellness_relation") is not None:
        early = relation_answer(packet)
    elif is_ftp_question(question) and packet.get("power_zones"):
        early = ftp_answer(packet)
    elif needs_wellness_template(packet, question):
        early = wellness_answer(packet, question)
    if early:
        event["validation"] = "template_by_kind"
        event["budget_consumed_seconds"] = round(time.monotonic() - started, 3)
        return V5Result(answer=early, event=event, structured_output={
            "engine": "v5", "mode": "template", "confidence": "alta", "missing_data": [], "packet": _prune(packet)})
    if (is_lap_question(question) and "laps" not in json.dumps(packet)
            and (packet.get("question_scope") or {}).get("kind") == "activity"):
        laps = factual_answer(question, packet)
        if laps:
            if _ANALYSIS_WORDS.search(_normalize(question)) or re.search(r"\b(?:ritmo|pulsaciones|pulso)\b", _normalize(question)):
                laps = " ".join(part for part in (laps, assessment_answer(packet, question)) if part)
            event["validation"] = "lap_template"
            event["budget_consumed_seconds"] = round(time.monotonic() - started, 3)
            return V5Result(answer=laps, event=event, structured_output={
                "engine": "v5", "mode": "factual", "confidence": "alta", "missing_data": ["vueltas"],
                "packet": _prune(packet)})
    if is_simple_factual(question) and (packet.get("question_scope") or {}).get("kind") == "activity":
        factual = factual_answer(question, packet)
        if factual:
            event["validation"] = "factual_template"
            event["budget_consumed_seconds"] = round(time.monotonic() - started, 3)
            return V5Result(answer=factual, event=event, structured_output={
                "engine": "v5", "mode": "factual", "confidence": "alta", "missing_data": [],
                "packet": _prune(packet)})
    messages = build_messages(question, packet)
    last_problem = "NOT_RUN"
    last_parsed: V5Answer | None = None
    last_problems: list[str] = []
    for attempt in range(2):
        remaining = deadline - time.monotonic()
        if remaining < 8:
            raise V5Failure("BUDGET_EXHAUSTED", event)
        call_started = time.monotonic()
        try:
            response = model_call(messages, remaining - 2, RESPONSE_SCHEMA)
        except V5Failure:
            raise
        except Exception as exc:
            raise V5Failure(f"MODEL_ERROR_{type(exc).__name__}", event) from exc
        event["model_calls"] += 1
        event["phase_seconds"][f"model_{attempt + 1}"] = round(time.monotonic() - call_started, 3)
        content = _content(response)
        try:
            parsed = V5Answer.model_validate_json(content)
        except ValidationError:
            last_problem = "INVALID_JSON"
            messages = messages + [
                {"role": "assistant", "content": content[:4000]},
                {"role": "user", "content": "La respuesta no era JSON válido con todos los campos pedidos (direct_answer, interpretation, score, conclusion, recommendation, confidence, missing_data). Repítela en ese formato."},
            ]
            continue
        if not asks_score(question) and parsed.score:
            parsed = parsed.model_copy(update={"score": ""})
        answer_text = parsed.text()
        problems = ungrounded_numbers(answer_text, packet, question)
        problems += unsupported_claims(answer_text, packet)
        problems += format_problems(question, parsed.recommendation)
        if problems:
            last_parsed, last_problems = parsed, problems
            last_problem = "UNGROUNDED_CONTENT"
            event["ungrounded"] = problems[:10]
            messages = messages + [
                {"role": "assistant", "content": content[:4000]},
                {"role": "user", "content": "Problemas: " + ", ".join(problems[:10])
                 + ". Reescribe la respuesta usando solo datos del paquete, sin perder la conclusión."},
            ]
            continue
        answer = answer_text.strip()
        event["validation"] = "passed"
        event["budget_consumed_seconds"] = round(time.monotonic() - started, 3)
        structured = {"engine": "v5", "confidence": parsed.confidence,
                      "missing_data": parsed.missing_data, "packet": _prune(packet)}
        return V5Result(answer=answer, structured_output=structured, event=event)
    salvaged = _salvage(last_parsed, last_problems, packet, question)
    if salvaged:
        event["validation"] = "pruned_after_retry"
        event["budget_consumed_seconds"] = round(time.monotonic() - started, 3)
        return V5Result(answer=salvaged, event=event, structured_output={
            "engine": "v5", "mode": "pruned", "confidence": last_parsed.confidence if last_parsed else "baja",
            "missing_data": last_parsed.missing_data if last_parsed else [], "packet": _prune(packet)})
    factual = fallback_answer(question, packet)
    if factual:
        event["validation"] = "factual_fallback"
        return V5Result(answer=factual, event=event, structured_output={
            "engine": "v5", "mode": "factual", "confidence": "media", "missing_data": [],
            "packet": _prune(packet)})
    event["validation"] = last_problem
    raise V5Failure(last_problem, event)


def _salvage(parsed: V5Answer | None, problems: list[str], packet: dict[str, Any], question: str) -> str | None:
    """Drop the sentences with ungrounded numbers; keep the answer if its core survives."""
    if parsed is None or any(not re.fullmatch(r"[\d:.,]+", p) for p in problems):
        return None
    fields = {name: _prune_sentences(getattr(parsed, name), problems)
              for name in ("direct_answer", "interpretation", "score", "conclusion", "recommendation")}
    if not fields["direct_answer"] or not fields["conclusion"] or not fields["recommendation"]:
        return None
    if len(fields["interpretation"]) < 20:
        fields["interpretation"] = "Sin más detalle verificable en los datos disponibles."
    candidate = parsed.model_copy(update=fields).text()
    if ungrounded_numbers(candidate, packet, question) or unsupported_claims(candidate, packet):
        return None
    return candidate


# --------------------------------------------------------------------------- Garmin detail provider

class GarminActivityDetailsProvider:
    """Read per-sample power from Garmin Connect, only when explicitly enabled.

    Uses the activity id of Garmin-sourced activities from the synced summary, so no
    cross-provider identity matching is needed. Tokens stay in the local token store.
    """

    def __init__(self, *, token_store: Path | None = None, enabled: bool | None = None):
        self.token_store = token_store or Path(os.getenv("GARMINTOKENS", "~/.garminconnect")).expanduser()
        self.enabled = enabled if enabled is not None else (
            os.getenv("COACH_V5_GARMIN_DETAILS_ENABLED", "").strip().lower() in {"1", "true", "on"})
        self._client = None

    def get_power_samples(self, activity_id: str, *, timeout_seconds: float) -> list[tuple[float, float]]:
        if not self.enabled:
            raise RuntimeError("GARMIN_DETAILS_DISABLED")
        if not re.fullmatch(r"\d{5,20}", activity_id):
            raise ValueError("GARMIN_ACTIVITY_ID_INVALID")
        self._login()
        details = self._client.get_activity_details(activity_id, maxchart=100000, maxpoly=0)
        return parse_power_samples(details)

    def get_laps(self, activity_id: str, *, timeout_seconds: float) -> tuple[dict[str, Any], dict[str, Any]]:
        """Activity summary and lapDTOs of one Garmin activity (read-only)."""
        if not self.enabled:
            raise RuntimeError("GARMIN_DETAILS_DISABLED")
        if not re.fullmatch(r"\d{5,20}", activity_id):
            raise ValueError("GARMIN_ACTIVITY_ID_INVALID")
        self._login()
        summary = self._client.get_activity(activity_id)
        splits = self._client.get_activity_splits(activity_id)
        if not isinstance(summary, dict) or not isinstance(splits, dict):
            raise ValueError("GARMIN_RESPONSE_INVALID")
        nested = summary.get("summaryDTO") if isinstance(summary.get("summaryDTO"), dict) else {}
        summary = {**nested, **{k: v for k, v in summary.items() if not isinstance(v, (dict, list))}}
        return summary, splits

    def _login(self) -> None:
        if self._client is not None:
            return
        if not self.token_store.exists():
            raise RuntimeError("GARMIN_TOKEN_STORE_UNAVAILABLE")
        from garminconnect import Garmin

        client = Garmin(retry_attempts=0)
        client.username = None
        client.password = None
        client.login(str(self.token_store))
        self._client = client


def parse_power_samples(details: Any) -> list[tuple[float, float]]:
    if not isinstance(details, dict):
        return []
    index: dict[str, int] = {}
    for descriptor in details.get("metricDescriptors") or []:
        if isinstance(descriptor, dict) and isinstance(descriptor.get("metricsIndex"), int):
            index[str(descriptor.get("key"))] = descriptor["metricsIndex"]
    power_index = index.get("directPower")
    time_key = next((key for key in ("sumElapsedDuration", "sumDuration", "directTimestamp") if key in index), None)
    if power_index is None or time_key is None:
        return []
    time_index = index[time_key]
    scale = 1000.0 if time_key == "directTimestamp" else 1.0
    samples = []
    origin = None
    for row in details.get("activityDetailMetrics") or []:
        metrics = row.get("metrics") if isinstance(row, dict) else None
        if not isinstance(metrics, list) or max(power_index, time_index) >= len(metrics):
            continue
        t, p = metrics[time_index], metrics[power_index]
        if not isinstance(t, (int, float)) or not isinstance(p, (int, float)):
            continue
        t = float(t) / scale
        origin = t if origin is None else origin
        samples.append((t - origin, float(p)))
    return samples


def model_call_from_ollama(generate: Callable[..., dict[str, Any]], *, num_ctx: int, num_predict: int) -> ModelCall:
    def call(messages: list[dict[str, str]], timeout: float, schema: dict[str, Any]) -> dict[str, Any]:
        return generate(messages, think=False, timeout_seconds=timeout, num_predict=num_predict,
                        response_schema=schema, num_ctx=num_ctx)
    return call
