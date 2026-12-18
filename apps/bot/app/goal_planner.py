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

from .planning import cycling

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
    secondary_sessions: int = 1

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
        secondary = payload.get("secondary_sessions", 1)
        if not isinstance(secondary, int) or not 0 <= secondary <= 4:
            raise PlanInputError("secondary_sessions must be 0 to 4")
        return cls(tuple(sorted(set(days))), hours, long_day, strength, secondary)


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


TSS_PER_HOUR = 65


def number(value: Any) -> float | None:
    """A plain number, or the ``value`` of a resolved metric such as {"value": 63, "source": "intervals"}."""
    if isinstance(value, dict):
        value = value.get("value", value.get("ftp", value.get("watts")))
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    return float(value)


def signals_from_wellness(days: dict[str, dict[str, Any]], today: date) -> Signals:
    """CTL/ATL from the latest day that has them; HRV and resting HR of the last 3 days vs 28-day baseline."""
    ordered = sorted((d, v) for d, v in (days or {}).items() if isinstance(v, dict) and d <= today.isoformat())
    signals = Signals()
    for _day, values in reversed(ordered):
        ctl, atl = number(values.get("ctl")), number(values.get("atl"))
        if ctl is not None and atl is not None:
            signals.ctl, signals.atl = ctl, atl
            break

    def series(key: str) -> list[float]:
        # Different devices measure HRV / resting HR differently: compare only values from the
        # source of the latest reading, so a change of source is not read as a change of the athlete.
        recent = [v.get(key) for _d, v in ordered[-28:] if number(v.get(key)) is not None]
        if not recent:
            return []
        source = recent[-1].get("source") if isinstance(recent[-1], dict) else None
        return [number(item) for item in recent
                if (item.get("source") if isinstance(item, dict) else None) == source]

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
                        "priority": goal.get("priority") or "A", "sports": event.get("sports") or ["other"],
                        "raw": goal})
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


def phase_for(weeks_out: int, horizon_weeks: int, *, short_taper: bool = False) -> str:
    if weeks_out <= 0:
        return "race"
    # Before the first of two close A races only the race week is lighter (keep fitness for the second).
    taper = 0 if short_taper else 2 if horizon_weeks >= 12 else 1
    if weeks_out <= taper:
        return "taper"
    if weeks_out <= taper + 4:
        return "specific"
    if weeks_out <= taper + 10:
        return "build"
    return "base"


CLOSE_RACES_WEEKS = 5


RACE_MINUTES = {"bike": 240, "run": 210, "mixed": 210}
RACE_LOAD = {"bike": 256, "run": 230, "mixed": 230}  # A race at IF ~0.8 for RACE_MINUTES
LONG_START_MIN = {"bike": 180, "run": 90, "mixed": 150}
LONG_STEP_MIN = {"bike": 15, "run": 10, "mixed": 15}


def macro_plan(goals: list[dict[str, Any]], today: date, start_load: float, max_weeks: int = 26,
               max_load: float | None = None, sport: str = "bike",
               ctx: "cycling.CyclingContext | None" = None,
               courses: dict[Any, dict[str, Any]] | None = None) -> list[dict[str, Any]]:
    """One row per week from this week to the last goal: phase, weekly load target and the goal it serves.

    Two A goals at most CLOSE_RACES_WEEKS apart are one double block: a single taper week before the
    first, an easy-then-train week after it and maintenance (not a second taper) up to the second.
    With a cycling context (Stage 6) the week before the second is a taper when there are 3 or more
    weeks between them, race loads come from each course and the long ride grows from the athlete's
    longest recent ride up to 85 % of the race duration.
    """
    courses = courses or {}
    goals = _goal_dates(goals, today)
    if not goals:
        raise PlanInputError("no active future goals")
    a_goals = [g for g in goals if g["priority"] == "A"] or [goals[-1]]
    first_week = _week_start(today)
    last_week = _week_start(goals[-1]["date"])
    weeks = []
    load = max(start_load, 150.0)
    cap = max_load if max_load else float("inf")
    load = min(load, cap)
    peak = load
    build_count = 0
    week = first_week
    previous_race_week: date | None = None
    long_weeks = 0
    while week <= last_week and len(weeks) < max_weeks:
        index = next((i for i, g in enumerate(a_goals) if _week_start(g["date"]) >= week), len(a_goals) - 1)
        target = a_goals[index]
        following = a_goals[index + 1] if index + 1 < len(a_goals) else None
        short_taper = bool(following and (_week_start(following["date"]) - _week_start(target["date"])).days
                           <= CLOSE_RACES_WEEKS * 7)
        block_start = previous_race_week or first_week
        horizon = max(1, (_week_start(target["date"]) - block_start).days // 7)
        weeks_out = (_week_start(target["date"]) - week).days // 7
        in_double = previous_race_week is not None and horizon <= CLOSE_RACES_WEEKS
        phase = phase_for(weeks_out, horizon, short_taper=short_taper)
        in_week = [g for g in goals if _week_start(g["date"]) == week]
        minor = [g for g in in_week if g is not target and g["priority"] in {"B", "C"}]
        if in_double and phase != "race":
            phase = "recovery" if (week - previous_race_week).days == 7 else "specific"
            weekly = peak * (0.75 if phase == "recovery" else 0.82)
            if ctx is not None and phase == "specific" and weeks_out == 1 and horizon >= 3:
                phase, weekly = "taper", peak * 0.7
        else:
            if previous_race_week and (week - previous_race_week).days == 7 and phase != "race":
                phase = "recovery"
            elif phase in {"base", "build"}:
                build_count += 1
                if build_count % 4 == 0:
                    phase = "recovery"
            if phase in {"base", "build"}:
                load = min(load * (1 + MAX_WEEKLY_RAMP), load + MAX_CTL_RAMP_TSS, cap)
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
            race_load = (courses.get(target["id"]) or {}).get("race_load") or RACE_LOAD.get(sport, 220)
            weekly = max(peak * 0.45, race_load + 80)
            previous_race_week = week
        if ctx is not None:
            long_cap = min(ctx.long_start_min + cycling.LONG_STEP_MIN * long_weeks, ctx.long_ceiling_min)
            if phase in {"build", "specific"}:
                long_weeks += 1
        else:
            long_cap = LONG_START_MIN.get(sport, 150) + LONG_STEP_MIN.get(sport, 15) * len(weeks)
        weeks.append({
            "week_start": week.isoformat(), "phase": phase, "label": PHASE_LABELS[phase],
            "long_cap_min": long_cap,
            "target_load": round(weekly), "goal": target["name"], "goal_date": target["date"].isoformat(),
            "weeks_to_goal": max(weeks_out, 0),
            "events": [{"name": g["name"], "date": g["date"].isoformat(), "priority": g["priority"],
                        **({"race_minutes": courses[g["id"]]["race_minutes"]}
                           if (courses.get(g["id"]) or {}).get("race_minutes") else {})} for g in in_week],
        })
        week += timedelta(days=7)
    if ctx is not None:
        for index, row in enumerate(weeks):
            row["rehearsal"] = cycling.week_has_rehearsal(weeks, index)
    return weeks


def _power(ftp: float | None, low: float, high: float) -> str | None:
    if not ftp:
        return None
    return f"{round(ftp * low)}–{round(ftp * high)} W"


def _session(day: date, sport: str, kind: str, title: str, description: str, minutes: int, intensity: str,
             tss_if: float, *, optional: bool = False, power: str | None = None,
             target: str | None = None) -> dict[str, Any]:
    session = {
        "date": day.isoformat(), "sport": sport, "session_type": kind, "title": title,
        "description": description + (f" Potencia objetivo: {power}." if power else "")
        + (f" {target}" if target else ""),
        "duration_min": minutes, "intensity": intensity, "optional": optional, "status": "planned",
        "estimated_load": round(minutes / 60 * tss_if * tss_if * 100),
    }
    return session


LONG_CAP_MIN = {"bike": {"base": 210, "build": 240, "specific": 285},
                "run": {"base": 120, "build": 140, "specific": 160}}


def _spaced_quality_days(candidates: list[date], long_day: date | None, count: int, long_is_hard: bool) -> list[date]:
    """Pick quality days at least 2 days from each other and from a hard long day."""
    chosen: list[date] = []
    hard = [long_day] if long_day and long_is_hard else []
    for day in sorted(candidates):
        if len(chosen) >= count:
            break
        if all(abs((day - other).days) >= 2 for other in chosen + hard):
            chosen.append(day)
    return chosen


def week_sessions(week: dict[str, Any], start: date, sport: str, availability: Availability,
                  ftp: float | None, level: str, goals: list[dict[str, Any]], *,
                  trained_today: bool = False, load_already_done: float = 0.0,
                  ctx: "cycling.CyclingContext | None" = None) -> list[dict[str, Any]]:
    """Sessions for 7 days from ``start``, sized to the week's load target.

    ``trained_today`` leaves today free; ``load_already_done`` (this week's completed load) is
    discounted from the target. Strength counts inside ``weekly_hours``. With a cycling context the
    targets follow its mode (power, heart rate or feel) and the sessions follow the course terrain.
    """
    phase = week["phase"]
    factor = 0.7 if level == "recovery" else 0.85 if level == "controlled" else 1.0
    target_load = max(0.0, week["target_load"] * factor - load_already_done)
    hours = availability.weekly_hours or max(4.0, min(14.0, target_load / 55))
    primary = {"bike": "cycling", "run": "running"}.get(sport, "cycling")
    secondary = "running" if primary == "cycling" else "cycling"
    kind = "run" if primary == "running" else "bike"
    days = [start + timedelta(days=i) for i in range(7)]
    train_days = [d for d in days if d.weekday() in availability.days and not (trained_today and d == start)]
    if not train_days:
        return []

    def bike_target(zone: str, low: float, high: float, short: bool = False) -> dict[str, Any]:
        if ctx is not None:
            return {"target": ctx.target(zone, low, high, short=short)}
        return {"power": _power(ftp, low, high)}

    events = {date.fromisoformat(e["date"]): e for e in week.get("events", [])}
    long_day = next((d for d in train_days if d.weekday() == availability.long_day), train_days[-1])
    hard_long = phase in {"build", "specific"} and level == "normal"
    quality_allowed = level != "recovery" and phase not in {"recovery", "race"}
    quality_count = {"base": 1, "build": 2, "specific": 2, "taper": 1}.get(phase, 0) if quality_allowed else 0
    if level == "controlled":
        quality_count = min(quality_count, 1)
    pre_race = {d - timedelta(days=1) for d in events}
    blocked = set(events) | pre_race
    if ctx is not None:
        # No quality in the 4 days before an A race.
        blocked |= {d - timedelta(days=i) for d, e in events.items() if e.get("priority") == "A" for i in range(1, 5)}
    candidates = [d for d in train_days if d != long_day and d not in blocked]
    quality_days = _spaced_quality_days(candidates, long_day, quality_count, hard_long)
    test_day = None
    if ctx is not None and ctx.test_due and ctx.mode == "power" and phase in {"base", "build"} and quality_days:
        test_day = quality_days[0]

    strength_minutes = 40
    strength_days: list[date] = []
    if availability.strength_sessions and phase in {"base", "build", "recovery"} and level != "recovery":
        free = [d for d in train_days if d not in quality_days and d != long_day and d not in events]
        strength_days = free[:availability.strength_sessions]
    budget_min = hours * 60 - strength_minutes * len(strength_days)
    long_cap = min(LONG_CAP_MIN[kind].get(phase, 120 if kind == "bike" else 90), week.get("long_cap_min") or 10_000)
    if ctx is not None:
        long_cap = week.get("long_cap_min") or ctx.long_ceiling_min
    long_share = cycling.LONG_SHARE if ctx is not None else 0.4
    long_minutes = round(min(budget_min * long_share, long_cap))
    quality_minutes = 75 if phase != "taper" else 60
    secondary_left = availability.secondary_sessions if sport != "mixed" else 0
    terrain = ctx.terrain if ctx is not None else "flat"
    gravel_easy_left = 1 if ctx is not None and ctx.kind == "gravel" and phase in {"build", "specific"} else 0
    sessions: list[dict[str, Any]] = []
    for day in days:
        if day in events:
            event = events[day]
            race_minutes = RACE_MINUTES.get(sport, 210) if event["priority"] == "A" else 150
            if ctx is not None and event.get("race_minutes"):
                race_minutes = event["race_minutes"]
            sessions.append(_session(day, primary, "race", event["name"],
                                     f"Carrera objetivo {event['priority']}. Calienta 15–20 min y sal a tu ritmo planificado.",
                                     race_minutes, "race", 0.8 if ctx is None else cycling.RACE_IF))
            continue
        if day not in train_days:
            continue
        if day in pre_race:
            sessions.append(_session(day, primary, "openers", "Activación pre-carrera",
                                     "Rodaje suave con 3 aceleraciones de 1 min a ritmo de carrera.", 45, "easy", 0.6,
                                     **(bike_target("easy", 0.55, 0.7) if primary == "cycling" else {})))
            continue
        if day == long_day:
            minutes = long_minutes if phase not in {"recovery", "taper"} and level == "normal" else round(long_minutes * 0.65)
            if hard_long:
                title = "Fondo específico" if phase == "specific" else "Fondo largo con tempo"
                desc = "Fondo en zona 2 con 2–3 bloques de 20 min en tempo (zona 3)."
                if ctx is not None and phase == "specific" and (ctx.course.get("race_minutes") or 0) > 300:
                    desc = "Fondo en zona 2 y, en la última hora, 30–40 min a 80–85 % del FTP (ritmo de final de carrera)."
                elif ctx is not None and terrain != "flat":
                    desc = "Fondo en zona 2 con 2–3 bloques de 20 min en tempo (zona 3), en subida."
                target = bike_target("tempo", 0.76, 0.87) if primary == "cycling" else {}
            else:
                title, desc = "Fondo largo", "Fondo continuo en zona 2, sin bloques de intensidad."
                target = bike_target("endurance", 0.6, 0.75) if primary == "cycling" else {}
            if ctx is not None and primary == "cycling":
                rehearsal = bool(week.get("rehearsal"))
                elevation = ctx.long_elevation(minutes, rehearsal)
                if elevation:
                    desc += f" Busca un recorrido con unos {elevation:,} m de desnivel.".replace(",", ".")
                if rehearsal:
                    title = "Ensayo de carrera"
                    desc += " Ensayo de carrera: mismo material, comida y ritmo que el día de la prueba."
                if minutes > 150:
                    desc += " Toma 60–90 g de hidratos por hora, como en carrera."
            sessions.append(_session(day, primary, "long", title, desc, minutes, "moderate",
                                     0.72 if hard_long else 0.65, **target))
            continue
        if day in quality_days:
            if day == test_day:
                title, desc = cycling.ftp_test_session()
                sessions.append(_session(day, primary, "ftp_test", title, desc, 70, "hard", 0.8))
                continue
            limited = ctx is not None and ctx.limited_history
            if phase == "base" or (limited and phase == "build" and quality_days.index(day) > 0):
                spec = ("Tempo", "3×12 min en zona 3 (tempo, 76–87 % FTP), 5 min suaves entre bloques.", 0.76, 0.87, 0.78, "tempo")
                if terrain != "flat":
                    spec = ("Tempo en subida", "3×12 min en zona 3 (tempo), en subida si puedes, 5 min suaves entre bloques.",
                            0.76, 0.87, 0.78, "tempo")
            elif phase == "build" and quality_days.index(day) == 0:
                spec = ("Umbral", "3×12 min a umbral (90–100 % FTP), 5 min suaves entre bloques.", 0.9, 1.0, 0.85, "threshold")
                if terrain == "mountain":
                    spec = ("Umbral en subida", "3×12 min a umbral en subidas de 10–15 min, bajando suave entre series.",
                            0.9, 1.0, 0.85, "threshold")
                elif terrain == "rolling":
                    spec = ("Umbral", "3×12 min a umbral, en subidas de 8–12 min si las tienes, 5 min suaves entre bloques.",
                            0.9, 1.0, 0.85, "threshold")
            elif phase == "build":
                spec = ("VO2máx", "5×4 min fuertes (106–118 % FTP), 4 min suaves entre series.", 1.06, 1.18, 0.86, "vo2")
            elif phase == "specific":
                spec = ("Específico de carrera", "4×10 min a ritmo de carrera (sweet spot, 88–94 % FTP) con cambios de 30 s.",
                        0.88, 0.94, 0.84, "sweetspot")
                if terrain == "mountain":
                    spec = ("Específico en subida", "3×20 min en subida a sweet spot (88–94 % FTP), bajando suave entre series.",
                            0.88, 0.94, 0.84, "sweetspot")
                if ctx is not None and ctx.kind == "gravel":
                    spec = (spec[0], spec[1].rstrip(".") + ", con cambios de ritmo de 30 s al 120 % (repechos y salidas de curva).",
                            *spec[2:])
            else:
                spec = ("Recordatorio de intensidad", "3×5 min a umbral (90–100 % FTP), 5 min suaves entre series.", 0.9, 1.0, 0.75, "threshold")
            short = spec[5] == "vo2" or (spec[5] == "threshold" and phase == "taper")
            sessions.append(_session(day, primary, "quality", spec[0], spec[1], quality_minutes, "hard", spec[4],
                                     **(bike_target(spec[5], spec[2], spec[3], short) if primary == "cycling" else {})))
            continue
        easy_sport = primary
        if secondary_left and phase not in {"taper"}:
            easy_sport, secondary_left = secondary, secondary_left - 1
        minutes = 45 if easy_sport != primary else (60 if phase != "recovery" else 45)
        description = "Zona 1–2, conversacional."
        if easy_sport == "cycling" and gravel_easy_left:
            description, gravel_easy_left = "Zona 1–2, conversacional, por pista para practicar técnica de gravel.", 0
        sessions.append(_session(day, easy_sport, "easy",
                                 "Rodaje suave" if easy_sport == "cycling" else "Carrera suave",
                                 description, minutes, "easy", 0.62,
                                 **(bike_target("easy", 0.55, 0.7) if easy_sport == "cycling" else {})))

    used = sum(s["duration_min"] for s in sessions if s["session_type"] != "race")
    budget = budget_min - used
    for session in sessions:
        if budget <= 0:
            break
        if session["session_type"] == "easy" and session["sport"] == primary:
            extra = min(budget, 120 - session["duration_min"])
            if extra > 0:
                session["duration_min"] += round(extra)
                session["estimated_load"] = round(session["duration_min"] / 60 * 0.62 * 0.62 * 100)
                budget -= extra
    for day in strength_days:
        sessions.append(_session(day, "strength", "strength", "Fuerza",
                                 "Fuerza general: sentadilla, peso muerto rumano, zancadas y core. 3 series.",
                                 strength_minutes, "moderate", 0.5, optional=True))
    if ctx is not None:
        for session in sessions:
            if session["sport"] == "cycling":
                session["description"] = ctx.without_power(session["description"])
    ordered = sorted(sessions, key=lambda s: (s["date"], s["sport"] == "strength"))
    for sequence, session in enumerate(ordered):
        session["sequence"] = sequence
        session["plan_day"] = (date.fromisoformat(session["date"]) - start).days
    return ordered


def _round1(value: float | None) -> float | None:
    return None if value is None else round(value, 1)


def build_goal_plan(goals: list[dict[str, Any]], *, today: date, wellness_days: dict[str, dict[str, Any]],
                    availability: Availability | None = None, ftp: float | None = None,
                    fatigue_reported: bool = False, owner_id: str = "web",
                    done_activities: list[dict[str, Any]] | None = None,
                    profile: dict[str, Any] | None = None, history: list[dict[str, Any]] | None = None,
                    intensity_mode: str | None = None) -> dict[str, Any]:
    """Full plan document ready for store.save_training_plan, plus the macro and the reasons.

    ``ftp`` is the FTP the athlete asked for when creating the plan; without it the profile is used
    (for cycling goals, checked against the recent evidence in ``history``, see planning.cycling).
    ``history`` is the last 8 weeks of activities; ``intensity_mode`` is power, hr or rpe.
    """
    availability = availability or Availability()
    active = _goal_dates(goals, today)
    if not active:
        raise PlanInputError("no active future goals")
    if intensity_mode is not None and intensity_mode not in cycling.MODES:
        raise PlanInputError("intensity_mode must be power, hr or rpe")
    signals = signals_from_wellness(wellness_days, today)
    # Start from the lower of chronic and acute load (what the athlete is really doing now) and
    # never plan weeks above ~CTL+20 (≈ +3 CTL/week for 6 weeks).
    levels = [v for v in (signals.ctl, signals.atl) if v is not None]
    start_load = (min(levels) if levels else 30.0) * 7
    max_load = ((signals.ctl or 30.0) + 20) * 7
    warnings: list[str] = []
    if availability.weekly_hours:
        # Training time limits the load: ~TSS_PER_HOUR per hour of endurance work, strength excluded.
        endurance_hours = max(availability.weekly_hours - availability.strength_sessions * 40 / 60,
                              availability.weekly_hours * 0.5)
        hours_cap = endurance_hours * TSS_PER_HOUR
        max_load = min(max_load, hours_cap)
        if hours_cap < start_load * 0.8:
            warnings.append(
                f"Con {availability.weekly_hours:g} h por semana la carga máxima ronda {hours_cap:.0f} TSS, "
                f"y ahora entrenas unos {start_load:.0f} TSS por semana: el plan te hará perder forma. "
                f"Para mantenerla necesitarías unas {start_load / TSS_PER_HOUR:.0f} h.")
    sport = main_sport(active)
    ctx: cycling.CyclingContext | None = None
    courses: dict[Any, dict[str, Any]] = {}
    if sport == "bike":
        first_goal = next((g for g in active if g["priority"] == "A"), active[0])
        try:
            for goal in active:
                if set(goal["sports"]) & BIKE_SPORTS:
                    courses[goal["id"]] = cycling.course_profile(goal["raw"])
            ctx = cycling.context(first_goal["raw"], today=today, profile=profile, activities=history,
                                  requested_ftp=ftp, requested_mode=intensity_mode,
                                  weekly_hours=availability.weekly_hours)
        except cycling.UnsupportedRace as exc:
            raise PlanInputError(str(exc)) from exc
        for goal_id, course in courses.items():
            if goal_id != first_goal["id"]:
                ctx.warnings.extend(course["warnings"])
        warnings.extend(ctx.warnings)
        if (_week_start(first_goal["date"]) - _week_start(today)).days < 21:
            warnings.append("Faltan menos de 3 semanas: no da tiempo a construir forma; el plan solo mantiene y afina.")
        ftp = ctx.ftp
    elif ftp is None:
        ftp = number((profile or {}).get("ftp"))
    macro = macro_plan(goals, today, start_load, max_load=max_load, sport=sport, ctx=ctx, courses=courses)
    level, reasons = readiness(signals, fatigue_reported)
    week_start = _week_start(today)
    done = [a for a in done_activities or [] if isinstance(a, dict)]
    trained_today = any(str(a.get("date")) == today.isoformat() for a in done)
    load_done = sum(number(a.get("training_load")) or 0.0 for a in done
                    if week_start.isoformat() <= str(a.get("date")) <= today.isoformat())
    # The 7-day window spans the rest of this week (minus what is already done) and the start of next week.
    days_this_week = 7 - today.weekday()
    window = dict(macro[0])
    window_target = max(0.0, macro[0]["target_load"] - load_done)
    if len(macro) > 1 and days_this_week < 7:
        window_target += macro[1]["target_load"] * (7 - days_this_week) / 7
        window["events"] = macro[0]["events"] + macro[1]["events"]
    window["target_load"] = round(window_target)
    sessions = week_sessions(window, today, sport, availability, ftp, level, active, trained_today=trained_today,
                             ctx=ctx)
    if ctx is not None:
        a_dates = [g["date"] for g in active if g["priority"] == "A"]
        warnings.extend(f"Revisión del plan: {problem}." for problem in
                        cycling.validate(sessions, ctx, weekly_hours=availability.weekly_hours, a_goal_dates=a_dates))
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
            "ctl": _round1(signals.ctl), "atl": _round1(signals.atl), "tsb": _round1(signals.tsb),
            "load_done_this_week": round(load_done), "trained_today": trained_today,
            "phases_note": "El ajuste cambia la semana en curso; las fases hasta tus objetivos se mantienen.",
            "main_sport": sport,
            "week_load_target": window["target_load"],
            "week_load_planned": sum(s["estimated_load"] for s in sessions),
            "ftp": ftp,
            "warnings": warnings,
            **({"cycling": cycling.summary(ctx)} if ctx is not None else {}),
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
