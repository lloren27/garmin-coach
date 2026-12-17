"""Goal-based training plans (Stage 4): periodised blocks up to each goal, sessions for the next 7 days.

Everything here is deterministic: phases, weekly load and sessions are computed in code from
the athlete's goals, current load (CTL/ATL), recovery signals and availability. The language
model never decides numbers; it may only explain the result.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from datetime import date, timedelta
from statistics import mean
from typing import Any

PHASE_LABELS = {
    "base": "Base", "build": "Construcción", "specific": "Específico", "taper": "Afinado",
    "race": "Semana de carrera", "recovery": "Recuperación", "transition": "Transición",
}
BIKE_SPORTS = {"cycling", "gravel", "mtb"}
RUN_SPORTS = {"running", "trail"}
DEFAULT_DAYS = (1, 2, 3, 5, 6)  # Tue, Wed, Thu, Sat, Sun
MAX_WEEKLY_RAMP = 0.08          # weekly load grows at most 8 % ...
MAX_CTL_RAMP_TSS = 40           # ... and never more than ~40 TSS/week (≈ +6 CTL/week)


class PlanInputError(ValueError):
    pass


@dataclass(frozen=True)
class Availability:
    days: tuple[int, ...] = DEFAULT_DAYS
    weekly_hours: float | None = None
    long_day: int = 6  # Sunday
    strength_sessions: int = 1

    @classmethod
    def from_payload(cls, payload: dict[str, Any] | None) -> "Availability":
        payload = payload or {}
        days = payload.get("days", list(DEFAULT_DAYS))
        if not isinstance(days, list) or not 2 <= len(set(days)) <= 7 or any(
                not isinstance(d, int) or not 0 <= d <= 6 for d in days):
            raise PlanInputError("days must list 2 to 7 weekdays (0=Monday … 6=Sunday)")
        hours = payload.get("weekly_hours")
        if hours is not None:
            try:
                hours = float(hours)
            except (TypeError, ValueError) as exc:
                raise PlanInputError("weekly_hours must be a number") from exc
            if not 2 <= hours <= 30:
                raise PlanInputError("weekly_hours must be between 2 and 30")
        long_day = payload.get("long_day", 6 if 6 in days else max(days))
        if long_day not in days:
            raise PlanInputError("long_day must be one of the available days")
        strength = payload.get("strength_sessions", 1)
        if not isinstance(strength, int) or not 0 <= strength <= 3:
            raise PlanInputError("strength_sessions must be 0 to 3")
        return cls(tuple(sorted(set(days))), hours, long_day, strength)


@dataclass
class Signals:
    ctl: float | None = None
    atl: float | None = None
    hrv_drop_pct: float | None = None
    resting_hr_rise: float | None = None
    reasons: list[str] = field(default_factory=list)

    @property
    def tsb(self) -> float | None:
        return None if self.ctl is None or self.atl is None else self.ctl - self.atl


def signals_from_wellness(days: dict[str, dict[str, Any]], today: date) -> Signals:
    """CTL/ATL from the latest day that has them; HRV and resting HR of the last 3 days vs 28-day baseline."""
    ordered = sorted((d, v) for d, v in (days or {}).items() if isinstance(v, dict) and d <= today.isoformat())
    signals = Signals()
    for _day, values in reversed(ordered):
        if values.get("ctl") is not None and values.get("atl") is not None:
            signals.ctl, signals.atl = float(values["ctl"]), float(values["atl"])
            break

    def series(key: str) -> list[float]:
        return [float(v[key]) for _d, v in ordered[-28:] if isinstance(v.get(key), (int, float))]

    hrv, rhr = series("hrv"), series("resting_hr")
    if len(hrv) >= 10:
        recent, base = mean(hrv[-3:]), mean(hrv[:-3])
        signals.hrv_drop_pct = round((base - recent) / base * 100, 1) if base else None
    if len(rhr) >= 10:
        signals.resting_hr_rise = round(mean(rhr[-3:]) - mean(rhr[:-3]), 1)
    return signals


def readiness(signals: Signals, fatigue_reported: bool = False) -> tuple[str, list[str]]:
    """normal / controlled / recovery, with the reasons in Spanish."""
    reasons = []
    level = "normal"
    if fatigue_reported:
        level, reasons = "recovery", ["indicas cansancio"]
    tsb = signals.tsb
    if tsb is not None and tsb < -30:
        level = "recovery"
        reasons.append(f"forma (TSB) muy negativa: {tsb:.0f}")
    elif tsb is not None and tsb < -20 and level == "normal":
        level = "controlled"
        reasons.append(f"forma (TSB) negativa: {tsb:.0f}")
    if signals.hrv_drop_pct is not None and signals.hrv_drop_pct >= 15:
        level = "recovery"
        reasons.append(f"VFC {signals.hrv_drop_pct:.0f} % por debajo de tu media")
    elif signals.hrv_drop_pct is not None and signals.hrv_drop_pct >= 8 and level == "normal":
        level = "controlled"
        reasons.append(f"VFC {signals.hrv_drop_pct:.0f} % por debajo de tu media")
    if signals.resting_hr_rise is not None and signals.resting_hr_rise >= 5 and level == "normal":
        level = "controlled"
        reasons.append(f"pulso en reposo {signals.resting_hr_rise:.0f} lpm por encima de lo habitual")
    return level, reasons


def _week_start(day: date) -> date:
    return day - timedelta(days=day.weekday())


def _goal_dates(goals: list[dict[str, Any]], today: date) -> list[dict[str, Any]]:
    out = []
    for goal in goals or []:
        event = (goal or {}).get("event") or {}
        try:
            when = date.fromisoformat(str(event.get("start_date"))[:10])
        except ValueError:
            continue
        if when >= today and goal.get("status", "active") == "active":
            out.append({"id": goal.get("id"), "name": event.get("name") or "Objetivo", "date": when,
                        "priority": goal.get("priority") or "A", "sports": event.get("sports") or ["other"]})
    return sorted(out, key=lambda g: g["date"])


def main_sport(goals: list[dict[str, Any]]) -> str:
    """bike / run / mixed, from the first A goal (or the first goal)."""
    if not goals:
        return "mixed"
    first = next((g for g in goals if g["priority"] == "A"), goals[0])
    sports = set(first["sports"])
    if sports & BIKE_SPORTS and not sports & RUN_SPORTS:
        return "bike"
    if sports & RUN_SPORTS and not sports & BIKE_SPORTS:
        return "run"
    return "mixed"


def phase_for(weeks_out: int, horizon_weeks: int) -> str:
    if weeks_out <= 0:
        return "race"
    taper = 2 if horizon_weeks >= 12 else 1
    if weeks_out <= taper:
        return "taper"
    if weeks_out <= taper + 4:
        return "specific"
    if weeks_out <= taper + 10:
        return "build"
    return "base"


def macro_plan(goals: list[dict[str, Any]], today: date, start_load: float, max_weeks: int = 26) -> list[dict[str, Any]]:
    """One row per week from this week to the last goal: phase, weekly load target and the goal it serves."""
    goals = _goal_dates(goals, today)
    if not goals:
        raise PlanInputError("no active future goals")
    a_goals = [g for g in goals if g["priority"] == "A"] or [goals[-1]]
    first_week = _week_start(today)
    last_week = _week_start(goals[-1]["date"])
    weeks = []
    load = max(start_load, 150.0)
    peak = load
    build_count = 0
    week = first_week
    previous_race_week: date | None = None
    while week <= last_week and len(weeks) < max_weeks:
        target = next((g for g in a_goals if _week_start(g["date"]) >= week), a_goals[-1])
        block_start = previous_race_week or first_week
        horizon = max(1, (_week_start(target["date"]) - block_start).days // 7)
        weeks_out = (_week_start(target["date"]) - week).days // 7
        phase = phase_for(weeks_out, horizon)
        in_week = [g for g in goals if _week_start(g["date"]) == week]
        minor = [g for g in in_week if g is not target and g["priority"] in {"B", "C"}]
        if previous_race_week and (week - previous_race_week).days == 7 and phase != "race":
            phase = "recovery"
        elif phase in {"base", "build"}:
            build_count += 1
            if build_count % 4 == 0:
                phase = "recovery"
        if phase in {"base", "build"}:
            load = min(load * (1 + MAX_WEEKLY_RAMP), load + MAX_CTL_RAMP_TSS)
            peak = max(peak, load)
            weekly = load
        elif phase == "specific":
            weekly = peak = max(peak, load)
        elif phase == "recovery":
            weekly = load * 0.65
        elif phase == "taper":
            weekly = peak * (0.75 if weeks_out >= 2 else 0.6)
        else:  # race week
            weekly = peak * 0.45
        if minor and phase not in {"race", "taper"}:
            weekly *= 0.85 if any(g["priority"] == "B" for g in minor) else 0.95
        if phase == "race":
            previous_race_week = week
        weeks.append({
            "week_start": week.isoformat(), "phase": phase, "label": PHASE_LABELS[phase],
            "target_load": round(weekly), "goal": target["name"], "goal_date": target["date"].isoformat(),
            "weeks_to_goal": max(weeks_out, 0),
            "events": [{"name": g["name"], "date": g["date"].isoformat(), "priority": g["priority"]} for g in in_week],
        })
        week += timedelta(days=7)
    return weeks


def _power(ftp: float | None, low: float, high: float) -> str | None:
    if not ftp:
        return None
    return f"{round(ftp * low)}–{round(ftp * high)} W"


def _session(day: date, sport: str, kind: str, title: str, description: str, minutes: int, intensity: str,
             tss_if: float, *, optional: bool = False, power: str | None = None) -> dict[str, Any]:
    session = {
        "date": day.isoformat(), "sport": sport, "session_type": kind, "title": title,
        "description": description + (f" Potencia objetivo: {power}." if power else ""),
        "duration_min": minutes, "intensity": intensity, "optional": optional, "status": "planned",
        "estimated_load": round(minutes / 60 * tss_if * tss_if * 100),
    }
    return session


def week_sessions(week: dict[str, Any], start: date, sport: str, availability: Availability,
                  ftp: float | None, level: str, goals: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Sessions for 7 days from ``start``, sized to the week's load target."""
    phase = week["phase"]
    target_load = week["target_load"] * (0.7 if level == "recovery" else 0.85 if level == "controlled" else 1.0)
    hours = availability.weekly_hours or max(4.0, min(14.0, target_load / 55))
    primary = {"bike": "cycling", "run": "running"}.get(sport, "cycling")
    secondary = "running" if primary == "cycling" else "cycling"
    days = [start + timedelta(days=i) for i in range(7)]
    train_days = [d for d in days if d.weekday() in availability.days]
    events = {date.fromisoformat(e["date"]): e for e in week.get("events", [])}
    long_day = next((d for d in train_days if d.weekday() == availability.long_day), train_days[-1])
    quality_allowed = level == "normal" and phase not in {"recovery", "race"}
    quality_count = {"base": 1, "build": 2, "specific": 2, "taper": 1}.get(phase, 0) if quality_allowed else 0
    if level == "controlled" and phase in {"build", "specific"}:
        quality_count = 1

    long_minutes = round(min(hours * 60 * 0.35, {"base": 180, "build": 210, "specific": 240}.get(phase, 120)))
    quality_minutes = 75 if phase != "taper" else 60
    others = [d for d in train_days if d != long_day and d not in events]
    quality_days = [d for d in others if (d - start).days not in {0}][:quality_count] if quality_count else []
    quality_days = quality_days[::2] + quality_days[1::2]
    sessions: list[dict[str, Any]] = []
    used_minutes = 0
    for day in days:
        if day in events:
            event = events[day]
            sessions.append(_session(day, primary, "race", event["name"],
                                     f"Carrera objetivo {event['priority']}. Calienta 15–20 min y sal a tu ritmo planificado.",
                                     180 if event["priority"] == "A" else 120, "race", 0.85))
            continue
        if day + timedelta(days=1) in events and day in train_days:
            sessions.append(_session(day, primary, "openers", "Activación pre-carrera",
                                     "Rodaje suave con 3 aceleraciones de 1 min a ritmo de carrera.", 45, "easy", 0.6,
                                     power=_power(ftp, 0.55, 0.7)))
            continue
        if day not in train_days:
            continue
        if day == long_day and not (phase == "race"):
            title = "Fondo largo" if phase != "specific" else "Fondo específico"
            desc = ("Fondo continuo en zona 2." if phase in {"base", "recovery", "taper"} else
                    "Fondo con 2–3 bloques de 20 min a ritmo de carrera (tempo) dentro de zona 2.")
            power = _power(ftp, 0.6, 0.75) if phase in {"base", "recovery", "taper"} else _power(ftp, 0.8, 0.88)
            minutes = long_minutes if phase not in {"recovery", "taper"} else round(long_minutes * 0.65)
            sessions.append(_session(day, primary, "long", title, desc, minutes, "moderate", 0.72, power=power))
            used_minutes += minutes
            continue
        if day in quality_days:
            if phase == "base":
                spec = ("Tempo", "3×12 min en zona 3 (tempo), 5 min suaves entre bloques.", _power(ftp, 0.76, 0.87), 0.78)
            elif phase == "build" and quality_days.index(day) == 0:
                spec = ("Umbral", "3×12 min a umbral (sweet spot alto), 5 min suaves entre bloques.", _power(ftp, 0.9, 1.0), 0.85)
            elif phase == "build":
                spec = ("VO2máx", "5×4 min fuertes, 4 min suaves entre series.", _power(ftp, 1.06, 1.18), 0.86)
            elif phase == "specific":
                spec = ("Específico de carrera", "4×10 min a ritmo de carrera con cambios de ritmo de 30 s.",
                        _power(ftp, 0.88, 0.95), 0.84)
            else:
                spec = ("Recordatorio de intensidad", "3×5 min a umbral, 5 min suaves entre series.", _power(ftp, 0.9, 1.0), 0.75)
            sessions.append(_session(day, primary, "quality", spec[0], spec[1], quality_minutes, "hard", spec[3], power=spec[2]))
            used_minutes += quality_minutes
            continue
        easy_sport = secondary if sport == "mixed" and len(sessions) % 2 else primary
        sessions.append(_session(day, easy_sport, "easy", "Rodaje suave",
                                 "Zona 1–2, conversacional. Cadencia ágil.", 60 if phase != "recovery" else 45,
                                 "easy", 0.62, power=_power(ftp, 0.55, 0.7) if easy_sport == "cycling" else None))
        used_minutes += sessions[-1]["duration_min"]

    # Fill remaining hours on easy days, never on quality or long days, max 120 min per easy session.
    budget = hours * 60 - used_minutes
    for session in sessions:
        if budget <= 0:
            break
        if session["session_type"] == "easy":
            extra = min(budget, 120 - session["duration_min"])
            if extra > 0:
                session["duration_min"] += round(extra)
                session["estimated_load"] = round(session["duration_min"] / 60 * 0.62 * 0.62 * 100)
                budget -= extra

    if availability.strength_sessions and phase in {"base", "build", "recovery"} and level != "recovery":
        strength_days = [d for d in train_days if d not in quality_days and d != long_day and d not in events]
        for day in strength_days[:availability.strength_sessions]:
            sessions.append(_session(day, "strength", "strength", "Fuerza",
                                     "Fuerza general: sentadilla, peso muerto rumano, zancadas y core. 3 series.",
                                     40, "moderate", 0.5, optional=True))
    for sequence, session in enumerate(sorted(sessions, key=lambda s: (s["date"], s["sport"] == "strength"))):
        session["sequence"] = sequence
        session["plan_day"] = (date.fromisoformat(session["date"]) - start).days
    return sorted(sessions, key=lambda s: s["sequence"])


def build_goal_plan(goals: list[dict[str, Any]], *, today: date, wellness_days: dict[str, dict[str, Any]],
                    availability: Availability | None = None, ftp: float | None = None,
                    fatigue_reported: bool = False, owner_id: str = "web") -> dict[str, Any]:
    """Full plan document ready for store.save_training_plan, plus the macro and the reasons."""
    availability = availability or Availability()
    active = _goal_dates(goals, today)
    if not active:
        raise PlanInputError("no active future goals")
    signals = signals_from_wellness(wellness_days, today)
    start_load = (signals.ctl or 30.0) * 7
    macro = macro_plan(goals, today, start_load)
    level, reasons = readiness(signals, fatigue_reported)
    sport = main_sport(active)
    sessions = week_sessions(macro[0], today, sport, availability, ftp, level, active)
    end = today + timedelta(days=6)
    phases = []
    for week in macro:
        start = date.fromisoformat(week["week_start"])
        if phases and phases[-1]["name"] == week["label"]:
            phases[-1]["end_date"] = (start + timedelta(days=6)).isoformat()
        else:
            phases.append({"name": week["label"], "start_date": start.isoformat(),
                           "end_date": (start + timedelta(days=6)).isoformat()})
    first = next((g for g in active if g["priority"] == "A"), active[0])
    return {
        "owner_id": str(owner_id),
        "start_date": today.isoformat(),
        "end_date": end.isoformat(),
        "objective": f"{first['name']} ({first['date'].strftime('%d/%m/%Y')})",
        "mode": {"normal": "normal", "controlled": "controlada", "recovery": "descarga"}[level],
        "phases": phases,
        "sessions": sessions,
        "goal_plan": {
            "macro": macro,
            "readiness": level,
            "reasons": reasons,
            "ctl": signals.ctl, "atl": signals.atl, "tsb": signals.tsb,
            "main_sport": sport,
            "week_load_target": macro[0]["target_load"],
            "week_load_planned": sum(s["estimated_load"] for s in sessions),
            "ftp": ftp,
        },
    }


ADJUST_REASONS = {"fatigue", "missed_session", "availability", "poor_sleep"}


def adjustment_proposal(active_plan: dict[str, Any] | None, new_plan: dict[str, Any], *, reason: str,
                        today: date) -> dict[str, Any]:
    """Compare the active plan's remaining sessions with a recomputed week. Nothing is saved here."""
    if reason not in ADJUST_REASONS:
        raise PlanInputError("reason must be fatigue, missed_session, availability or poor_sleep")

    def key(session: dict[str, Any]) -> tuple:
        return (session.get("date"), session.get("sport"), session.get("session_type"),
                session.get("duration_min"))

    before = [
        {k: s.get(k) for k in ("date", "sport", "session_type", "title", "duration_min", "status")}
        for s in (active_plan or {}).get("sessions") or []
        if str(s.get("date") or "") >= today.isoformat() and s.get("status", "planned") == "planned"
    ]
    after = [{k: s.get(k) for k in ("date", "sport", "session_type", "title", "duration_min")}
             for s in new_plan["sessions"]]
    before_keys, after_keys = {key(s) for s in before}, {key(s) for s in after}
    removed = [s for s in before if key(s) not in after_keys]
    added = [s for s in after if key(s) not in before_keys]
    summary = {
        "fatigue": "Bajo la carga de los próximos días porque indicas cansancio.",
        "poor_sleep": "Bajo la intensidad hasta que se recuperen el sueño y la VFC.",
        "missed_session": "Reorganizo lo que queda de semana sin acumular la sesión perdida.",
        "availability": "Recoloco las sesiones en los días que tienes disponibles.",
    }[reason]
    return {
        "reason": reason, "summary": summary, "before": before, "after": after,
        "removed": removed, "added": added, "unchanged": len(before) - len(removed),
        "load_before": sum(int(s.get("estimated_load") or 0) for s in (active_plan or {}).get("sessions") or []
                           if str(s.get("date") or "") >= today.isoformat()),
        "load_after": new_plan["goal_plan"]["week_load_planned"],
        "readiness": new_plan["goal_plan"]["readiness"], "reasons": new_plan["goal_plan"]["reasons"],
    }
