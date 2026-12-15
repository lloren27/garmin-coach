"""Persist normalized activities using the sync's audited provider identities."""
from __future__ import annotations

import hashlib
import itertools
import json
import math
import os
import uuid
from collections import Counter
from dataclasses import dataclass
from datetime import date, datetime, timezone
from pathlib import Path
from typing import Any, Callable, Iterator

import psycopg
from psycopg.types.json import Jsonb

DATABASE_URL = os.getenv("DATABASE_URL")
MIGRATION = Path(__file__).resolve().parents[1] / "migrations" / "20261130_create_activities.sql"
BACKFILL_STATEMENT_TIMEOUT_MS = 30 * 1000
BACKFILL_LOCK_TIMEOUT_MS = 5 * 1000
BACKFILL_IDLE_TIMEOUT_MS = 60 * 1000
ACTIVITY_CANDIDATE_LIMIT = 100


def _database_url() -> str:
    if not DATABASE_URL:
        raise RuntimeError("DATABASE_URL is required for activities")
    return DATABASE_URL


def _backfill_connection_options(database_url: str) -> str:
    existing = psycopg.conninfo.conninfo_to_dict(database_url).get("options", "").strip()
    timeouts = (
        f"-c statement_timeout={BACKFILL_STATEMENT_TIMEOUT_MS} "
        f"-c lock_timeout={BACKFILL_LOCK_TIMEOUT_MS} "
        f"-c idle_in_transaction_session_timeout={BACKFILL_IDLE_TIMEOUT_MS}"
    )
    return f"{existing} {timeouts}".strip()


def ensure_activity_schema(
    *, connection_callback: Callable[[Any], None] | None = None,
    progress_callback: Callable[[], None] | None = None,
) -> None:
    with psycopg.connect(_database_url()) as conn:
        if connection_callback:
            connection_callback(conn)
        if progress_callback:
            progress_callback()
        conn.execute(MIGRATION.read_text(encoding="utf-8"))
        if progress_callback:
            progress_callback()


def _timestamp(value: str | datetime) -> datetime:
    if isinstance(value, str):
        value = datetime.fromisoformat(value.replace("Z", "+00:00"))
    if value.tzinfo is None:
        raise ValueError("timezone-aware timestamp required")
    return value.astimezone(timezone.utc)


def _identities(item: dict[str, Any]) -> list[tuple[str, str]]:
    records = list(item.get("source_records") or [])
    records.append({"source": item.get("source"),
                    "source_activity_id": item.get("source_activity_id") or item.get("id")})
    result = set()
    for record in records:
        if not isinstance(record, dict):
            continue
        source = str(record.get("source") or "").strip().lower()
        source_id = str(record.get("source_activity_id") or "").strip()
        if source and source_id:
            result.add((source, source_id))
    return sorted(result)


def _activity_date(item: dict[str, Any]) -> date:
    return date.fromisoformat(str(item.get("local_date") or item.get("date")))


def _started_at(item: dict[str, Any]) -> datetime | None:
    raw = item.get("started_at_utc")
    return _timestamp(raw) if raw else None


def _activity_list(document: Any) -> Iterator[dict[str, Any]]:
    if not isinstance(document, dict):
        return
    payload = document.get("payload")
    summary = payload.get("summary") if isinstance(payload, dict) else None
    rows = summary.get("activities") if isinstance(summary, dict) else None
    if isinstance(rows, list):
        for row in rows:
            if isinstance(row, dict):
                yield row


def upsert_activities(
    owner_id: str, activities: list[dict[str, Any]], seen_at: str | datetime,
    *, connection_callback: Callable[[Any], None] | None = None,
    progress_callback: Callable[[], None] | None = None,
) -> dict[str, int]:
    """Upsert one snapshot; never merge two previously distinct activities."""
    if not owner_id:
        raise ValueError("owner_id is required")
    seen_at = _timestamp(seen_at)
    counts = {"inserted": 0, "updated": 0, "linked": 0, "conflicts": 0, "skipped": 0}
    database_url = _database_url()
    connect_options = {"options": _backfill_connection_options(database_url)} if connection_callback else {}
    with psycopg.connect(database_url, **connect_options) as conn:
        if connection_callback:
            connection_callback(conn)
        with conn.transaction():
            if progress_callback:
                progress_callback()
            conn.execute("select pg_advisory_xact_lock(hashtextextended(%s, 0))", ("activity:" + owner_id,))
            for item in activities:
                if progress_callback:
                    progress_callback()
                if not isinstance(item, dict):
                    counts["skipped"] += 1
                    continue
                identities = _identities(item)
                try:
                    day = _activity_date(item)
                    started_at = _started_at(item)
                    sport = str(item.get("sport") or "").strip()
                except ValueError:
                    counts["skipped"] += 1
                    continue
                if not identities or not sport:
                    counts["skipped"] += 1
                    continue
                matched = set()
                for source, source_id in identities:
                    row = conn.execute(
                        "select activity_id from activity_source_records "
                        "where owner_id=%s and source=%s and source_activity_id=%s",
                        (owner_id, source, source_id),
                    ).fetchone()
                    if row:
                        matched.add(row[0])
                if len(matched) > 1:
                    activity_ids = sorted(str(value) for value in matched)
                    fingerprint = hashlib.sha256(json.dumps(
                        [owner_id, activity_ids, identities], separators=(",", ":")
                    ).encode()).hexdigest()
                    conn.execute(
                        "insert into activity_conflicts(id, owner_id, fingerprint, activity_ids, source_records) "
                        "values (%s,%s,%s,%s,%s) on conflict(owner_id, fingerprint) do nothing",
                        (str(uuid.uuid4()), owner_id, fingerprint, activity_ids,
                         Jsonb([{"source": source, "source_activity_id": source_id} for source, source_id in identities])),
                    )
                    counts["conflicts"] += 1
                    continue
                if matched:
                    activity_id = next(iter(matched))
                    last_seen, stored_day, stored_start, stored_sport, stored_document = conn.execute(
                        "select last_seen_at, activity_date, started_at_utc, sport, document "
                        "from activities where owner_id=%s and id=%s for update",
                        (owner_id, activity_id),
                    ).fetchone()
                    if seen_at > last_seen or (
                        seen_at == last_seen and
                        (day, started_at, sport, item) !=
                        (stored_day, stored_start, stored_sport, stored_document)
                    ):
                        conn.execute(
                            "update activities set activity_date=%s, started_at_utc=%s, sport=%s, "
                            "document=%s, last_seen_at=%s, updated_at=now() where owner_id=%s and id=%s",
                            (day, started_at, sport, Jsonb(item), seen_at, owner_id, activity_id),
                        )
                        counts["updated"] += 1
                else:
                    activity_id = uuid.uuid4()
                    conn.execute(
                        "insert into activities(id, owner_id, activity_date, started_at_utc, sport, document, last_seen_at) "
                        "values (%s,%s,%s,%s,%s,%s,%s)",
                        (activity_id, owner_id, day, started_at, sport, Jsonb(item), seen_at),
                    )
                    counts["inserted"] += 1
                for source, source_id in identities:
                    if progress_callback:
                        progress_callback()
                    inserted = conn.execute(
                        "insert into activity_source_records(owner_id, source, source_activity_id, activity_id) "
                        "values (%s,%s,%s,%s) on conflict do nothing returning activity_id",
                        (owner_id, source, source_id, activity_id),
                    ).fetchone()
                    if inserted:
                        counts["linked"] += 1
    return counts


def read_activity_range(owner_id: str, start: date, end_exclusive: date) -> list[dict[str, Any]]:
    """Read an owner's persisted activities in a half-open date range."""
    if not owner_id:
        raise ValueError("owner_id is required")
    if start >= end_exclusive:
        raise ValueError("activity range must be non-empty")
    with psycopg.connect(_database_url()) as conn:
        rows = conn.execute(
            "select a.id, a.activity_date, a.started_at_utc, a.sport, a.document, a.last_seen_at, "
            "exists (select 1 from activity_conflicts c "
            "where c.owner_id=a.owner_id and a.id=any(c.activity_ids)) as has_conflict "
            "from activities a where a.owner_id=%s and a.activity_date >= %s and a.activity_date < %s "
            "order by a.activity_date desc, a.started_at_utc desc nulls last, a.id desc",
            (owner_id, start, end_exclusive),
        ).fetchall()
    return [
        {
            "id": str(row[0]), "activity_date": row[1], "started_at_utc": row[2],
            "sport": row[3], "document": row[4], "last_seen_at": row[5],
            "has_conflict": row[6],
        }
        for row in rows
    ]


def _activity_row(row: tuple[Any, ...]) -> dict[str, Any]:
    result = {
        "id": str(row[0]), "activity_date": row[1], "started_at_utc": row[2],
        "sport": row[3], "document": row[4], "last_seen_at": row[5],
        "has_conflict": row[6],
    }
    if len(row) > 7:
        result["sources"] = list(row[7])
    return result


def read_activity_month(
    owner_id: str, start: date, end_exclusive: date, sport: str | None,
    limit: int, offset: int,
) -> dict[str, Any]:
    """Read a monthly page and its complete filtered aggregates from one snapshot."""
    if not owner_id:
        raise ValueError("owner_id is required")
    if start >= end_exclusive:
        raise ValueError("activity range must be non-empty")
    if sport not in {None, "running", "cycling", "strength", "swimming", "other"}:
        raise ValueError("unsupported activity sport")
    if not 1 <= limit <= 100 or offset < 0:
        raise ValueError("invalid activity pagination")

    conditions = ["a.owner_id=%s", "a.activity_date >= %s", "a.activity_date < %s"]
    params: list[Any] = [owner_id, start, end_exclusive]
    if sport == "other":
        conditions.append("a.sport <> ALL(%s)")
        params.append(["running", "cycling", "strength", "swimming"])
    elif sport is not None:
        conditions.append("a.sport=%s")
        params.append(sport)
    where_clause = " and ".join(conditions)
    select_columns = (
        "a.id, a.activity_date, a.started_at_utc, a.sport, a.document, a.last_seen_at, "
        "exists (select 1 from activity_conflicts c "
        "where c.owner_id=a.owner_id and a.id=any(c.activity_ids)) as has_conflict"
    )
    with psycopg.connect(_database_url()) as conn:
        conn.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ READ ONLY")
        page_rows = conn.execute(
            f"select {select_columns} from activities a where {where_clause} "
            "order by a.activity_date desc, a.started_at_utc desc nulls last, a.id desc "
            "limit %s offset %s",
            (*params, limit, offset),
        ).fetchall()
        total = conn.execute(
            f"select count(*) from activities a where {where_clause}", params,
        ).fetchone()[0]
        aggregate_rows = conn.execute(
            f"select {select_columns} from activities a where {where_clause} "
            "order by a.activity_date desc, a.started_at_utc desc nulls last, a.id desc",
            params,
        ).fetchall()
    return {
        "items": [_activity_row(row) for row in page_rows],
        "total": total,
        "aggregate_rows": [_activity_row(row) for row in aggregate_rows],
    }


def read_activity_detail(owner_id: str, activity_id: uuid.UUID) -> dict[str, Any] | None:
    """Read one activity and its provider names, always scoped to its owner."""
    if not owner_id:
        raise ValueError("owner_id is required")
    with psycopg.connect(_database_url()) as conn:
        conn.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ READ ONLY")
        row = conn.execute(
            "select a.id, a.activity_date, a.started_at_utc, a.sport, a.document, a.last_seen_at, "
            "exists (select 1 from activity_conflicts c "
            "where c.owner_id=a.owner_id and a.id=any(c.activity_ids)) as has_conflict "
            "from activities a where a.owner_id=%s and a.id=%s",
            (owner_id, activity_id),
        ).fetchone()
        if row is None:
            return None
        sources = conn.execute(
            "select distinct source from activity_source_records "
            "where owner_id=%s and activity_id=%s order by source",
            (owner_id, activity_id),
        ).fetchall()
    result = _activity_row(row)
    result["sources"] = [source[0] for source in sources]
    return result


def read_activity_identity_candidates(
    owner_id: str, start_date: date, end_date_exclusive: date, sport: str,
) -> dict[str, Any]:
    """Return owner-scoped activity references and exact provider identities."""
    if not owner_id:
        raise ValueError("owner_id is required")
    if (type(start_date) is not date or type(end_date_exclusive) is not date
            or start_date >= end_date_exclusive or (end_date_exclusive - start_date).days > 31
            or sport not in {"running", "cycling"}):
        raise ValueError("unsupported activity lookup")
    with psycopg.connect(_database_url()) as conn:
        conn.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ READ ONLY")
        rows = conn.execute(
            "SELECT a.id, a.activity_date, a.started_at_utc, a.sport, a.document, "
            "EXISTS (SELECT 1 FROM activity_conflicts c "
            "WHERE c.owner_id=a.owner_id AND a.id=ANY(c.activity_ids)), "
            "COALESCE(jsonb_agg(jsonb_build_object('source', r.source, "
            "'source_activity_id', r.source_activity_id) ORDER BY r.source, r.source_activity_id) "
            "FILTER (WHERE r.source IS NOT NULL), '[]'::jsonb) "
            "FROM activities a LEFT JOIN activity_source_records r "
            "ON r.owner_id=a.owner_id AND r.activity_id=a.id "
            "WHERE a.owner_id=%s AND a.activity_date >= %s AND a.activity_date < %s AND a.sport=%s "
            "GROUP BY a.id, a.activity_date, a.started_at_utc, a.sport, a.document "
            "ORDER BY a.started_at_utc, a.id LIMIT %s",
            (owner_id, start_date, end_date_exclusive, sport, ACTIVITY_CANDIDATE_LIMIT + 1),
        ).fetchall()

    activities = []
    for activity_id, activity_day, started_at, activity_sport, document, has_conflict, identities in rows:
        if isinstance(document, str):
            document = json.loads(document)
        document = document if isinstance(document, dict) else {}
        if isinstance(identities, str):
            identities = json.loads(identities)
        safe_sources = [
            {"source": str(item["source"]), "source_activity_id": str(item["source_activity_id"])}
            for item in identities or []
            if isinstance(item, dict) and item.get("source") and item.get("source_activity_id")
        ]
        summary = {}
        for output, key in (("distance_km", "km"), ("duration_s", "duration_s"),
                            ("avg_hr", "avg_hr"), ("max_hr", "max_hr"),
                            ("avg_power", "avg_power"), ("normalized_power", "normalized_power")):
            value = document.get(key)
            if isinstance(value, (int, float)) and not isinstance(value, bool):
                try:
                    if math.isfinite(float(value)) and value >= 0:
                        summary[output] = value
                except (OverflowError, TypeError, ValueError):
                    continue
        activities.append({
            "activity_ref": str(activity_id),
            "date": activity_day.isoformat(),
            "started_at": started_at.isoformat() if started_at is not None else None,
            "sport": activity_sport,
            "has_conflict": bool(has_conflict),
            "summary": summary,
            "source_records": safe_sources,
        })
    truncated = len(activities) > ACTIVITY_CANDIDATE_LIMIT
    return {"activities": activities[:ACTIVITY_CANDIDATE_LIMIT], "truncated": truncated}


@dataclass
class _SimulatedActivity:
    activity_date: date
    started_at_utc: datetime | None
    sport: str
    document_digest: str
    last_seen_at: datetime


class _BackfillSimulator:
    def __init__(self, result: dict[str, Any]) -> None:
        self.result = result
        self.activities: dict[int, _SimulatedActivity] = {}
        self.activity_by_identity: dict[tuple[str, str], int] = {}
        self.next_activity_id = 0

    def apply(self, item: dict[str, Any], seen_at: datetime) -> None:
        identities = _identities(item)
        try:
            day = _activity_date(item)
            started_at = _started_at(item)
            sport = str(item.get("sport") or "").strip()
            seen_at = _timestamp(seen_at)
        except ValueError:
            return
        if not identities or not sport:
            return

        matched = {self.activity_by_identity[identity] for identity in identities
                   if identity in self.activity_by_identity}
        if len(matched) > 1:
            self.result["would_conflict"] += 1
            return

        if matched:
            activity_id = next(iter(matched))
            current = self.activities[activity_id]
            document_digest = _document_digest(item)
            if seen_at > current.last_seen_at or (
                seen_at == current.last_seen_at and
                (day, started_at, sport, document_digest) !=
                (current.activity_date, current.started_at_utc, current.sport, current.document_digest)
            ):
                current.activity_date = day
                current.started_at_utc = started_at
                current.sport = sport
                current.document_digest = document_digest
                current.last_seen_at = seen_at
            for identity in identities:
                if identity not in self.activity_by_identity:
                    self.activity_by_identity[identity] = activity_id
                    self.result["would_link"] += 1
            return

        activity_id = self.next_activity_id
        self.next_activity_id += 1
        self.activities[activity_id] = _SimulatedActivity(
            day, started_at, sport, _document_digest(item), seen_at
        )
        for identity in identities:
            self.activity_by_identity[identity] = activity_id

    def add_aggregates(self) -> None:
        dates = [activity.activity_date for activity in self.activities.values()]
        sports = Counter(activity.sport for activity in self.activities.values())
        weeks = Counter(
            f"{activity.activity_date.isocalendar()[0]}-W{activity.activity_date.isocalendar()[1]:02d}"
            for activity in self.activities.values()
        )
        self.result["distinct_activities"] = len(self.activities)
        self.result["first_activity_date"] = min(dates).isoformat() if dates else None
        self.result["last_activity_date"] = max(dates).isoformat() if dates else None
        self.result["activities_by_sport"] = dict(sorted(sports.items()))
        self.result["activities_by_iso_week"] = dict(sorted(weeks.items()))


def _document_digest(item: dict[str, Any]) -> str:
    def normalize(value: Any) -> Any:
        if isinstance(value, bool):
            return ("number", int(value), 1)
        if isinstance(value, int):
            return ("number", value, 1)
        if isinstance(value, float):
            numerator, denominator = value.as_integer_ratio()
            return ("number", numerator, denominator)
        if isinstance(value, dict):
            return ("object", tuple((key, normalize(value[key])) for key in sorted(value)))
        if isinstance(value, list):
            return ("array", tuple(normalize(item) for item in value))
        return (type(value).__name__, value)

    canonical = json.dumps(normalize(item), ensure_ascii=False, separators=(",", ":"))
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


def _primary_identity(item: dict[str, Any], identities: tuple[tuple[str, str], ...]) -> tuple[str, str]:
    own = (str(item.get("source") or "").strip().lower(),
           str(item.get("source_activity_id") or item.get("id") or "").strip())
    return own if all(own) else identities[0]


def _iter_sync_history(
    conn: Any,
    cursor_name: str,
    progress_callback: Callable[[], None] | None = None,
) -> Iterator[tuple[Any, datetime]]:
    if progress_callback:
        progress_callback()
    with conn.cursor(name=cursor_name) as cursor:
        cursor.execute("select document, received_at from sync_history order by received_at, id")
        while rows := cursor.fetchmany(25):
            for row in rows:
                if progress_callback:
                    progress_callback()
                yield row


def _latest_sync_candidate(conn: Any, history_last_sync: str | None) -> tuple[dict[str, Any], datetime] | None:
    latest = conn.execute("select document from sync_state where key='latest'").fetchone()
    if not latest or not isinstance(latest[0], dict) or not latest[0].get("received_at"):
        return None
    seen_at = _timestamp(latest[0]["received_at"])
    last_sync = _timestamp(history_last_sync) if history_last_sync else None
    return (latest[0], seen_at) if last_sync is None or seen_at > last_sync else None


def _simulate_two_passes(
    conn: Any,
    result: dict[str, Any],
    progress_callback: Callable[[], None] | None = None,
) -> None:
    identities_by_primary: dict[tuple[str, str], tuple[tuple[str, str], ...]] = {}
    retained_sequence_by_primary: dict[tuple[str, str], int] = {}
    latest_sequence_by_primary: dict[tuple[str, str], int] = {}
    seen_source_identities: set[tuple[str, str]] = set()
    retained_sequences: set[int] = set()
    sequence = 0

    def scan(document: Any, seen_at: datetime) -> None:
        nonlocal sequence
        seen_at = _timestamp(seen_at)
        result["snapshots"] += 1
        stamp = seen_at.isoformat()
        if result["first_sync"] is None:
            result["first_sync"] = stamp
        result["last_sync"] = stamp
        for item in _activity_list(document):
            if progress_callback:
                progress_callback()
            result["activity_records"] += 1
            identities = tuple(_identities(item))
            if not identities:
                continue
            if any(identity in seen_source_identities for identity in identities):
                result["duplicate_candidates"] += 1
            seen_source_identities.update(identities)
            primary = _primary_identity(item, identities)
            sequence += 1
            if identities_by_primary.get(primary) != identities:
                retained_sequences.add(sequence)
                retained_sequence_by_primary[primary] = sequence
                identities_by_primary[primary] = identities
            latest_sequence_by_primary[primary] = sequence

    for document, seen_at in _iter_sync_history(conn, "activity_backfill_scan", progress_callback):
        scan(document, seen_at)
    history_last_sync = result["last_sync"]
    if progress_callback:
        progress_callback()
    latest = _latest_sync_candidate(conn, history_last_sync)
    if progress_callback:
        progress_callback()
    include_latest = latest is not None
    if latest:
        scan(*latest)
    del latest

    for primary, latest_sequence in latest_sequence_by_primary.items():
        if retained_sequence_by_primary[primary] != latest_sequence:
            retained_sequences.add(latest_sequence)
    result["planned_upserts"] = len(retained_sequences)

    simulator = _BackfillSimulator(result)
    second_sequence = 0
    replayed = 0

    def replay(document: Any, seen_at: datetime) -> None:
        nonlocal second_sequence, replayed
        for item in _activity_list(document):
            if progress_callback:
                progress_callback()
            identities = tuple(_identities(item))
            if not identities:
                continue
            second_sequence += 1
            if second_sequence in retained_sequences:
                simulator.apply(item, seen_at)
                replayed += 1

    for document, seen_at in _iter_sync_history(conn, "activity_backfill_replay", progress_callback):
        replay(document, seen_at)
    if include_latest:
        if progress_callback:
            progress_callback()
        latest = _latest_sync_candidate(conn, history_last_sync)
        if progress_callback:
            progress_callback()
        if latest is None:
            raise RuntimeError("sync_state changed inside the repeatable-read snapshot")
        replay(*latest)
        del latest
    if second_sequence != sequence or replayed != result["planned_upserts"]:
        raise RuntimeError("backfill passes produced different event sequences")
    simulator.add_aggregates()


def backfill_sync_history(
    owner_id: str,
    dry_run: bool = True,
    *,
    connection_callback: Callable[[Any], None] | None = None,
    progress_callback: Callable[[], None] | None = None,
) -> dict[str, Any]:
    """Read all historical snapshots in order; dry-run performs no writes."""
    if not owner_id:
        raise ValueError("owner_id is required")
    result: dict[str, Any] = {
        "dry_run": dry_run, "snapshots": 0, "activity_records": 0,
        "first_sync": None, "last_sync": None,
        "snapshot_captured_at": None, "snapshot_id": None,
        "planned_upserts": 0,
        "distinct_activities": 0, "duplicate_candidates": 0,
        "would_link": 0, "would_conflict": 0,
        "first_activity_date": None, "last_activity_date": None,
        "activities_by_sport": {}, "activities_by_iso_week": {},
        "inserted": 0, "updated": 0, "linked": 0, "conflicts": 0, "skipped": 0,
    }
    retained: list[tuple[datetime, int, dict[str, Any]]] = []
    latest_by_primary: dict[tuple[str, str], tuple[datetime, int, dict[str, Any]]] = {}
    identities_by_primary: dict[tuple[str, str], tuple[tuple[str, str], ...]] = {}
    retained_sequence_by_primary: dict[tuple[str, str], int] = {}
    sequence = 0

    def consume_for_apply(document: Any, seen_at: datetime) -> None:
        nonlocal sequence
        seen_at = _timestamp(seen_at)
        result["snapshots"] += 1
        activities = 0
        stamp = seen_at.isoformat()
        if result["first_sync"] is None:
            result["first_sync"] = stamp
        result["last_sync"] = stamp
        for item in _activity_list(document):
            activities += 1
            identities = tuple(_identities(item))
            if not identities:
                continue
            primary = _primary_identity(item, identities)
            sequence += 1
            event = (seen_at, sequence, item)
            if identities_by_primary.get(primary) != identities:
                retained.append(event)
                retained_sequence_by_primary[primary] = sequence
                identities_by_primary[primary] = identities
            latest_by_primary[primary] = event
        result["activity_records"] += activities

    database_url = _database_url()
    options = _backfill_connection_options(database_url)
    with psycopg.connect(database_url, autocommit=True, options=options) as conn:
        server_version_num = int(conn.execute("show server_version_num").fetchone()[0])
        conn.isolation_level = psycopg.IsolationLevel.REPEATABLE_READ
        conn.read_only = dry_run
        conn.autocommit = False
        if connection_callback:
            connection_callback(conn)
        if progress_callback:
            progress_callback()
        with conn.transaction():
            if progress_callback:
                progress_callback()
            snapshot_function = "pg_current_snapshot" if server_version_num >= 130000 else "txid_current_snapshot"
            captured_at, snapshot_id = conn.execute(
                f"select statement_timestamp(), {snapshot_function}()::text"
            ).fetchone()
            if progress_callback:
                progress_callback()
            result["snapshot_captured_at"] = captured_at.isoformat()
            result["snapshot_id"] = snapshot_id
            if dry_run:
                _simulate_two_passes(conn, result, progress_callback)
            else:
                for document, seen_at in _iter_sync_history(conn, "activity_backfill_apply", progress_callback):
                    consume_for_apply(document, seen_at)
                latest = _latest_sync_candidate(conn, result["last_sync"])
                if latest:
                    consume_for_apply(*latest)
                for primary, event in latest_by_primary.items():
                    if retained_sequence_by_primary[primary] != event[1]:
                        retained.append(event)
                retained.sort(key=lambda event: (event[0], event[1]))
                result["planned_upserts"] = len(retained)
    if not dry_run:
        for seen_at, group in itertools.groupby(retained, key=lambda event: event[0]):
            if progress_callback:
                progress_callback()
            counts = upsert_activities(
                owner_id, [item for _, _, item in group], seen_at,
                connection_callback=connection_callback, progress_callback=progress_callback,
            )
            for key, value in counts.items():
                result[key] += value
    return result
