from __future__ import annotations

import math
from datetime import date, datetime
from numbers import Real
from zoneinfo import ZoneInfo

from .planning import workouts
from .store import load_active_training_plan_postgres

MADRID = ZoneInfo("Europe/Madrid")

PLAN_FIELDS = ("id", "revision", "start_date", "end_date", "objective", "mode")
SESSION_TEXT_FIELDS = ("sport", "session_type", "title", "description", "status", "intensity", "target_pace")
SESSION_NUMERIC_FIELDS = (
    "duration_min", "duration_max", "distance_km", "target_power_w",
)


def _iso_date(value: object) -> date | None:
    if isinstance(value, datetime):
        return None
    if isinstance(value, date):
        return value
    if not isinstance(value, str):
        return None
    try:
        parsed = date.fromisoformat(value)
    except ValueError:
        return None
    return parsed if parsed.isoformat() == value else None


def _project_phases(value: object) -> list[dict[str, str]] | None:
    if not isinstance(value, list) or not value:
        return None

    phases = []
    for phase in value:
        if not isinstance(phase, dict):
            return None
        name = phase.get("name")
        start = _iso_date(phase.get("start_date"))
        end = _iso_date(phase.get("end_date"))
        if not isinstance(name, str) or not name.strip() or start is None or end is None or start > end:
            return None
        phases.append({"name": name, "start_date": start.isoformat(), "end_date": end.isoformat()})
    return phases


def _project_session(value: object, ftp: float | None = None, ftp_source: str | None = None) -> dict | None:
    if not isinstance(value, dict):
        return None
    session_id = value.get("id")
    session_date = _iso_date(value.get("date"))
    if (
        not isinstance(session_id, str) or not session_id
        or session_date is None
        or not isinstance(value.get("sport"), str)
        or not isinstance(value.get("session_type"), str)
        or not isinstance(value.get("status"), str)
    ):
        return None

    sequence = value.get("sequence")
    projected = {
        "id": session_id,
        "date": session_date.isoformat(),
        "sequence": sequence if isinstance(sequence, int) and not isinstance(sequence, bool) else 0,
        "sport": value["sport"],
        "session_type": value["session_type"],
        "status": value["status"],
        "optional": value.get("optional") if isinstance(value.get("optional"), bool) else False,
    }
    for key in SESSION_TEXT_FIELDS:
        item = value.get(key)
        if isinstance(item, str):
            projected[key] = item
    for key in SESSION_NUMERIC_FIELDS:
        item = value.get(key)
        if isinstance(item, Real) and not isinstance(item, bool) and math.isfinite(item):
            projected[key] = item
    try:
        workout = workouts.view(value, ftp)
    except Exception:  # an odd legacy session must not break the plan page
        workout = None
    if workout is not None:
        workout["intervals"] = _intervals_state(value)
        if ftp_source:
            workout["ftp_source"] = ftp_source
        projected["workout"] = workout
    strength = _strength_view(value.get("strength"))
    if strength is not None:
        projected["strength"] = strength
        projected["recommended"] = value.get("recommended") is True
    return projected


STRENGTH_ITEM_KEYS = ("id", "name", "pattern", "role", "sets", "reps", "hold_s", "rir", "rest_s", "load", "per_hand",
                      "load_text", "technique", "unilateral", "adaptation", "unit")


def _strength_view(value: object) -> dict | None:
    """The exercises of a Stage 7 strength session, with only plain values."""
    if not isinstance(value, dict) or not isinstance(value.get("exercises"), list):
        return None
    exercises = []
    for item in value["exercises"]:
        if isinstance(item, dict) and isinstance(item.get("id"), str) and isinstance(item.get("name"), str):
            exercises.append({key: item[key] for key in STRENGTH_ITEM_KEYS
                              if key in item and isinstance(item[key], (str, int, float, bool, list, type(None)))})
    reduction = value.get("reduction") if isinstance(value.get("reduction"), dict) else None
    return {
        "focus": value.get("focus") if isinstance(value.get("focus"), str) else None,
        "exercises": exercises,
        "omitted": [x for x in value.get("omitted") or [] if isinstance(x, str)],
        "reduction": reduction.get("cause") if reduction and isinstance(reduction.get("cause"), str) else None,
        "minutes_available": value.get("minutes_available") if isinstance(value.get("minutes_available"), int) else None,
    }


def _intervals_state(session: dict) -> str | None:
    """'sent' when the intervals.icu calendar has this version, 'updating' when the next sync will update it."""
    if not session.get("intervals_event_id"):
        return None
    from .intervals_workouts import body_hash, event_body
    try:
        current = body_hash(event_body(session))
    except Exception:
        return None
    return "sent" if current == session.get("intervals_hash") else "updating"


FTP_SOURCES = {"request": "indicado al crear el plan", "profile": "del perfil", "intervals_eftp": "eFTP de intervals.icu",
               "best_20min": "mejor 20 min × 0,95"}


def _plan_ftp_source(plan: dict) -> str | None:
    goal_plan = plan.get("goal_plan") if isinstance(plan.get("goal_plan"), dict) else {}
    cycling = goal_plan.get("cycling") if isinstance(goal_plan.get("cycling"), dict) else {}
    if not cycling:
        return "del perfil (plan anterior a las reglas de ciclismo)" if _plan_ftp(plan) else None
    return FTP_SOURCES.get(cycling.get("ftp_source"))


def _plan_ftp(plan: dict) -> float | None:
    goal_plan = plan.get("goal_plan") if isinstance(plan.get("goal_plan"), dict) else {}
    cycling = goal_plan.get("cycling") if isinstance(goal_plan.get("cycling"), dict) else {}
    ftp = cycling.get("ftp", goal_plan.get("ftp"))
    return ftp if isinstance(ftp, Real) and not isinstance(ftp, bool) and math.isfinite(ftp) and ftp > 0 else None


def _project_plan(plan: dict | None, now: datetime | None = None) -> dict:
    if plan is None:
        return {"state": "none", "plan": None}

    start = _iso_date(plan.get("start_date"))
    end = _iso_date(plan.get("end_date"))
    if start is None or end is None or start > end:
        raise ValueError("Invalid training plan date range")

    reference = now if now is not None else datetime.now(MADRID)
    if reference.tzinfo is None:
        reference = reference.replace(tzinfo=MADRID)
    today = reference.astimezone(MADRID).date()
    state = "not_started" if today < start else "finished" if today > end else "current"

    ftp = _plan_ftp(plan)
    sessions = [_project_session(item, ftp, _plan_ftp_source(plan)) for item in plan.get("sessions", [])]
    sessions = [item for item in sessions if item is not None]
    sessions.sort(key=lambda item: (item["date"], item["sequence"]))

    projected = {key: plan.get(key) for key in PLAN_FIELDS}
    projected["start_date"] = start.isoformat()
    projected["end_date"] = end.isoformat()
    projected["sessions"] = sessions
    phases = _project_phases(plan.get("phases"))
    if phases is not None:
        projected["phases"] = phases
    return {"state": state, "plan": projected}


def get_web_training_plan(owner_id: str, now: datetime | None = None) -> dict:
    plan = load_active_training_plan_postgres(owner_id, read_only=True)
    return _project_plan(plan, now)