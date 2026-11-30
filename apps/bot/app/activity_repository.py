"""Persist normalized activities using the sync's audited provider identities."""
from __future__ import annotations

import hashlib
import itertools
import json
import os
import uuid
from datetime import date, datetime, timezone
from pathlib import Path
from typing import Any

import psycopg
from psycopg.types.json import Jsonb

DATABASE_URL = os.getenv("DATABASE_URL")
MIGRATION = Path(__file__).resolve().parents[1] / "migrations" / "20261130_create_activities.sql"


def _database_url() -> str:
    if not DATABASE_URL:
        raise RuntimeError("DATABASE_URL is required for activities")
    return DATABASE_URL


def ensure_activity_schema() -> None:
    with psycopg.connect(_database_url()) as conn:
        conn.execute(MIGRATION.read_text(encoding="utf-8"))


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


def _activity_list(document: Any) -> list[dict[str, Any]]:
    if not isinstance(document, dict):
        return []
    payload = document.get("payload")
    summary = payload.get("summary") if isinstance(payload, dict) else None
    rows = summary.get("activities") if isinstance(summary, dict) else None
    return [row for row in rows if isinstance(row, dict)] if isinstance(rows, list) else []


def upsert_activities(owner_id: str, activities: list[dict[str, Any]], seen_at: str | datetime) -> dict[str, int]:
    """Upsert one snapshot; never merge two previously distinct activities."""
    if not owner_id:
        raise ValueError("owner_id is required")
    seen_at = _timestamp(seen_at)
    counts = {"inserted": 0, "updated": 0, "linked": 0, "conflicts": 0, "skipped": 0}
    with psycopg.connect(_database_url()) as conn:
        with conn.transaction():
            conn.execute("select pg_advisory_xact_lock(hashtextextended(%s, 0))", ("activity:" + owner_id,))
            for item in activities:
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
                    inserted = conn.execute(
                        "insert into activity_source_records(owner_id, source, source_activity_id, activity_id) "
                        "values (%s,%s,%s,%s) on conflict do nothing returning activity_id",
                        (owner_id, source, source_id, activity_id),
                    ).fetchone()
                    if inserted:
                        counts["linked"] += 1
    return counts


def backfill_sync_history(owner_id: str, dry_run: bool = True) -> dict[str, Any]:
    """Read all historical snapshots in order; dry-run performs no writes."""
    if not owner_id:
        raise ValueError("owner_id is required")
    result: dict[str, Any] = {
        "dry_run": dry_run, "snapshots": 0, "activity_records": 0,
        "first_sync": None, "last_sync": None,
        "planned_upserts": 0,
        "inserted": 0, "updated": 0, "linked": 0, "conflicts": 0, "skipped": 0,
    }
    retained: list[tuple[datetime, int, dict[str, Any]]] = []
    latest_by_primary: dict[tuple[str, str], tuple[datetime, int, dict[str, Any]]] = {}
    identities_by_primary: dict[tuple[str, str], tuple[tuple[str, str], ...]] = {}
    retained_sequence_by_primary: dict[tuple[str, str], int] = {}
    sequence = 0

    def consume(document: Any, seen_at: datetime) -> None:
        nonlocal sequence
        result["snapshots"] += 1
        activities = _activity_list(document)
        result["activity_records"] += len(activities)
        stamp = seen_at.isoformat()
        if result["first_sync"] is None:
            result["first_sync"] = stamp
        result["last_sync"] = stamp
        for item in activities:
            identities = tuple(_identities(item))
            if not identities:
                continue
            own = (str(item.get("source") or "").strip().lower(),
                   str(item.get("source_activity_id") or item.get("id") or "").strip())
            primary = own if all(own) else identities[0]
            sequence += 1
            event = (seen_at, sequence, item)
            if identities_by_primary.get(primary) != identities:
                retained.append(event)
                retained_sequence_by_primary[primary] = sequence
                identities_by_primary[primary] = identities
            latest_by_primary[primary] = event

    with psycopg.connect(_database_url()) as conn:
        with conn.cursor(name="activity_backfill") as cursor:
            cursor.execute("select document, received_at from sync_history order by received_at, id")
            while rows := cursor.fetchmany(25):
                for document, seen_at in rows:
                    consume(document, seen_at)
        latest = conn.execute("select document from sync_state where key='latest'").fetchone()
        if latest and isinstance(latest[0], dict) and latest[0].get("received_at"):
            seen_at = _timestamp(latest[0]["received_at"])
            last_sync = _timestamp(result["last_sync"]) if result["last_sync"] else None
            if last_sync is None or seen_at > last_sync:
                consume(latest[0], seen_at)
    for primary, event in latest_by_primary.items():
        if retained_sequence_by_primary[primary] != event[1]:
            retained.append(event)
    retained.sort(key=lambda event: (event[0], event[1]))
    result["planned_upserts"] = len(retained)
    if not dry_run:
        for seen_at, group in itertools.groupby(retained, key=lambda event: event[0]):
            counts = upsert_activities(owner_id, [item for _, _, item in group], seen_at)
            for key, value in counts.items():
                result[key] += value
    return result
