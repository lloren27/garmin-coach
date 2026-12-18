"""Planned cycling workouts for the athlete's intervals.icu calendar.

The Mac sync holds the intervals.icu key, so it does the writing; the backend says what to write and
remembers what was written (in each planned session's document):

* ``upsert``: upcoming planned cycling sessions of the active plan whose workout is new or changed
  (date, indoor/outdoor, steps). intervals.icu then sends them to Garmin Connect and Zwift when the
  athlete has those connected.
* ``delete``: sessions written earlier that should no longer be on the calendar (skipped, moved to
  another plan, no longer exportable), only from today on. Past and completed sessions are left alone.
"""
from __future__ import annotations

import base64
import hashlib
from datetime import date, timedelta
from typing import Any

import psycopg
from psycopg.types.json import Jsonb

from . import store
from .planning import workouts

WINDOW_DAYS = 14
EXTERNAL_PREFIX = "trainer-session-"


def external_id(session_id: str) -> str:
    return f"{EXTERNAL_PREFIX}{session_id}"


def event_body(session: dict[str, Any]) -> dict[str, Any]:
    env = workouts.environment(session)
    zwo = workouts.export(session, "zwo", env)
    variants = workouts.variants(session)
    other = "outdoor" if env == "indoor" else "indoor"
    note = (f"{'Rodillo' if env == 'indoor' else 'Exterior'}. Equivale a {variants[other]['duration_min']} min "
            f"en {'exterior' if env == 'indoor' else 'rodillo'} con la misma carga: las dos valen para el plan.")
    return {
        "category": "WORKOUT",
        "start_date_local": f"{session['date']}T00:00:00",
        "type": "VirtualRide" if env == "indoor" else "Ride",
        "name": str(session.get("title") or "Entreno")[:80],
        "description": f"{session.get('description') or ''}\n\n{note}\nCreado desde trAIner.".strip(),
        "external_id": external_id(session["id"]),
        "filename": workouts.file_name(session, "zwo"),
        "file_contents_base64": base64.b64encode(zwo).decode("ascii"),
    }


def body_hash(body: dict[str, Any]) -> str:
    keys = ("start_date_local", "type", "name", "description", "file_contents_base64")
    return hashlib.sha256("\x1f".join(str(body.get(k)) for k in keys).encode()).hexdigest()[:16]


def _session(row) -> dict[str, Any]:
    item = dict(row[6] or {})
    item.update(id=row[0], date=row[1].isoformat(), sport=row[2], session_type=row[3], status=row[4])
    item["_active"] = row[5]
    return item


def pending(owner: str, today: date, days: int = WINDOW_DAYS) -> dict[str, list[dict[str, Any]]]:
    with psycopg.connect(store.DATABASE_URL) as conn:
        conn.execute("SET TRANSACTION READ ONLY")
        rows = conn.execute(
            """SELECT s.id, s.session_date, s.sport, s.session_type, s.status, p.status = 'active', s.document
               FROM planned_sessions s JOIN training_plans p ON p.id = s.training_plan_id AND p.owner_id = s.owner_id
               WHERE s.owner_id = %s AND s.session_date >= %s
                 AND ((p.status = 'active' AND s.session_date <= %s) OR s.document ? 'intervals_event_id')
               ORDER BY s.session_date, s.sequence, s.id""",
            (owner, today, today + timedelta(days=days)),
        ).fetchall()
    upsert, delete = [], []
    for row in rows:
        session = _session(row)
        pushed = session.get("intervals_event_id")
        wanted = session["_active"] and session["status"] == "planned" and workouts.exportable(session) \
            and session["date"] <= (today + timedelta(days=days)).isoformat()
        if wanted:
            body = event_body(session)
            digest = body_hash(body)
            if digest != session.get("intervals_hash"):
                upsert.append({"session_id": session["id"], "hash": digest, "event": body})
        elif pushed and (not session["_active"] or session["status"] in {"planned", "skipped"}):
            delete.append({"session_id": session["id"], "event_id": str(pushed)})
    return {"upsert": upsert, "delete": delete}


def record(owner: str, pushed: list[dict[str, Any]], deleted: list[str]) -> dict[str, int]:
    """Remember what the Mac wrote to (or removed from) intervals.icu."""
    saved = removed = 0
    with psycopg.connect(store.DATABASE_URL) as conn:
        for item in pushed:
            event_id, digest, session_id = item.get("event_id"), item.get("hash"), item.get("session_id")
            if not all(isinstance(v, (str, int)) and str(v) for v in (event_id, digest, session_id)):
                continue
            changes = {"intervals_event_id": str(event_id), "intervals_hash": str(digest)[:64]}
            saved += conn.execute("UPDATE planned_sessions SET document = COALESCE(document, '{}'::jsonb) || %s "
                                  "WHERE owner_id = %s AND id = %s", (Jsonb(changes), owner, str(session_id))).rowcount
        for session_id in deleted:
            if not isinstance(session_id, str) or not session_id:
                continue
            removed += conn.execute("UPDATE planned_sessions SET document = document - 'intervals_event_id' - "
                                    "'intervals_hash' WHERE owner_id = %s AND id = %s", (owner, session_id)).rowcount
    return {"saved": saved, "removed": removed}
