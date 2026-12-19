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

from .planning import cycling, running
from .planning import strength as strength_rules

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


def phase_for(weeks_out: int, horizon_weeks: int, *, short_taper: bool = False,
              taper_weeks: int | None = None) -> str:
    if weeks_out <= 0:
        return "race"
    # Before the first of two close A races only the race week is lighter (keep fitness for the second).
    taper = 0 if short_taper else taper_weeks if taper_weeks is not None else 2 if horizon_weeks >= 12 else 1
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
               courses: dict[Any, dict[str, Any]] | None = None,
               rctx: "running.RunningContext | None" = None) -> list[dict[str, Any]]:
    """One row per week from this week to the last goal: phase, weekly load target and the goal it serves.

    Two A goals at most CLOSE_RACES_WEEKS apart are one double block: a single taper week before the
    first, an easy-then-train week after it and maintenance (not a second taper) up to the second.
    With a cycling context (Stage 6) the week before the second is a taper when there are 3 or more
    weeks between them, race loads come from each course and the long ride grows from the athlete's
    longest recent ride up to 85 % of the race duration. With a running context (Stage 5) the taper,
    race week and long run follow the race distance.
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
        index = next((i for i, g in enumerate(a_goals) if _week_start(g["date"]) >= week), None)
        if index is not None:
            target = a_goals[index]
            following = a_goals[index + 1] if index + 1 < len(a_goals) else None
        else:
            # After the last A goal, the remaining B/C goals set the phases (not an endless race week).
            target = next(g for g in goals if _week_start(g["date"]) >= week)
            following = None
        short_taper = bool(following and (_week_start(following["date"]) - _week_start(target["date"])).days
                           <= CLOSE_RACES_WEEKS * 7)
        block_start = previous_race_week or first_week
        horizon = max(1, (_week_start(target["date"]) - block_start).days // 7)
        weeks_out = (_week_start(target["date"]) - week).days // 7
        in_double = previous_race_week is not None and horizon <= CLOSE_RACES_WEEKS
        # A C goal is trained through: no taper weeks before it (Carlos, 2026-12-19).
        c_target = target["priority"] == "C"
        phase = phase_for(weeks_out, horizon, short_taper=short_taper or c_target,
                          taper_weeks=0 if c_target else running.taper_weeks(rctx, horizon) if rctx is not None else None)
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
                if rctx is not None:
                    weekly = peak * running.taper_factor(rctx, weeks_out, horizon)
                else:
                    weekly = peak * (0.75 if weeks_out >= 2 else 0.6)
            else:  # race week
                weekly = peak * (running.RACE_WEEK[rctx.category] if rctx is not None else 0.45)
        if minor and phase not in {"race", "taper"}:
            weekly *= 0.85 if any(g["priority"] == "B" for g in minor) else 0.95
        if phase == "race":
            race_load = (courses.get(target["id"]) or {}).get("race_load") or RACE_LOAD.get(sport, 220)
            race_share = running.RACE_WEEK[rctx.category] if rctx is not None else 0.45
            weekly = max(peak * race_share, race_load + 80)
            if c_target:
                weekly = max(weekly, peak * 0.9)  # no taper for a C goal: almost a normal week around the race
            previous_race_week = week
        if ctx is not None:
            long_cap = min(ctx.long_start_min + cycling.LONG_STEP_MIN * long_weeks, ctx.long_ceiling_min)
            if phase in {"build", "specific"}:
                long_weeks += 1
        elif rctx is not None:
            long_cap = min(rctx.long_start_min + running.LONG_STEP_MIN * long_weeks, rctx.long_ceiling_min)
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
    if rctx is not None and rctx.category == "marathon":
        running.mark_marathon_blocks(weeks)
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
                  ctx: "cycling.CyclingContext | None" = None,
                  run_ctx: "running.RunningContext | None" = None,
                  sctx: "strength_rules.StrengthContext | None" = None,
                  goal_days: list[dict[str, Any]] | None = None) -> list[dict[str, Any]]:
    """Sessions for 7 days from ``start``, sized to the week's load target.

    ``trained_today`` leaves today free; ``load_already_done`` (this week's completed load) is
    discounted from the target. Strength counts inside ``weekly_hours``. With a cycling context the
    targets follow its mode (power, heart rate or feel) and the sessions follow the course terrain.
    ``run_ctx`` gives the secondary runs of a bike plan their pace and placement (Stage 5, spec 10).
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
    strength_sessions: list[dict[str, Any]] = []
    if sctx is not None:
        # Stage 7: strength by goal (planning.strength), placed around the quality days and the long ride.
        strength_sessions = strength_rules.plan_week(
            sctx, phase=phase, level=level, level_reasons=sctx.level_reasons,
            setting=availability.strength_sessions, weeks_to_goal=week.get("weeks_to_goal"), train_days=train_days,
            quality_days=quality_days, long_day=long_day, events=events, goals=goal_days or [], week_sessions=[])
    elif availability.strength_sessions and phase in {"base", "build", "recovery"} and level != "recovery":
        free = [d for d in train_days if d not in quality_days and d != long_day and d not in events]
        strength_days = free[:availability.strength_sessions]
    budget_min = hours * 60 - strength_minutes * len(strength_days) - sum(s["duration_min"] for s in strength_sessions)
    long_cap = min(LONG_CAP_MIN[kind].get(phase, 120 if kind == "bike" else 90), week.get("long_cap_min") or 10_000)
    if ctx is not None:
        long_cap = week.get("long_cap_min") or ctx.long_ceiling_min
    long_share = cycling.LONG_SHARE if ctx is not None else 0.4
    long_minutes = round(min(budget_min * long_share, long_cap))
    quality_minutes = 75 if phase != "taper" else 60
    secondary_left = availability.secondary_sessions if sport != "mixed" else 0
    terrain = ctx.terrain if ctx is not None else "flat"
    gravel_easy_left = 1 if ctx is not None and ctx.kind == "gravel" and phase in {"build", "specific"} else 0
    secondary_runs = run_ctx is not None and secondary == "running"
    if secondary_runs:
        if run_ctx.pain:
            secondary_left = 0
        elif phase == "taper":
            secondary_left = min(availability.secondary_sessions, 2)
    strides_left = 1 if secondary_runs and phase in {"base", "build"} and level == "normal" else 0
    # No run the day before the long ride or a race; before a bike quality session only a short easy run.
    no_run_before = {long_day} | set(events)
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
        if secondary_runs:
            if secondary_left and (day + timedelta(days=1)) not in no_run_before:
                easy_sport, secondary_left = secondary, secondary_left - 1
        elif secondary_left and phase not in {"taper"}:
            easy_sport, secondary_left = secondary, secondary_left - 1
        minutes = 45 if easy_sport != primary else (60 if phase != "recovery" else 45)
        description = "Zona 1–2, conversacional."
        if secondary_runs and easy_sport == "running":
            before_quality = (day + timedelta(days=1)) in quality_days
            minutes = 30 if phase == "taper" else 35 if before_quality else 45
            if strides_left and not before_quality:
                description, strides_left = running.STRIDES, 0
            description += " " + run_ctx.target("easy")
        if easy_sport == "cycling" and gravel_easy_left:
            description, gravel_easy_left = "Zona 1–2, conversacional, por pista para practicar técnica de gravel.", 0
        sessions.append(_session(day, easy_sport, "easy",
                                 "Rodaje suave" if easy_sport == "cycling" else
                                 "Carrera suave con rectas" if description.startswith("Rodaje suave con 6") else "Carrera suave",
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
    sessions.extend(strength_sessions)
    if ctx is not None:
        for session in sessions:
            if session["sport"] == "cycling":
                session["description"] = ctx.without_power(session["description"])
    ordered = sorted(sessions, key=lambda s: (s["date"], s["sport"] == "strength"))
    for sequence, session in enumerate(ordered):
        session["sequence"] = sequence
        session["plan_day"] = (date.fromisoformat(session["date"]) - start).days
    return ordered


def run_week_sessions(week: dict[str, Any], start: date, availability: Availability, level: str,
                      rctx: "running.RunningContext", *, trained_today: bool = False,
                      load_already_done: float = 0.0,
                      sctx: "strength_rules.StrengthContext | None" = None,
                      goal_days: list[dict[str, Any]] | None = None) -> list[dict[str, Any]]:
    """Running sessions for 7 days from ``start`` (Stage 5, docs/superpowers/specs/2026-12-19-running-training-rules.md).

    Templates per distance and phase, targets in pace, heart rate or feel, long run growing up to the
    distance's ceiling, no quality in the days before an A race, rest after a race, at most +10 %
    of running time on the last 4 weeks, the calibration test and pain (runs become easy cross-training).
    """
    phase = week["phase"]
    cat = rctx.category
    factor = 0.7 if level == "recovery" else 0.85 if level == "controlled" else 1.0
    target_load = max(0.0, week["target_load"] * factor - load_already_done)
    hours = availability.weekly_hours or max(3.0, min(12.0, target_load / 55))
    days = [start + timedelta(days=i) for i in range(7)]
    train_days = [d for d in days if d.weekday() in availability.days and not (trained_today and d == start)]
    if not train_days:
        return []
    events = {date.fromisoformat(e["date"]): e for e in week.get("events", [])}
    rest_after: set[date] = set()
    for race_day, event in events.items():
        if event.get("priority") in {"A", "B"}:
            rest_after |= {race_day + timedelta(days=i) for i in range(1, running.REST_AFTER_RACE[cat] + 1)}
    pre_race = {d - timedelta(days=1) for d in events}
    no_quality = set(events) | pre_race | rest_after
    no_quality |= {d - timedelta(days=i) for d, e in events.items() if e.get("priority") == "A"
                   for i in range(1, running.NO_QUALITY_DAYS[cat] + 1)}
    run_days = [d for d in train_days if d not in rest_after]
    long_day = next((d for d in run_days if d.weekday() == availability.long_day), run_days[-1] if run_days else None)
    if long_day in events or long_day in pre_race:
        long_day = None

    calibration = rctx.calibration
    quality_allowed = level != "recovery" and phase not in {"recovery", "race"} and not rctx.pain and not rctx.returning
    templates: list[running.Template] = []
    if quality_allowed:
        count = {"base": 1, "build": 2, "specific": 2, "taper": 1}.get(phase, 0)
        if level == "controlled":
            count = min(count, 1)
        templates = [t for i in range(count) if (t := running.template(rctx, phase, i)) is not None]
    if calibration and calibration["mode"] == "first":
        templates = []
    long_template = next((t for t in templates if t.in_long), None)
    if long_template and (level != "normal" or long_day is None):
        long_template = None
    separate = [t for t in templates if not t.in_long]
    hard_long = long_template is not None
    candidates = [d for d in run_days if d != long_day and d not in no_quality]
    wants_test = bool(calibration) and not rctx.pain and phase not in {"race"}
    slots = len(separate) + (1 if wants_test and not separate else 0)
    quality_days = _spaced_quality_days(candidates, long_day, slots, hard_long)
    test_day = quality_days[0] if wants_test and quality_days else None
    if test_day is not None and separate and calibration["mode"] == "provisional":
        separate = separate[1:]  # the test takes the place of the first quality session

    strength_minutes = 40
    strength_days: list[date] = []
    strength_sessions: list[dict[str, Any]] = []
    if sctx is not None:
        # Stage 7: strength by goal (planning.strength); the week's hills tell it whether to skip jumps.
        planned = [{"sport": "running", "title": t.title, "description": t.description} for t in templates]
        strength_sessions = strength_rules.plan_week(
            sctx, phase=phase, level=level, level_reasons=sctx.level_reasons,
            setting=availability.strength_sessions, weeks_to_goal=week.get("weeks_to_goal"), train_days=train_days,
            quality_days=quality_days, long_day=long_day, events=events, goals=goal_days or [], week_sessions=planned)
    elif availability.strength_sessions and phase in {"base", "build", "recovery"} and level != "recovery":
        free = [d for d in train_days if d not in quality_days and d != long_day and d not in events]
        # Strength after an easy day, never the day before a quality run.
        free = [d for d in free if (d + timedelta(days=1)) not in quality_days] or free
        strength_days = free[:availability.strength_sessions]
    budget_min = hours * 60 - strength_minutes * len(strength_days) - sum(s["duration_min"] for s in strength_sessions)
    share = running.LONG_SHARE[cat]
    long_cap = week.get("long_cap_min") or rctx.long_ceiling_min
    long_minutes = round(min(max(budget_min * share, running.LONG_MIN_START), long_cap))
    if rctx.weekly_run_cap_min:
        # The long run is at most 30 % (35 %) of the week's running time.
        long_minutes = min(long_minutes, round(max(rctx.weekly_run_cap_min * share, running.LONG_MIN_START)))
    if phase in {"recovery", "taper"} or level != "normal":
        long_minutes = round(long_minutes * 0.65)

    # Days that are not runs: rest after a race, days above the run-day limit or secondary sessions.
    max_runs = rctx.max_run_days or 7
    min_runs = running.MIN_RUN_DAYS[cat]
    cross_left = availability.secondary_sessions
    sessions: list[dict[str, Any]] = []
    strides_left = 2 if phase == "base" else 1 if phase in {"build", "specific"} else 0
    runs_used = 0

    def run(day: date, kind: str, title: str, description: str, minutes: float, intensity: str,
            intensity_factor: float, zone: str | None = None, *, short: bool = False) -> None:
        nonlocal runs_used
        if rctx.pain and kind != "race":
            sessions.append(_session(day, "cycling", "easy", "Bici o elíptica suave",
                                     running._rest_or_cross() + " Objetivo: RPE 2–3.", round(minutes), "easy", 0.62))
            return
        text = description + (" " + rctx.target(zone, short=short) if zone else "")
        item = _session(day, "running", kind, title, text, round(minutes), intensity, 0.0)
        item["estimated_load"] = running.session_load(minutes, intensity_factor)
        sessions.append(item)
        runs_used += 1

    for day in days:
        if day in events:
            event = events[day]
            minutes = event.get("race_minutes") or (round(rctx.race_s / 60) if rctx.race_s and event["priority"] == "A"
                                                   else 60)
            race = _session(day, "running", "race", event["name"],
                            f"Carrera objetivo {event['priority']}. Calienta 15 min con 4 rectas y sal a tu ritmo "
                            f"planificado." + (f" Ritmo previsto: {running.fmt_pace(rctx.specific_pace)}/km."
                                               if rctx.specific_pace and event["priority"] == "A" and not rctx.trail
                                               else ""), minutes, "race", 0.0)
            race["estimated_load"] = running.race_load(rctx) or running.session_load(minutes, 0.9)
            sessions.append(race)
            continue
        if day not in train_days:
            continue
        if day in rest_after:
            if cross_left:
                cross_left -= 1
                sessions.append(_session(day, "cycling", "easy", "Bici suave (opcional)",
                                         "Días sin carrera después de la prueba: bici muy suave o descanso. Objetivo: RPE 2.",
                                         30, "easy", 0.55, optional=True))
            continue
        if day in pre_race:
            run(day, "openers", "Activación pre-carrera", "20–30 min suaves con 4 rectas de 20 s.", 25, "easy", 0.75,
                "easy")
            continue
        if day == long_day:
            if long_template:
                desc = long_template.description.replace("{mp_block}", week.get("mp_block") or "2×15 min")
                title = long_template.title
                text = f"Fondo de {long_minutes} min en zona suave. {desc}"
                if cat == "marathon" and long_minutes > 105:
                    text += " Toma 30–60 g de hidratos por hora."
                if cat == "trail" and rctx.course and rctx.course.get("density"):
                    climb = int(round(rctx.course["density"] * long_minutes / 60 * 8, -2))
                    text += f" Busca un recorrido con unos {climb:,} m positivos.".replace(",", ".")
                run(day, "long", title, text, long_minutes, "moderate", long_template.intensity_factor,
                    long_template.zone)
            else:
                title = "Fondo largo" if phase not in {"recovery", "taper"} and level == "normal" else "Fondo suave"
                text = f"Fondo continuo de {long_minutes} min en zona suave, sin bloques de intensidad."
                if cat == "marathon" and long_minutes > 105:
                    text += " Toma 30–60 g de hidratos por hora."
                run(day, "long", title, text, long_minutes, "moderate", 0.76, "easy")
            continue
        if day == test_day:
            title, desc, minutes = running.calibration_test(calibration["test"])
            item = _session(day, "running", "run_test", title, desc, minutes,
                            "easy" if calibration["test"] == "talk" else "hard",
                            0.75 if calibration["test"] == "talk" else 0.88)
            if rctx.pain:
                continue
            sessions.append(item)
            runs_used += 1
            continue
        if day in quality_days and separate:
            spec = separate.pop(0)
            run(day, "quality", spec.title, spec.description + running.WARM, spec.minutes, "hard",
                spec.intensity_factor, spec.zone, short=spec.zone in {"vo2", "r5k", "hills"})
            continue
        # Easy day: a run while below the run-day limit, else cross-training if allowed.
        remaining_runs_needed = min_runs - runs_used
        if runs_used >= max_runs or (cross_left and remaining_runs_needed <= 0 and not rctx.pain):
            if cross_left:
                cross_left -= 1
                sessions.append(_session(day, "cycling", "easy", "Rodaje suave en bici",
                                         "Entrenamiento cruzado sin impacto, zona 1–2. Objetivo: RPE 2–3.", 45, "easy", 0.62))
            continue
        minutes = 45 if phase != "recovery" else 35
        if strides_left and level == "normal" and (day + timedelta(days=1)) not in quality_days:
            strides_left -= 1
            run(day, "easy", "Carrera suave con rectas", running.STRIDES, minutes, "easy", 0.78, "easy")
        else:
            run(day, "easy", "Carrera suave", "Rodaje en zona suave, conversacional.", minutes, "easy", 0.76, "easy")

    # Fill the time budget by lengthening easy runs (up to 70 min), then respect the running-time cap.
    def run_total() -> float:
        return sum(s["duration_min"] for s in sessions if s["sport"] == "running" and s["session_type"] != "race")

    used = sum(s["duration_min"] for s in sessions if s["session_type"] != "race")
    budget = budget_min - used
    easy = [s for s in sessions if s["sport"] == "running" and s["session_type"] == "easy"]
    for session in easy:
        if budget <= 0:
            break
        extra = min(budget, 70 - session["duration_min"])
        if extra > 0:
            session["duration_min"] += round(extra)
            budget -= extra
    cap = rctx.weekly_run_cap_min
    if cap:
        over = run_total() - cap
        for session in sorted(easy, key=lambda s: -s["duration_min"]):
            if over <= 0:
                break
            cut = min(over, session["duration_min"] - 30)
            if cut > 0:
                session["duration_min"] -= round(cut)
                over -= cut
        long = next((s for s in sessions if s["sport"] == "running" and s["session_type"] == "long"), None)
        if over > 0 and long is not None:
            cut = min(over, long["duration_min"] - running.LONG_MIN_START)
            if cut > 0:
                before = long["duration_min"]
                long["duration_min"] -= round(cut)
                long["description"] = long["description"].replace(f"de {before} min", f"de {long['duration_min']} min", 1)
    for session in sessions:
        if session["sport"] == "running" and session["session_type"] in {"easy", "long"}:
            factor_if = 0.78 if "rectas" in session["title"] else 0.76
            session["estimated_load"] = running.session_load(session["duration_min"], factor_if)
    for day in strength_days:
        sessions.append(_session(day, "strength", "strength", "Fuerza",
                                 "Fuerza general: sentadilla, peso muerto rumano, zancadas, gemelos y core. 3 series.",
                                 strength_minutes, "moderate", 0.5, optional=True))
    sessions.extend(strength_sessions)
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
                    intensity_mode: str | None = None, physiology: dict[str, Any] | None = None,
                    threshold_pace: Any = None, run_limits: dict[str, Any] | None = None,
                    pain_reported: bool = False, calibration: str | None = None,
                    calibration_test: str | None = None, strength_log: list[dict[str, Any]] | None = None,
                    strength_kept_training: bool | None = None) -> dict[str, Any]:
    """Full plan document ready for store.save_training_plan, plus the macro and the reasons.

    ``ftp`` is the FTP the athlete asked for when creating the plan; without it the profile is used
    (for cycling goals, checked against the recent evidence in ``history``, see planning.cycling).
    ``history`` is the last 8 weeks of activities; ``intensity_mode`` is power, hr or rpe (pace for running).
    Running (Stage 5): ``threshold_pace`` typed when creating the plan, Garmin ``physiology`` (lactate
    threshold, race predictions), ``run_limits`` (max_run_days, max_long_min), ``pain_reported``, and
    ``calibration`` ("first" or "provisional") with ``calibration_test`` (30min, 5k or talk).
    Strength (Stage 7): ``strength_log`` is this athlete's completed strength sessions (the /fuerza log)
    and ``strength_kept_training`` answers «¿has seguido entrenando fuerza sin registrarlo?».
    """
    availability = availability or Availability()
    strength_minutes = strength_rules.parse_profile(profile).minutes
    active = _goal_dates(goals, today)
    if not active:
        raise PlanInputError("no active future goals")
    if intensity_mode is not None and intensity_mode not in set(cycling.MODES) | set(running.MODES):
        raise PlanInputError("intensity_mode must be power, pace, hr or rpe")
    if calibration is not None and calibration not in {"first", "provisional"}:
        raise PlanInputError("calibration must be first or provisional")
    if calibration_test is not None and calibration_test not in {"30min", "5k", "talk"}:
        raise PlanInputError("calibration_test must be 30min, 5k or talk")
    requested_pace = None
    if threshold_pace not in (None, ""):
        requested_pace = running.parse_pace(threshold_pace)
        if requested_pace is None:
            raise PlanInputError("threshold_pace must be M:SS per km")
    run_limits = _run_limits(run_limits)
    signals = signals_from_wellness(wellness_days, today)
    # Start from the lower of chronic and acute load (what the athlete is really doing now) and
    # never plan weeks above ~CTL+20 (≈ +3 CTL/week for 6 weeks).
    levels = [v for v in (signals.ctl, signals.atl) if v is not None]
    start_load = (min(levels) if levels else 30.0) * 7
    max_load = ((signals.ctl or 30.0) + 20) * 7
    warnings: list[str] = []
    if availability.weekly_hours:
        # Training time limits the load: ~TSS_PER_HOUR per hour of endurance work, strength excluded.
        endurance_hours = max(availability.weekly_hours - availability.strength_sessions * strength_minutes / 60,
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
    rctx: running.RunningContext | None = None
    run_mode = intensity_mode if intensity_mode in running.MODES else None
    if sport == "run":
        first_goal = next((g for g in active if g["priority"] == "A"), active[0])
        weeks_to_race = (_week_start(first_goal["date"]) - _week_start(today)).days // 7
        try:
            rctx = running.context(first_goal["raw"], today=today, profile=profile, activities=history,
                                   physiology=physiology, goals=goals, requested_pace=requested_pace,
                                   requested_mode=run_mode, weekly_hours=availability.weekly_hours,
                                   run_days=len(availability.days), limits=run_limits, pain=pain_reported,
                                   calibration=calibration, calibration_test_kind=calibration_test,
                                   weeks_to_race=weeks_to_race)
            for goal in active:
                if not set(goal["sports"]) & RUN_SPORTS:
                    continue
                if goal["id"] == first_goal["id"]:
                    minutes = round(rctx.race_s / 60) if rctx.race_s else None
                    courses[goal["id"]] = {"race_minutes": minutes, "race_load": running.race_load(rctx)}
                    continue
                other = running.course_profile(goal["raw"])
                seconds = other["target_s"] or (running.predict_time(rctx.threshold, other["effort_km"])
                                                if rctx.threshold else None)
                if seconds:
                    courses[goal["id"]] = {"race_minutes": round(seconds / 60),
                                           "race_load": running.session_load(seconds / 60, 0.9)}
        except running.UnsupportedRace as exc:
            raise PlanInputError(str(exc)) from exc
        warnings.extend(rctx.warnings)
        if weeks_to_race < 3:
            warnings.append("Faltan menos de 3 semanas: no da tiempo a construir forma; el plan solo mantiene y afina.")
        a_runs = [g for g in active if g["priority"] == "A" and set(g["sports"]) & RUN_SPORTS]
        if rctx.category == "marathon" and len(a_runs) > 1 and (a_runs[1]["date"] - a_runs[0]["date"]).days < 42:
            warnings.append("Con un maratón, entre dos objetivos A hacen falta al menos 6 semanas: el plan prioriza el "
                            "primero.")
    elif sport == "bike" and availability.secondary_sessions:
        rctx = running.context(None, today=today, profile=profile, activities=history, physiology=physiology,
                               goals=goals, requested_pace=requested_pace, requested_mode=run_mode,
                               limits=run_limits, pain=pain_reported)
        warnings.extend(rctx.warnings)
    macro = macro_plan(goals, today, start_load, max_load=max_load, sport=sport, ctx=ctx, courses=courses,
                       rctx=rctx if sport == "run" else None)
    level, reasons = readiness(signals, fatigue_reported)
    sctx: strength_rules.StrengthContext | None = None
    goal_days = [{"date": g["date"], "priority": g["priority"],
                  "race_minutes": (courses.get(g["id"]) or {}).get("race_minutes")} for g in active]
    if availability.strength_sessions:
        first_goal = next((g for g in active if g["priority"] == "A"), active[0])
        runs = sum(1 for a in history or [] if str(a.get("sport") or "").lower() in running.RUN_SPORTS
                   and str(a.get("date") or "") >= (today - timedelta(days=28)).isoformat())
        sctx = strength_rules.context(
            sport="run" if sport == "run" else "bike", profile=profile, log_sessions=strength_log,
            activities=history, today=today, category=rctx.category if (rctx is not None and sport == "run") else None,
            goal_sports=first_goal["sports"], runs_per_week=round(runs / 4), pain=pain_reported,
            kept_training=strength_kept_training)
        sctx.level_reasons = reasons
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
    if sport == "run":
        sessions = run_week_sessions(window, today, availability, level, rctx, trained_today=trained_today,
                                     sctx=sctx, goal_days=goal_days)
        a_dates = [g["date"] for g in active if g["priority"] == "A"]
        warnings.extend(f"Revisión del plan: {problem}." for problem in
                        running.validate(sessions, rctx, a_goal_dates=a_dates, run_days=len(availability.days)))
    else:
        sessions = week_sessions(window, today, sport, availability, ftp, level, active,
                                 trained_today=trained_today, ctx=ctx, run_ctx=rctx, sctx=sctx, goal_days=goal_days)
    if ctx is not None:
        a_dates = [g["date"] for g in active if g["priority"] == "A"]
        warnings.extend(f"Revisión del plan: {problem}." for problem in
                        cycling.validate(sessions, ctx, weekly_hours=availability.weekly_hours, a_goal_dates=a_dates))
    if sctx is not None:
        warnings.extend(sctx.warnings)
        warnings.extend(f"Revisión de la fuerza: {problem}." for problem in
                        strength_rules.validate(sessions, sctx, goals=goal_days))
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
            **({"running": running.summary(rctx)} if rctx is not None else {}),
            **({"strength": strength_rules.summary(sctx)} if sctx is not None else {}),
        },
    }


ADJUST_REASONS = {"fatigue", "missed_session", "availability", "poor_sleep", "pain"}


def _run_limits(payload: Any) -> dict[str, Any]:
    """Running limits from the plan settings: max_run_days (1–7) and max_long_min (30–240)."""
    if payload in (None, {}):
        return {}
    if not isinstance(payload, dict):
        raise PlanInputError("run_limits must be an object")
    out: dict[str, Any] = {}
    days = payload.get("max_run_days")
    if days not in (None, ""):
        if isinstance(days, bool) or not isinstance(days, int) or not 1 <= days <= 7:
            raise PlanInputError("max_run_days must be 1 to 7")
        out["max_run_days"] = days
    long_min = payload.get("max_long_min")
    if long_min not in (None, ""):
        if isinstance(long_min, bool) or not isinstance(long_min, (int, float)) or not 30 <= long_min <= 240:
            raise PlanInputError("max_long_min must be 30 to 240")
        out["max_long_min"] = long_min
    return out


def adjustment_proposal(active_plan: dict[str, Any] | None, new_plan: dict[str, Any], *, reason: str,
                        today: date) -> dict[str, Any]:
    """Compare the active plan's remaining sessions with a recomputed week. Nothing is saved here."""
    if reason not in ADJUST_REASONS:
        raise PlanInputError("reason must be fatigue, missed_session, availability, poor_sleep or pain")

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
        "pain": "Cambio las carreras por bici o elíptica suave durante 7 días, sin calidad.",
    }[reason]
    return {
        "reason": reason, "summary": summary, "before": before, "after": after,
        "removed": removed, "added": added, "unchanged": len(before) - len(removed),
        "load_before": sum(int(s.get("estimated_load") or 0) for s in (active_plan or {}).get("sessions") or []
                           if str(s.get("date") or "") >= today.isoformat()),
        "load_after": new_plan["goal_plan"]["week_load_planned"],
        "readiness": new_plan["goal_plan"]["readiness"], "reasons": new_plan["goal_plan"]["reasons"],
    }
