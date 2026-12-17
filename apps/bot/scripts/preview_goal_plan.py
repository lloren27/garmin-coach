"""Read-only preview of a goal-based plan with real intervals.icu wellness (Stage 4 evaluation).

Usage (from apps/bot, key only in the environment):
    INTERVALS_ICU_API_KEY=... python -m scripts.preview_goal_plan \
        --goal "Castellón Gravel Race|2027-02-21|gravel|A" --goal "Millars UCI Gran Fondo|2027-03-14|cycling|A" \
        --ftp 281 [--days 1,2,3,5,6] [--hours 8] [--fatigue] [--json]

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


def fetch_wellness(today: date, days: int = 35) -> dict[str, dict]:
    key = os.getenv("INTERVALS_ICU_API_KEY", "").strip()
    if not key:
        return {}
    query = urllib.parse.urlencode({"oldest": (today - timedelta(days=days)).isoformat(), "newest": today.isoformat()})
    token = base64.b64encode(f"API_KEY:{key}".encode()).decode()
    request = urllib.request.Request(f"https://intervals.icu/api/v1/athlete/0/wellness?{query}",
                                     headers={"Authorization": f"Basic {token}", "Accept": "application/json"})
    with urllib.request.urlopen(request, timeout=30) as response:  # noqa: S310 - fixed https host
        records = json.load(response)
    out = {}
    for record in records:
        out[str(record.get("id"))[:10]] = {
            "ctl": record.get("ctl"), "atl": record.get("atl"), "hrv": record.get("hrv"),
            "resting_hr": record.get("restingHR"),
        }
    return out


def parse_goal(text: str, index: int) -> dict:
    name, when, sport, priority = (text.split("|") + ["", "", "cycling", "A"])[:4]
    return {"id": f"cli-{index}", "priority": priority or "A", "status": "active",
            "event": {"name": name, "start_date": when, "sports": [sport or "cycling"]}}


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--goal", action="append", required=True)
    parser.add_argument("--ftp", type=float)
    parser.add_argument("--days", default="1,2,3,5,6")
    parser.add_argument("--hours", type=float)
    parser.add_argument("--today")
    parser.add_argument("--fatigue", action="store_true")
    parser.add_argument("--json", action="store_true")
    args = parser.parse_args(argv)
    today = date.fromisoformat(args.today) if args.today else date.today()
    availability = goal_planner.Availability.from_payload(
        {"days": [int(d) for d in args.days.split(",")], **({"weekly_hours": args.hours} if args.hours else {})})
    plan = goal_planner.build_goal_plan([parse_goal(g, i) for i, g in enumerate(args.goal)], today=today,
                                        wellness_days=fetch_wellness(today), availability=availability,
                                        ftp=args.ftp, fatigue_reported=args.fatigue)
    if args.json:
        json.dump(plan, sys.stdout, ensure_ascii=False, indent=1)
        return 0
    info = plan["goal_plan"]
    print(f"Objetivo: {plan['objective']} · modo {plan['mode']} · CTL {info['ctl']} ATL {info['atl']} "
          f"TSB {info['tsb']} · motivos: {', '.join(info['reasons']) or '—'}")
    for week in info["macro"]:
        events = " ".join(f"[{e['priority']}] {e['name']}" for e in week["events"])
        print(f"  {week['week_start']}  {week['label']:<18} {week['target_load']:>4} TSS  {events}")
    print(f"Próximos 7 días: {info['week_load_planned']} de {info['week_load_target']} TSS")
    for session in plan["sessions"]:
        print(f"  {session['date']} {session['sport']:<9} {session['title']:<26} {session['duration_min']:>4} min  "
              f"{session['description']}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
