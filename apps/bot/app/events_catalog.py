"""Shared catalogue of races/events and per-athlete goals (Stage 4).

Pure helpers (normalisation, validation, duplicate scoring) are kept free of
database access so they can be unit-tested; the repository functions take a
DATABASE_URL and use short transactions.
"""
from __future__ import annotations

import os
import re
import unicodedata
from datetime import date, timedelta
from difflib import SequenceMatcher
from typing import Any

import psycopg
from psycopg.rows import dict_row
from psycopg.types.json import Jsonb

DATABASE_URL = os.getenv("DATABASE_URL")

SPORTS = {
    "running", "trail", "cycling", "gravel", "mtb", "triathlon",
    "duathlon", "swimming", "hyrox", "other",
}
PRIORITIES = {"A", "B", "C"}
GOAL_STATUSES = {"active", "done", "cancelled"}
TARGET_KINDS = {"finish", "time", "position", "power", "other"}
SEARCH_LIMIT = 25
DUPLICATE_THRESHOLD = 0.72

EVENT_COLUMNS = (
    "id, name, sports, start_date, end_date, country, region, city, lat, lon, "
    "courses, website, source, external_id, visibility, created_by"
)


class EventValidationError(ValueError):
    pass


class GoalNotFound(LookupError):
    pass


def _database_url() -> str:
    if not DATABASE_URL:
        raise RuntimeError("DATABASE_URL is required for events")
    return DATABASE_URL


def normalize_text(value: str) -> str:
    """Lower-case, strip accents and punctuation, collapse spaces."""
    decomposed = unicodedata.normalize("NFKD", value or "")
    plain = "".join(ch for ch in decomposed if not unicodedata.combining(ch))
    plain = re.sub(r"[^a-z0-9]+", " ", plain.lower())
    return re.sub(r"\s+", " ", plain).strip()


def _clean_str(value: Any, field: str, max_len: int, required: bool = False) -> str | None:
    if value is None or (isinstance(value, str) and not value.strip()):
        if required:
            raise EventValidationError(f"{field} is required")
        return None
    if not isinstance(value, str):
        raise EventValidationError(f"{field} must be text")
    value = value.strip()
    if len(value) > max_len:
        raise EventValidationError(f"{field} is too long")
    return value


def _parse_date(value: Any, field: str, required: bool = False) -> date | None:
    if value in (None, ""):
        if required:
            raise EventValidationError(f"{field} is required")
        return None
    if isinstance(value, date):
        return value
    try:
        return date.fromisoformat(str(value))
    except ValueError as exc:
        raise EventValidationError(f"{field} must be YYYY-MM-DD") from exc


def _clean_courses(value: Any) -> list[dict]:
    if value in (None, ""):
        return []
    if not isinstance(value, list) or len(value) > 12:
        raise EventValidationError("courses must be a list of at most 12 items")
    courses = []
    for item in value:
        if not isinstance(item, dict):
            raise EventValidationError("each course must be an object")
        name = _clean_str(item.get("name"), "course name", 80, required=True)
        course: dict[str, Any] = {"name": name}
        for key, low, high in (("distance_km", 0.1, 1000), ("elevation_m", 0, 20000)):
            raw = item.get(key)
            if raw in (None, ""):
                continue
            try:
                number = float(raw)
            except (TypeError, ValueError) as exc:
                raise EventValidationError(f"{key} must be a number") from exc
            if not low <= number <= high:
                raise EventValidationError(f"{key} out of range")
            course[key] = round(number, 1)
        sport = item.get("sport")
        if sport is not None:
            if sport not in SPORTS:
                raise EventValidationError("unknown course sport")
            course["sport"] = sport
        courses.append(course)
    return courses


def validate_event(payload: dict, *, today: date | None = None) -> dict:
    """Validate a user-created event. Returns a clean dict ready to insert."""
    if not isinstance(payload, dict):
        raise EventValidationError("invalid event")
    name = _clean_str(payload.get("name"), "name", 200, required=True)
    if len(name) < 3:
        raise EventValidationError("name is too short")
    sports = payload.get("sports")
    if isinstance(sports, str):
        sports = [sports]
    if not isinstance(sports, list) or not sports or len(sports) > 6:
        raise EventValidationError("sports must list 1 to 6 sports")
    if any(sport not in SPORTS for sport in sports):
        raise EventValidationError("unknown sport")
    start = _parse_date(payload.get("start_date"), "start_date", required=True)
    end = _parse_date(payload.get("end_date"), "end_date")
    if end and end < start:
        raise EventValidationError("end_date is before start_date")
    today = today or date.today()
    if start < today - timedelta(days=366) or start > today + timedelta(days=3 * 366):
        raise EventValidationError("start_date must be within the last year or the next three")
    country = _clean_str(payload.get("country"), "country", 2)
    if country is not None:
        country = country.upper()
        if not re.fullmatch(r"[A-Z]{2}", country):
            raise EventValidationError("country must be an ISO code like ES")
    website = _clean_str(payload.get("website"), "website", 500)
    if website and not re.match(r"^https?://", website, re.I):
        raise EventValidationError("website must start with http:// or https://")
    lat, lon = payload.get("lat"), payload.get("lon")
    if (lat is None) != (lon is None):
        raise EventValidationError("lat and lon go together")
    if lat is not None:
        try:
            lat, lon = float(lat), float(lon)
        except (TypeError, ValueError) as exc:
            raise EventValidationError("lat/lon must be numbers") from exc
        if not (-90 <= lat <= 90 and -180 <= lon <= 180):
            raise EventValidationError("lat/lon out of range")
    visibility = payload.get("visibility", "public")
    if visibility not in {"public", "private"}:
        raise EventValidationError("visibility must be public or private")
    return {
        "name": name,
        "sports": list(dict.fromkeys(sports)),
        "start_date": start,
        "end_date": end,
        "country": country,
        "region": _clean_str(payload.get("region"), "region", 100),
        "city": _clean_str(payload.get("city"), "city", 100),
        "lat": lat,
        "lon": lon,
        "courses": _clean_courses(payload.get("courses")),
        "website": website,
        "visibility": visibility,
    }


def _tokens(text: str) -> set[str]:
    stop = {"de", "del", "la", "el", "los", "las", "y", "the", "of", "a"}
    return {token for token in normalize_text(text).split() if token not in stop and not token.isdigit()}


def name_similarity(left: str, right: str) -> float:
    a, b = normalize_text(left), normalize_text(right)
    if not a or not b:
        return 0.0
    ratio = SequenceMatcher(None, a, b).ratio()
    ta, tb = _tokens(left), _tokens(right)
    overlap = len(ta & tb) / min(len(ta), len(tb)) if ta and tb else 0.0
    return max(ratio, overlap)


def duplicate_score(candidate: dict, existing: dict) -> float:
    """0..1 likelihood that two events are the same race."""
    start_a, start_b = candidate["start_date"], existing["start_date"]
    if isinstance(start_b, str):
        start_b = date.fromisoformat(start_b)
    gap = abs((start_a - start_b).days)
    if gap > 3:
        return 0.0
    score = name_similarity(candidate["name"], existing["name"])
    if gap:
        score -= 0.1 * gap
    if candidate.get("country") and existing.get("country") and candidate["country"] != existing["country"]:
        score -= 0.3
    if set(candidate.get("sports") or []) & set(existing.get("sports") or []):
        score += 0.05
    return max(0.0, min(1.0, score))


def _visible_clause() -> str:
    return "(visibility = 'public' OR created_by = %(owner)s)"


def _serialize_event(row: dict) -> dict:
    out = dict(row)
    out["id"] = str(out["id"])
    for key in ("start_date", "end_date"):
        if out.get(key) is not None:
            out[key] = out[key].isoformat()
    out["mine"] = out.pop("created_by", None) == out.pop("_owner", None)
    return out


def search_events(
    owner_id: str, *, q: str = "", sport: str | None = None, date_from: date | None = None,
    date_to: date | None = None, country: str | None = None, limit: int = SEARCH_LIMIT,
) -> list[dict]:
    """Search visible events by accent-insensitive text, sport, dates and country."""
    params: dict[str, Any] = {"owner": owner_id, "limit": max(1, min(limit, SEARCH_LIMIT))}
    where = [_visible_clause()]
    terms = normalize_text(q).split()[:6]
    for index, term in enumerate(terms):
        key = f"t{index}"
        params[key] = f"%{term}%"
        where.append(f"name_search LIKE %({key})s")
    if sport:
        if sport not in SPORTS:
            raise EventValidationError("unknown sport")
        params["sport"] = sport
        where.append("%(sport)s = ANY(sports)")
    params["from"] = date_from or date.today()
    where.append("COALESCE(end_date, start_date) >= %(from)s")
    if date_to:
        params["to"] = date_to
        where.append("start_date <= %(to)s")
    if country:
        params["country"] = country.upper()
        where.append("country = %(country)s")
    query = (
        f"SELECT {EVENT_COLUMNS}, %(owner)s AS _owner FROM sport_events WHERE "
        + " AND ".join(where)
        + " ORDER BY start_date, name LIMIT %(limit)s"
    )
    with psycopg.connect(_database_url(), row_factory=dict_row) as conn:
        rows = conn.execute(query, params).fetchall()
    return [_serialize_event(row) for row in rows]


def find_duplicates(owner_id: str, event: dict) -> list[dict]:
    with psycopg.connect(_database_url(), row_factory=dict_row) as conn:
        rows = conn.execute(
            f"SELECT {EVENT_COLUMNS}, %(owner)s AS _owner FROM sport_events "
            f"WHERE {_visible_clause()} AND start_date BETWEEN %(lo)s AND %(hi)s",
            {"owner": owner_id, "lo": event["start_date"] - timedelta(days=3),
             "hi": event["start_date"] + timedelta(days=3)},
        ).fetchall()
    scored = [(duplicate_score(event, row), row) for row in rows]
    scored = [item for item in scored if item[0] >= DUPLICATE_THRESHOLD]
    scored.sort(key=lambda item: item[0], reverse=True)
    return [{**_serialize_event(row), "similarity": round(score, 2)} for score, row in scored[:5]]


def create_event(owner_id: str, payload: dict, *, force: bool = False) -> dict:
    """Create a user event, or return likely duplicates unless force=True."""
    event = validate_event(payload)
    if not force:
        duplicates = find_duplicates(owner_id, event)
        if duplicates:
            return {"created": False, "duplicates": duplicates}
    with psycopg.connect(_database_url(), row_factory=dict_row) as conn:
        row = conn.execute(
            f"""
            INSERT INTO sport_events (name, name_search, sports, start_date, end_date, country,
                region, city, lat, lon, courses, website, source, visibility, created_by)
            VALUES (%(name)s, %(name_search)s, %(sports)s, %(start_date)s, %(end_date)s, %(country)s,
                %(region)s, %(city)s, %(lat)s, %(lon)s, %(courses)s, %(website)s, 'user',
                %(visibility)s, %(owner)s)
            RETURNING {EVENT_COLUMNS}, %(owner)s AS _owner
            """,
            {**event, "name_search": normalize_text(event["name"]), "courses": Jsonb(event["courses"]),
             "owner": owner_id},
        ).fetchone()
    return {"created": True, "event": _serialize_event(row)}


def upsert_external_event(owner_id: str, source: str, external_id: str, payload: dict) -> dict:
    """Insert or refresh an event imported from a provider (e.g. intervals.icu)."""
    if source not in {"intervals", "open_data"}:
        raise EventValidationError("unknown source")
    external_id = _clean_str(external_id, "external_id", 120, required=True)
    event = validate_event(payload)
    with psycopg.connect(_database_url(), row_factory=dict_row) as conn:
        row = conn.execute(
            f"""
            INSERT INTO sport_events (name, name_search, sports, start_date, end_date, country,
                region, city, lat, lon, courses, website, source, external_id, visibility, created_by)
            VALUES (%(name)s, %(name_search)s, %(sports)s, %(start_date)s, %(end_date)s, %(country)s,
                %(region)s, %(city)s, %(lat)s, %(lon)s, %(courses)s, %(website)s, %(source)s,
                %(external_id)s, %(visibility)s, %(owner)s)
            ON CONFLICT (source, external_id) WHERE external_id IS NOT NULL DO UPDATE SET
                name = EXCLUDED.name, name_search = EXCLUDED.name_search, sports = EXCLUDED.sports,
                start_date = EXCLUDED.start_date, end_date = EXCLUDED.end_date,
                country = COALESCE(EXCLUDED.country, sport_events.country),
                region = COALESCE(EXCLUDED.region, sport_events.region),
                city = COALESCE(EXCLUDED.city, sport_events.city),
                lat = COALESCE(EXCLUDED.lat, sport_events.lat),
                lon = COALESCE(EXCLUDED.lon, sport_events.lon),
                courses = CASE WHEN EXCLUDED.courses = '[]'::jsonb THEN sport_events.courses ELSE EXCLUDED.courses END,
                website = COALESCE(EXCLUDED.website, sport_events.website),
                updated_at = now()
            RETURNING {EVENT_COLUMNS}, %(owner)s AS _owner
            """,
            {**event, "name_search": normalize_text(event["name"]), "courses": Jsonb(event["courses"]),
             "source": source, "external_id": external_id, "owner": owner_id},
        ).fetchone()
    return _serialize_event(row)


# ---------------------------------------------------------------- goals

def validate_target(value: Any) -> dict:
    if value in (None, ""):
        return {"kind": "finish"}
    if not isinstance(value, dict) or value.get("kind") not in TARGET_KINDS:
        raise EventValidationError("target.kind must be finish, time, position, power or other")
    kind = value["kind"]
    target: dict[str, Any] = {"kind": kind}
    raw = value.get("value")
    if kind == "finish":
        return target
    if raw in (None, ""):
        raise EventValidationError("target.value is required")
    if kind == "time":
        if not isinstance(raw, str) or not re.fullmatch(r"\d{1,3}:[0-5]\d(:[0-5]\d)?", raw.strip()):
            raise EventValidationError("time target must be H:MM or H:MM:SS")
        target["value"] = raw.strip()
    elif kind in {"position", "power"}:
        try:
            number = int(raw)
        except (TypeError, ValueError) as exc:
            raise EventValidationError("target.value must be a whole number") from exc
        if not 1 <= number <= (100000 if kind == "position" else 2500):
            raise EventValidationError("target.value out of range")
        target["value"] = number
    else:
        target["value"] = _clean_str(raw, "target.value", 120, required=True)
    return target


def _serialize_goal(row: dict) -> dict:
    goal = {
        "id": str(row["goal_id"]),
        "priority": row["priority"],
        "course_name": row["course_name"],
        "target": row["target"],
        "status": row["status"],
        "notes": row["notes"],
        "intervals_export": row["intervals_export"],
        "intervals_event_id": row["intervals_event_id"],
    }
    event = {key: row[key] for key in EVENT_COLUMNS.replace(" ", "").split(",")}
    event["_owner"] = row["owner_id"]
    goal["event"] = _serialize_event(event)
    return goal


_GOAL_SELECT = (
    "SELECT g.id AS goal_id, g.owner_id, g.priority, g.course_name, g.target, g.status, g.notes, "
    "g.intervals_export, g.intervals_event_id, "
    + ", ".join(f"e.{column.strip()}" for column in EVENT_COLUMNS.split(","))
    + " FROM athlete_goals g JOIN sport_events e ON e.id = g.event_id "
)


def list_goals(owner_id: str, *, include_past: bool = False) -> list[dict]:
    where = "g.owner_id = %(owner)s"
    if not include_past:
        where += " AND g.status = 'active' AND COALESCE(e.end_date, e.start_date) >= %(today)s"
    with psycopg.connect(_database_url(), row_factory=dict_row) as conn:
        rows = conn.execute(
            _GOAL_SELECT + f"WHERE {where} ORDER BY e.start_date",
            {"owner": owner_id, "today": date.today()},
        ).fetchall()
    return [_serialize_goal(row) for row in rows]


def _goal_by_id(conn, owner_id: str, goal_id: str) -> dict:
    row = conn.execute(
        _GOAL_SELECT + "WHERE g.owner_id = %(owner)s AND g.id = %(id)s",
        {"owner": owner_id, "id": goal_id},
    ).fetchone()
    if row is None:
        raise GoalNotFound(goal_id)
    return row


def _clean_goal_fields(payload: dict, event_courses: list | None = None) -> dict:
    fields: dict[str, Any] = {}
    if "priority" in payload:
        if payload["priority"] not in PRIORITIES:
            raise EventValidationError("priority must be A, B or C")
        fields["priority"] = payload["priority"]
    if "course_name" in payload:
        course = _clean_str(payload["course_name"], "course_name", 80)
        if course and event_courses and course not in {c.get("name") for c in event_courses}:
            raise EventValidationError("course_name is not one of the event's courses")
        fields["course_name"] = course
    if "target" in payload:
        fields["target"] = Jsonb(validate_target(payload["target"]))
    if "notes" in payload:
        fields["notes"] = _clean_str(payload["notes"], "notes", 1000)
    if "status" in payload:
        if payload["status"] not in GOAL_STATUSES:
            raise EventValidationError("status must be active, done or cancelled")
        fields["status"] = payload["status"]
    if "export_to_intervals" in payload:
        if payload["export_to_intervals"] is not True:
            raise EventValidationError("export_to_intervals only accepts true (an explicit confirmation)")
        fields["intervals_export"] = "pending"
    return fields


def create_goal(owner_id: str, payload: dict) -> dict:
    if not isinstance(payload, dict) or not isinstance(payload.get("event_id"), str):
        raise EventValidationError("event_id is required")
    with psycopg.connect(_database_url(), row_factory=dict_row) as conn:
        event = conn.execute(
            f"SELECT id, courses, start_date FROM sport_events WHERE id = %(id)s AND {_visible_clause()}",
            {"id": payload["event_id"], "owner": owner_id},
        ).fetchone()
        if event is None:
            raise GoalNotFound(payload["event_id"])
        fields = {"priority": "A", "target": Jsonb({"kind": "finish"})}
        fields.update(_clean_goal_fields({k: v for k, v in payload.items() if k != "status"}, event["courses"]))
        existing = conn.execute(
            "SELECT id FROM athlete_goals WHERE owner_id = %s AND event_id = %s AND status = 'active'",
            (owner_id, event["id"]),
        ).fetchone()
        if existing:
            raise EventValidationError("this event is already an active goal")
        columns = ", ".join(fields)
        values = ", ".join(f"%({key})s" for key in fields)
        goal_id = conn.execute(
            f"INSERT INTO athlete_goals (owner_id, event_id, {columns}) "
            f"VALUES (%(owner)s, %(event)s, {values}) RETURNING id",
            {**fields, "owner": owner_id, "event": event["id"]},
        ).fetchone()["id"]
        return _serialize_goal(_goal_by_id(conn, owner_id, goal_id))


def update_goal(owner_id: str, goal_id: str, payload: dict) -> dict:
    if not isinstance(payload, dict) or not payload:
        raise EventValidationError("nothing to update")
    with psycopg.connect(_database_url(), row_factory=dict_row) as conn:
        current = _goal_by_id(conn, owner_id, goal_id)
        fields = _clean_goal_fields(payload, current["courses"])
        if not fields:
            raise EventValidationError("nothing to update")
        if fields.get("intervals_export") == "pending" and current["intervals_export"] == "exported":
            fields.pop("intervals_export")
            if not fields:
                return _serialize_goal(current)
        assignments = ", ".join(f"{key} = %({key})s" for key in fields)
        conn.execute(
            f"UPDATE athlete_goals SET {assignments}, updated_at = now() "
            "WHERE owner_id = %(owner)s AND id = %(id)s",
            {**fields, "owner": owner_id, "id": goal_id},
        )
        return _serialize_goal(_goal_by_id(conn, owner_id, goal_id))


# ------------------------------------------- intervals.icu export queue (Mac sync)

def pending_intervals_exports(owner_id: str) -> list[dict]:
    """Goals the athlete confirmed for export; the local sync writes them to intervals."""
    with psycopg.connect(_database_url(), row_factory=dict_row) as conn:
        rows = conn.execute(
            _GOAL_SELECT + "WHERE g.owner_id = %(owner)s AND g.status = 'active' "
            "AND g.intervals_export = 'pending' ORDER BY e.start_date",
            {"owner": owner_id},
        ).fetchall()
    return [_serialize_goal(row) for row in rows]


def record_intervals_export(owner_id: str, goal_id: str, *, ok: bool, intervals_event_id: str | None) -> dict:
    with psycopg.connect(_database_url(), row_factory=dict_row) as conn:
        current = _goal_by_id(conn, owner_id, goal_id)
        if current["intervals_export"] != "pending":
            raise EventValidationError("goal is not pending export")
        event_id = _clean_str(intervals_event_id, "intervals_event_id", 64) if ok else None
        if ok and not event_id:
            raise EventValidationError("intervals_event_id is required")
        conn.execute(
            "UPDATE athlete_goals SET intervals_export = %s, intervals_event_id = COALESCE(%s, intervals_event_id), "
            "updated_at = now() WHERE owner_id = %s AND id = %s",
            ("exported" if ok else "failed", event_id, owner_id, goal_id),
        )
        return _serialize_goal(_goal_by_id(conn, owner_id, goal_id))


def import_intervals_race(owner_id: str, race: dict) -> dict:
    """Import a RACE_A/B/C event from the athlete's intervals calendar as event + goal."""
    if not isinstance(race, dict):
        raise EventValidationError("invalid race")
    priority = {"RACE_A": "A", "RACE_B": "B", "RACE_C": "C"}.get(race.get("category"))
    if priority is None:
        raise EventValidationError("category must be RACE_A, RACE_B or RACE_C")
    calendar_id = _clean_str(str(race.get("id") or ""), "id", 64, required=True)
    with psycopg.connect(_database_url(), row_factory=dict_row) as conn:
        # A race we exported ourselves comes back on the next import: keep the original goal.
        own = conn.execute(
            "SELECT id FROM athlete_goals WHERE owner_id = %s AND intervals_event_id = %s AND status = 'active'",
            (owner_id, calendar_id),
        ).fetchone()
        if own:
            conn.execute("UPDATE athlete_goals SET priority = %s, updated_at = now() WHERE id = %s",
                         (priority, own["id"]))
            return _serialize_goal(_goal_by_id(conn, owner_id, own["id"]))
    shared_id = race.get("shared_event_id")
    external_id = f"shared:{shared_id}" if shared_id else f"calendar:{owner_id}:{calendar_id}"
    event = upsert_external_event(owner_id, "intervals", external_id, {
        "name": race.get("name"),
        "sports": race.get("sports") or ["other"],
        "start_date": str(race.get("start_date_local") or "")[:10],
        "country": race.get("country"),
        "region": race.get("region"),
        "city": race.get("city"),
        "lat": race.get("lat"),
        "lon": race.get("lon"),
        "website": race.get("website"),
        "courses": race.get("courses") or [],
        "visibility": "public" if shared_id else "private",
    })
    with psycopg.connect(_database_url(), row_factory=dict_row) as conn:
        existing = conn.execute(
            "SELECT id FROM athlete_goals WHERE owner_id = %s AND event_id = %s AND status = 'active'",
            (owner_id, event["id"]),
        ).fetchone()
        if existing:
            conn.execute(
                "UPDATE athlete_goals SET priority = %s, intervals_export = 'exported', "
                "intervals_event_id = %s, updated_at = now() WHERE id = %s",
                (priority, calendar_id, existing["id"]),
            )
            goal_id = existing["id"]
        else:
            goal_id = conn.execute(
                "INSERT INTO athlete_goals (owner_id, event_id, priority, intervals_export, intervals_event_id) "
                "VALUES (%s, %s, %s, 'exported', %s) RETURNING id",
                (owner_id, event["id"], priority, calendar_id),
            ).fetchone()["id"]
        return _serialize_goal(_goal_by_id(conn, owner_id, goal_id))


EVENT_EDITABLE = ("name", "sports", "start_date", "end_date", "country", "region", "city", "lat", "lon",
                  "courses", "website", "visibility")


def update_event(owner_id: str, event_id: str, payload: dict) -> dict:
    """Edit an event the athlete created. Imported events (intervals, open data) are not editable here."""
    if not isinstance(payload, dict) or not payload:
        raise EventValidationError("nothing to update")
    with psycopg.connect(_database_url(), row_factory=dict_row) as conn:
        current = conn.execute(
            f"SELECT {EVENT_COLUMNS} FROM sport_events WHERE id = %(id)s AND created_by = %(owner)s "
            "AND source = 'user' FOR UPDATE",
            {"id": event_id, "owner": owner_id},
        ).fetchone()
        if current is None:
            raise GoalNotFound(event_id)
        merged = {key: current[key] for key in EVENT_EDITABLE}
        for key in ("start_date", "end_date"):
            if merged[key] is not None:
                merged[key] = merged[key].isoformat()
        merged.update({key: value for key, value in payload.items() if key in EVENT_EDITABLE})
        event = validate_event(merged)
        conn.execute(
            """
            UPDATE sport_events SET name = %(name)s, name_search = %(name_search)s, sports = %(sports)s,
                start_date = %(start_date)s, end_date = %(end_date)s, country = %(country)s, region = %(region)s,
                city = %(city)s, lat = %(lat)s, lon = %(lon)s, courses = %(courses)s, website = %(website)s,
                visibility = %(visibility)s, updated_at = now()
            WHERE id = %(id)s
            """,
            {**event, "name_search": normalize_text(event["name"]), "courses": Jsonb(event["courses"]), "id": event_id},
        )
        # Keep goals pointing at a course that still exists.
        names = [c["name"] for c in event["courses"]]
        conn.execute(
            "UPDATE athlete_goals SET course_name = %s, updated_at = now() WHERE event_id = %s "
            "AND course_name IS NOT NULL AND NOT (course_name = ANY(%s))",
            (names[0] if len(names) == 1 else None, event_id, names),
        )
        row = conn.execute(f"SELECT {EVENT_COLUMNS}, %(owner)s AS _owner FROM sport_events WHERE id = %(id)s",
                           {"id": event_id, "owner": owner_id}).fetchone()
    return _serialize_event(row)
