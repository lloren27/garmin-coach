"""Fill the LOCAL Docker database with a fictional test athlete (never production).

Run through scripts/local/dev.sh seed, which generates the password into the gitignored
.env.local-docker-account and runs this inside the local backend image:

    python -m scripts.seed_local_demo

What it creates for WEB_SYNC_OWNER_ID (local-dev):
  - the web account LOCAL_ACCOUNT_EMAIL / LOCAL_ACCOUNT_PASSWORD (if it does not exist yet);
  - 12 weeks of synthetic activities (cycling with power, running with pace/HR, strength);
  - 6 weeks of daily wellness (sleep, resting HR, HRV, steps, stress, CTL/ATL/TSB);
  - an athlete profile with the Stage 7 strength fields;
  - three private events with goals (cycling A, running B, gravel C);
  - a strength log of the last three weeks;
  - an active goal plan saved exactly as the web "Crear mi plan" does.

The athlete is invented on purpose (not Carlos's numbers). Re-running it is safe: existing
items are kept and only what is missing is added; the plan is rebuilt with --replan.
"""
from __future__ import annotations

import argparse
import os
import random
import sys
from datetime import date, datetime, time, timedelta, timezone
from urllib.parse import urlparse
from zoneinfo import ZoneInfo

MADRID = ZoneInfo("Europe/Madrid")
SOURCE = "garmin"  # the web only shows wellness from garmin/zepp, so the synthetic data uses that label


def _guard() -> None:
    """Refuse to run anywhere but the local compose database."""
    if os.getenv("LOCAL_DEMO_SEED") != "1":
        sys.exit("Refusing: LOCAL_DEMO_SEED=1 is required (use scripts/local/dev.sh seed)")
    host = urlparse(os.getenv("DATABASE_URL") or "").hostname
    if host not in {"postgres", "localhost", "127.0.0.1"}:
        sys.exit(f"Refusing: DATABASE_URL host {host!r} is not the local Docker database")
    if os.getenv("TELEGRAM_BOT_TOKEN") or os.getenv("SYNC_SECRET") or os.getenv("RAILWAY_ENVIRONMENT"):
        sys.exit("Refusing: production-like variables are set")


# ---------------------------------------------------------------- activities

FTP = 240           # profile FTP of the fictional athlete
ROLLING_FTP = 232   # what recent rides suggest (a bit lower, as often happens)
MAX_HR = 186


def _activity(n: int, day: date, hour: int, sport: str, name: str, minutes: float, **metrics) -> dict:
    start = datetime.combine(day, time(hour, 0), MADRID)
    item = {
        "id": f"garmin:demo-{n}", "source": SOURCE, "source_activity_id": f"demo-{n}",
        "date": day.isoformat(), "local_date": day.isoformat(), "started_at": start.isoformat(),
        "started_at_utc": start.astimezone(timezone.utc).isoformat(), "time_context": "Europe/Madrid",
        "name": name, "sport": sport, "type": sport, "duration_s": round(minutes * 60),
        "hours": round(minutes / 60, 2), "km": 0.0,
    }
    item.update({k: v for k, v in metrics.items() if v is not None})
    km = item["km"]
    if km and sport == "running":
        sec_per_km = minutes * 60 / km
        item["pace"] = f"{int(sec_per_km // 60)}:{int(sec_per_km % 60):02d}"
    if km and sport != "strength":
        item["avg_speed_kmh"] = round(km / (minutes / 60), 1)
    return item


def _ride(n, day, rng, name, minutes, intensity, hilly=False):
    np_ = round(FTP * intensity * rng.uniform(0.97, 1.02))
    avg = round(np_ * rng.uniform(0.88, 0.95))
    tss = round(minutes / 60 * (np_ / FTP) ** 2 * 100)
    speed = rng.uniform(25, 29) - (3 if hilly else 0)
    return _activity(
        n, day, 9 if minutes > 120 else 19, "cycling", name, minutes,
        km=round(speed * minutes / 60, 1), avg_power=avg, normalized_power=np_,
        max_power=round(np_ * rng.uniform(2.2, 2.8)), intensity_factor=round(np_ / FTP, 2),
        training_load=tss, tss=tss, ftp_at_activity=FTP, rolling_ftp=ROLLING_FTP,
        variability_index=round(np_ / avg, 2), best_20min_power=round(min(FTP * 0.98, np_ * rng.uniform(1.02, 1.12))),
        avg_hr=round(MAX_HR * (0.62 + 0.25 * intensity) * rng.uniform(0.98, 1.02)), max_hr=round(MAX_HR * rng.uniform(0.86, 0.95)),
        elevation_gain_m=round(minutes * (14 if hilly else 4) * rng.uniform(0.8, 1.2)),
        calories=round(avg * minutes * 60 / 1000 * 1.1), training_effect=round(2.2 + 2 * intensity, 1),
    )


def _run(n, day, rng, name, km, pace_s, hr_frac, effect):
    minutes = km * pace_s / 60
    tss = round(minutes / 60 * (hr_frac / 0.88) ** 2 * 100)
    return _activity(
        n, day, 8, "running", name, minutes, km=round(km, 2),
        avg_hr=round(MAX_HR * hr_frac), max_hr=round(MAX_HR * min(0.97, hr_frac + 0.07)),
        training_load=tss, tss=tss, elevation_gain_m=round(km * rng.uniform(3, 9)),
        calories=round(km * 68), training_effect=effect,
    )


def build_activities(today: date) -> list[dict]:
    rng = random.Random(7)
    items: list[dict] = []
    n = 0
    first_monday = today - timedelta(days=today.weekday()) - timedelta(weeks=12)
    for week in range(13):
        monday = first_monday + timedelta(weeks=week)
        build = 1 + min(week, 9) * 0.03  # slow build, then steady
        recovery_week = week in (3, 7, 11)
        scale = 0.65 if recovery_week else 1.0
        plan = [
            (1, lambda d: _ride(n, d, rng, "Intervalos 4x8 umbral", 75 * scale, 0.86 if not recovery_week else 0.72)),
            (2, lambda d: _run(n, d, rng, "Rodaje suave", 8 * build * scale, rng.uniform(330, 345), 0.74, 2.6)),
            (3, lambda d: _activity(n, d, 19, "strength", "Fuerza", 35, training_load=18, training_effect=1.8,
                                    avg_hr=112, calories=210)),
            (4, lambda d: _run(n, d, rng, "Series 6x1000", 9 * scale, rng.uniform(290, 300), 0.86, 3.8)),
            (5, lambda d: _ride(n, d, rng, "Salida larga con puertos", (150 + 10 * min(week, 8)) * scale, 0.7, hilly=True)),
            (6, lambda d: _run(n, d, rng, "Tirada larga", (13 + min(week, 8) * 0.5) * scale, rng.uniform(325, 340), 0.77, 3.1)),
        ]
        for weekday, make in plan:
            day = monday + timedelta(days=weekday)
            if day >= today:
                continue
            if rng.random() < 0.08:  # the odd skipped session, as in real life
                continue
            n += 1
            items.append(make(day))
    return items


# ---------------------------------------------------------------- wellness

def build_wellness(today: date, activities: list[dict]) -> dict:
    rng = random.Random(11)
    daily_tss: dict[str, float] = {}
    for item in activities:
        daily_tss[item["date"]] = daily_tss.get(item["date"], 0) + float(item.get("training_load") or 0)
    ctl, atl = 42.0, 40.0
    history = {}
    start = today - timedelta(days=84)
    for offset in range(85):
        day = start + timedelta(days=offset)
        load = daily_tss.get(day.isoformat(), 0.0)
        ctl += (load - ctl) / 42
        atl += (load - atl) / 7
        if day < today - timedelta(days=42):
            continue
        hard = load > 90
        total = rng.randint(380, 470) - (25 if hard else 0)
        deep, rem, awake = round(total * 0.18), round(total * 0.22), rng.randint(10, 35)
        effective = {
            "date": day.isoformat(),
            "sleep": {"total_minutes": total, "deep_minutes": deep, "rem_minutes": rem,
                      "light_minutes": total - deep - rem, "awake_minutes": awake,
                      "score": rng.randint(70, 90) - (6 if hard else 0), "source": SOURCE},
            "resting_hr": {"value": rng.randint(48, 53) + (2 if hard else 0), "unit": "bpm", "source": SOURCE},
            "hrv": {"value": rng.randint(52, 66) - (5 if hard else 0), "unit": "ms", "source": SOURCE},
            "steps": {"value": rng.randint(6500, 13500), "unit": "steps", "source": SOURCE},
            "stress": {"avg": rng.randint(18, 34), "source": SOURCE},
            "ctl": {"value": round(ctl, 1), "source": SOURCE},
            "atl": {"value": round(atl, 1), "source": SOURCE},
            "tsb": {"value": round(ctl - atl, 1), "source": SOURCE},
            "vo2max": {"value": 51, "unit": "ml/kg/min", "source": SOURCE},
        }
        history[day.isoformat()] = {"effective": effective}
    latest = history[max(history)]["effective"]
    return {"schema_version": 2, "timezone": "Europe/Madrid", "history": history, "effective": latest}


# ---------------------------------------------------------------- profile, goals, strength

PROFILE = {
    "name": "Atleta de pruebas", "sex": "otro", "age": 38, "height_cm": 176, "weight_kg": 71,
    "ftp": FTP, "max_hr": MAX_HR, "resting_hr": 50, "lactate_hr": 168, "vt1_hr": 145, "vt2_hr": 168,
    "vt1_power": 175, "vt2_power": 236, "max_power": 820, "vo2max": 51, "running_threshold_pace": "4:50",
    "notes": "Atleta ficticio del entorno local. Sus datos no son de nadie.",
    "strength_load_experience": "algo", "strength_jump_experience": "suaves",
    "strength_equipment": ["peso_corporal", "bandas", "mancuernas", "maquinas", "cajon"],
    "strength_dumbbells_kg": [4, 6, 8, 10, 12, 14, 16],
    "strength_session_minutes": "30",
    "strength_limitations": [{"type": "sintomas", "zone": "rodilla", "movement": "zancada",
                              "note": "Molestia leve al bajar escaleras (dato de prueba)"}],
    "strength_same_day_ok": True, "strength_bike_handling": False,
}


def _events(today: date) -> list[tuple[dict, dict]]:
    def ahead(weeks: int, weekday: int = 6) -> str:
        day = today + timedelta(weeks=weeks)
        return (day + timedelta(days=(weekday - day.weekday()) % 7)).isoformat()
    return [
        ({"name": "Gran Fondo Demo Sierra", "sports": ["cycling"], "start_date": ahead(11), "country": "ES",
          "region": "Madrid", "city": "Demo", "visibility": "private",
          "courses": [{"name": "Largo", "distance_km": 142, "elevation_m": 2300, "sport": "cycling"},
                      {"name": "Corto", "distance_km": 95, "elevation_m": 1400, "sport": "cycling"}]},
         {"priority": "A", "course_name": "Largo", "target": {"kind": "time", "value": "5:30"},
          "notes": "Objetivo principal de prueba"}),
        ({"name": "Media Maratón Demo Ribera", "sports": ["running"], "start_date": ahead(6), "country": "ES",
          "city": "Demo", "visibility": "private",
          "courses": [{"name": "21K", "distance_km": 21.1, "elevation_m": 60, "sport": "running"}]},
         {"priority": "B", "course_name": "21K", "target": {"kind": "time", "value": "1:42"}}),
        ({"name": "Gravel Demo Montes", "sports": ["gravel"], "start_date": ahead(17, 5), "country": "ES",
          "city": "Demo", "visibility": "private",
          "courses": [{"name": "Única", "distance_km": 98, "elevation_m": 1900, "sport": "gravel"}]},
         {"priority": "C", "course_name": "Única", "target": {"kind": "finish"}}),
    ]


def _strength_sessions(today: date) -> list[dict]:
    """Three weeks of a beginner-intermediate log: progress by repetitions at the same weight, one tolerance note."""
    out = []
    for i, days_ago in enumerate((20, 17, 13, 10, 6, 3)):
        step = i // 2
        out.append({
            "date": (today - timedelta(days=days_ago)).isoformat(),
            "entries": [
                {"variant_id": "sentadilla_goblet", "weight_kg": 14, "reps": [8 + step, 8 + step, 8 + step],
                 "rir_sets": [3, 3, 2], "mastered": step >= 1},
                {"variant_id": "rdl_mancuernas", "weight_kg": 12, "reps": [10, 10, 10 + step], "rir_sets": [3, 2, 2],
                 "per_hand": True},
                {"variant_id": "step_up", "weight_kg": 6, "reps": [8, 8], "rir_sets": [3, 3], "per_hand": True,
                 **({"tolerated": False} if i == 2 else {})},
                {"variant_id": "remo", "weight_kg": 30 + 2.5 * step, "reps": [10, 10, 10], "rir_sets": [3, 2, 2]},
                {"variant_id": "plancha", "reps": [1, 1, 1]},
                {"variant_id": "gemelo", "weight_kg": 0, "reps": [15, 15, 15], "rir_sets": [3, 3, 2]},
            ],
            "feedback": {"soreness_limits": i == 0, "legs_heavy_key": False},
        })
    return out


AVAILABILITY = {"days": [0, 1, 2, 3, 5, 6], "weekly_hours": 9, "long_day": 5,
                "strength_sessions": 2, "secondary_sessions": 3}


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--replan", action="store_true", help="save a new active plan even if one exists")
    args = parser.parse_args()
    _guard()

    from app import events_catalog, store, web_auth, web_profile
    from app.strength import record_web_session

    owner_id = os.getenv("WEB_SYNC_OWNER_ID") or sys.exit("WEB_SYNC_OWNER_ID is required")
    email = os.getenv("LOCAL_ACCOUNT_EMAIL", "local@example.test")
    password = os.getenv("LOCAL_ACCOUNT_PASSWORD") or ""
    today = datetime.now(MADRID).date()

    web_auth.ensure_web_schema()
    if web_auth.find_account_id(email):
        print(f"Account {email}: already exists (password unchanged)")
    else:
        if len(password) < 12:
            sys.exit("LOCAL_ACCOUNT_PASSWORD must have at least 12 characters")
        web_auth.create_initial_account(owner_id, email, password)
        print(f"Account {email}: created")

    activities = build_activities(today)
    store.save_sync({"summary": {"activities": activities}, "wellness": build_wellness(today, activities)})
    print(f"Activities: {len(activities)} upserted; wellness: 42 days")

    store.save_profile(web_profile.apply_update(store.load_profile(), web_profile.validate_update(PROFILE), owner_id))
    print("Profile: saved (fictional athlete, strength fields included)")

    existing = {(g.get("event") or {}).get("name") for g in events_catalog.list_goals(owner_id, include_past=True)}
    for event_payload, goal_payload in _events(today):
        if event_payload["name"] in existing:
            print(f"Goal {event_payload['name']}: already there")
            continue
        event = events_catalog.create_event(owner_id, event_payload, force=True)["event"]
        events_catalog.create_goal(owner_id, {"event_id": str(event["id"]), **goal_payload})
        print(f"Goal {event_payload['name']} ({goal_payload['priority']}): created for {event_payload['start_date']}")

    state = store.load_strength_state() or {}
    if any(s.get("owner_id") == owner_id for s in state.get("sessions") or []):
        print("Strength log: already has sessions")
    else:
        for payload in _strength_sessions(today):
            state, _ = record_web_session(state, owner_id, payload)
        store.save_strength_state(state)
        print("Strength log: 6 sessions")

    if store.load_active_training_plan(owner_id) and not args.replan:
        print("Plan: an active plan exists (use --replan to rebuild it)")
    else:
        from app.main import _goal_plan_for
        plan = _goal_plan_for(owner_id, {"availability": AVAILABILITY})
        saved = store.save_training_plan(plan, owner_id)
        print(f"Plan: saved {saved['start_date']} → {saved['end_date']}, {len(plan.get('sessions') or [])} sessions")
        for warning in plan.get("warnings") or []:
            print(f"  aviso: {warning}")
    print("Done. Log in at http://localhost:8000 with", email)


if __name__ == "__main__":
    main()
