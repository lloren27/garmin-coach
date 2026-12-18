"""Read-only preview of a goal-based plan with real intervals.icu wellness (Stage 4 evaluation).

Usage (from apps/bot, key only in the environment):
    INTERVALS_ICU_API_KEY=... python -m scripts.preview_goal_plan \
        --goal "Castellón Gravel Race|2027-02-21|gravel|A" --goal "Millars UCI Gran Fondo|2027-03-14|cycling|A" \
        --ftp 281 [--days 1,2,3,5,6] [--hours 8] [--fatigue] [--json]

A goal can add its course: "Name|YYYY-MM-DD|sport|A|km|elevation_m". --profile-ftp is the profile FTP
the cycling rules check against the intervals.icu eFTP; --mode is power, hr or rpe.

--days uses 0=Monday … 6=Sunday. --hours is total weekly time, strength included.

Nothing is written anywhere: it only reads wellness from intervals.icu and prints the plan.
"""
from __future__ import annotations

import argparse
import json
import os
import sys
from datetime import date, timedelta

import base64
import urllib.parse
import urllib.request

from app import goal_planner


def _get(path: str, params: dict) -> list:
    key = os.getenv("INTERVALS_ICU_API_KEY", "").strip()
    if not key:
        return []
    token = base64.b64encode(f"API_KEY:{key}".encode()).decode()
    request = urllib.request.Request(
        f"https://intervals.icu/api/v1/athlete/0/{path}?{urllib.parse.urlencode(params)}",
        headers={"Authorization": f"Basic {token}", "Accept": "application/json",
                 "User-Agent": "garmin-coach/1.0"},  # intervals.icu rejects urllib's default agent
    )
    with urllib.request.urlopen(request, timeout=30) as response:  # noqa: S310 - fixed https host
        data = json.load(response)
    return data if isinstance(data, list) else []


def fetch_wellness(today: date, days: int = 35) -> dict[str, dict]:
    out = {}
    for record in _get("wellness", {"oldest": (today - timedelta(days=days)).isoformat(), "newest": today.isoformat()}):
        out[str(record.get("id"))[:10]] = {
            "ctl": record.get("ctl"), "atl": record.get("atl"), "hrv": record.get("hrv"),
            "resting_hr": record.get("restingHR"),
        }
    return out


def fetch_done_this_week(today: date) -> list[dict]:
    monday = today - timedelta(days=today.weekday())
    return [{"date": str(a.get("start_date_local"))[:10], "sport": a.get("type"),
             "training_load": a.get("icu_training_load")}
            for a in _get("activities", {"oldest": monday.isoformat(), "newest": today.isoformat()})
            if str(a.get("source") or "").upper() != "STRAVA"]


def fetch_history(today: date, days: int = 56) -> list[dict]:
    """Last 8 weeks of activities (not Strava-sourced) with the fields the cycling rules use."""
    sports = {"Ride": "cycling", "GravelRide": "cycling", "MountainBikeRide": "cycling", "VirtualRide": "cycling"}
    return [{"date": str(a.get("start_date_local"))[:10], "sport": sports.get(a.get("type"), a.get("type")),
             "duration_s": a.get("moving_time"), "avg_power": a.get("icu_average_watts"),
             "normalized_power": a.get("icu_weighted_avg_watts"), "rolling_ftp": a.get("icu_rolling_ftp"),
             "elevation_gain_m": a.get("total_elevation_gain"), "training_load": a.get("icu_training_load")}
            for a in _get("activities", {"oldest": (today - timedelta(days=days)).isoformat(), "newest": today.isoformat()})
            if str(a.get("source") or "").upper() != "STRAVA"]


def parse_goal(text: str, index: int) -> dict:
    name, when, sport, priority, km, elevation = (text.split("|") + ["", "", "cycling", "A", "", ""])[:6]
    course = {"name": "Recorrido", **({"distance_km": float(km)} if km else {}),
              **({"elevation_m": float(elevation)} if elevation else {})}
    return {"id": f"cli-{index}", "priority": priority or "A", "status": "active", "course_name": "Recorrido",
            "event": {"name": name, "start_date": when, "sports": [sport or "cycling"],
                      "courses": [course] if km else []}}


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--goal", action="append", required=True)
    parser.add_argument("--ftp", type=float, help="FTP typed when creating the plan (always wins)")
    parser.add_argument("--profile-ftp", type=float, help="FTP in the profile, checked against recent evidence")
    parser.add_argument("--mode", choices=["power", "hr", "rpe"])
    parser.add_argument("--days", default="1,2,3,5,6")
    parser.add_argument("--hours", type=float)
    parser.add_argument("--today")
    parser.add_argument("--fatigue", action="store_true")
    parser.add_argument("--json", action="store_true")
    parser.add_argument("--secondary", type=int, default=1, help="sessions of the other sport per week")
    parser.add_argument("--ignore-done", action="store_true", help="do not discount this week's activities")
    args = parser.parse_args(argv)
    today = date.fromisoformat(args.today) if args.today else date.today()
    availability = goal_planner.Availability.from_payload(
        {"days": [int(d) for d in args.days.split(",")], "secondary_sessions": args.secondary,
         **({"weekly_hours": args.hours} if args.hours else {})})
    plan = goal_planner.build_goal_plan([parse_goal(g, i) for i, g in enumerate(args.goal)], today=today,
                                        wellness_days=fetch_wellness(today), availability=availability,
                                        ftp=args.ftp, fatigue_reported=args.fatigue,
                                        done_activities=[] if args.ignore_done else fetch_done_this_week(today),
                                        profile={"ftp": args.profile_ftp} if args.profile_ftp else {},
                                        history=fetch_history(today) if os.getenv("INTERVALS_ICU_API_KEY") else None,
                                        intensity_mode=args.mode)
    if args.json:
        json.dump(plan, sys.stdout, ensure_ascii=False, indent=1)
        return 0
    info = plan["goal_plan"]
    print(f"Objetivo: {plan['objective']} · modo {plan['mode']} · CTL {info['ctl']} ATL {info['atl']} "
          f"TSB {info['tsb']} · motivos: {', '.join(info['reasons']) or '—'}")
    for week in info["macro"]:
        events = " ".join(f"[{e['priority']}] {e['name']}" for e in week["events"])
        print(f"  {week['week_start']}  {week['label']:<18} {week['target_load']:>4} TSS  {events}")
    if info.get("cycling"):
        print(f"Ciclismo: {info['cycling']}")
    for warning in info.get("warnings") or []:
        print(f"  ! {warning}")
    print(f"Hecho esta semana: {info['load_done_this_week']} TSS · entrenado hoy: {info['trained_today']}")
    print(f"Próximos 7 días: {info['week_load_planned']} de {info['week_load_target']} TSS")
    for session in plan["sessions"]:
        print(f"  {session['date']} {session['sport']:<9} {session['title']:<26} {session['duration_min']:>4} min  "
              f"{session['description']}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
