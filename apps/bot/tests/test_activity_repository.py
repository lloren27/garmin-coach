"""Activity persistence against an explicit disposable PostgreSQL database."""
from __future__ import annotations

from datetime import timezone
import os
import unittest
import uuid
from unittest.mock import patch

import psycopg
from psycopg.types.json import Jsonb

from app import activity_repository as repository


def activity(source: str, source_id: str, *, km: float = 10, local_date: str = "2026-10-02",
             started_at_utc: str = "2026-10-01T22:30:00Z", records: list[dict] | None = None) -> dict:
    return {
        "id": f"{source}-{source_id}", "source": source, "source_activity_id": source_id,
        "source_records": records or [{"source": source, "source_activity_id": source_id}],
        "sport": "running", "date": local_date, "local_date": local_date,
        "started_at_utc": started_at_utc, "duration_s": 3600, "km": km,
    }


@unittest.skipUnless(os.getenv("WEB_TEST_DATABASE_URL"), "requires disposable WEB_TEST_DATABASE_URL")
class ActivityRepositoryTests(unittest.TestCase):
    def setUp(self):
        self.base_url = os.environ["WEB_TEST_DATABASE_URL"]
        self.schema = "activity_test_" + uuid.uuid4().hex
        with psycopg.connect(self.base_url) as conn:
            conn.execute(f"create schema {self.schema}")
        self.addCleanup(self.drop_schema)
        self.url = psycopg.conninfo.make_conninfo(self.base_url, options=f"-csearch_path={self.schema}")
        self.enterContext(patch.object(repository, "DATABASE_URL", self.url))
        repository.ensure_activity_schema()
        repository.ensure_activity_schema()
        with psycopg.connect(self.url) as conn:
            conn.execute("create table sync_history (id bigserial primary key, document jsonb not null, received_at timestamptz not null)")
            conn.execute("create table sync_state (key text primary key, document jsonb not null, updated_at timestamptz not null default now())")

    def drop_schema(self):
        with psycopg.connect(self.base_url) as conn:
            conn.execute(f"drop schema {self.schema} cascade")

    def rows(self):
        with psycopg.connect(self.url) as conn:
            return conn.execute("select id, activity_date, started_at_utc, document, last_seen_at from activities order by id").fetchall()

    def test_new_provider_links_existing_activity_and_correction_updates_it(self):
        first = activity("garmin", "g1")
        repository.upsert_activities("owner-a", [first], "2026-10-02T08:00:00Z")
        existing_id = self.rows()[0][0]
        merged = activity("garmin", "g1", km=11, records=[
            {"source": "garmin", "source_activity_id": "g1"},
            {"source": "strava", "source_activity_id": "s1"},
        ])
        repository.upsert_activities("owner-a", [merged], "2026-10-03T08:00:00Z")
        corrected = activity("garmin", "g1", km=12, local_date="2026-10-03",
                             started_at_utc="2026-10-02T22:30:00Z", records=merged["source_records"])
        repository.upsert_activities("owner-a", [corrected], "2026-10-04T08:00:00Z")
        rows = self.rows()
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0][0], existing_id)
        self.assertEqual(rows[0][1].isoformat(), "2026-10-03")
        self.assertEqual(rows[0][2].astimezone(timezone.utc).isoformat(), "2026-10-02T22:30:00+00:00")
        self.assertEqual(rows[0][3]["km"], 12)
        with psycopg.connect(self.url) as conn:
            identities = conn.execute("select source, source_activity_id from activity_source_records order by source").fetchall()
        self.assertEqual(identities, [("garmin", "g1"), ("strava", "s1")])

    def test_old_snapshot_can_link_origin_without_overwriting_newer_data(self):
        current = activity("garmin", "g1", km=12)
        repository.upsert_activities("owner-a", [current], "2026-10-05T08:00:00Z")
        old = activity("garmin", "g1", km=8, records=[
            {"source": "garmin", "source_activity_id": "g1"},
            {"source": "zepp", "source_activity_id": "z1"},
        ])
        repository.upsert_activities("owner-a", [old], "2026-10-02T08:00:00Z")
        row = self.rows()[0]
        self.assertEqual(row[3]["km"], 12)
        self.assertEqual(row[4].astimezone(timezone.utc).isoformat(), "2026-10-05T08:00:00+00:00")
        with psycopg.connect(self.url) as conn:
            self.assertEqual(conn.execute("select count(*) from activity_source_records").fetchone()[0], 2)

    def test_conflicting_existing_rows_remain_separate_and_conflict_is_audited(self):
        repository.upsert_activities("owner-a", [activity("garmin", "g1")], "2026-10-02T08:00:00Z")
        repository.upsert_activities("owner-a", [activity("strava", "s1")], "2026-10-02T08:01:00Z")
        merged = activity("garmin", "g1", records=[
            {"source": "garmin", "source_activity_id": "g1"},
            {"source": "strava", "source_activity_id": "s1"},
        ])
        result = repository.upsert_activities("owner-a", [merged], "2026-10-03T08:00:00Z")
        self.assertEqual(result["conflicts"], 1)
        self.assertEqual(len(self.rows()), 2)
        with psycopg.connect(self.url) as conn:
            self.assertEqual(conn.execute("select count(*) from activity_conflicts").fetchone()[0], 1)
        repository.upsert_activities("owner-a", [merged], "2026-10-03T08:00:00Z")
        with psycopg.connect(self.url) as conn:
            self.assertEqual(conn.execute("select count(*) from activity_conflicts").fetchone()[0], 1)

    def test_missing_activity_does_not_delete_and_repeat_is_idempotent(self):
        item = activity("garmin", "g1")
        repository.upsert_activities("owner-a", [item], "2026-10-02T08:00:00Z")
        with psycopg.connect(self.url) as conn:
            version_before = conn.execute("select xmin::text from activities").fetchone()[0]
        repository.upsert_activities("owner-a", [item], "2026-10-02T08:00:00Z")
        repository.upsert_activities("owner-a", [], "2026-10-03T08:00:00Z")
        self.assertEqual(len(self.rows()), 1)
        with psycopg.connect(self.url) as conn:
            self.assertEqual(conn.execute("select count(*) from activity_source_records").fetchone()[0], 1)
            self.assertEqual(conn.execute("select xmin::text from activities").fetchone()[0], version_before)

    def test_backfill_dry_run_and_ordered_import_do_not_erase_live_correction(self):
        old = activity("garmin", "g1", km=8)
        newer = activity("garmin", "g1", km=10)
        live = activity("garmin", "g1", km=12)
        with psycopg.connect(self.url) as conn:
            for stamp, item in [("2026-10-02T08:00:00Z", old), ("2026-10-03T08:00:00Z", newer)]:
                conn.execute("insert into sync_history (document, received_at) values (%s,%s)",
                             (Jsonb({"received_at": stamp, "payload": {"summary": {"activities": [item]}}}), stamp))
            conn.execute("insert into sync_state (key, document) values ('latest', %s)",
                         (Jsonb({"received_at": "2026-10-04T08:00:00Z", "payload": {"summary": {"activities": [live]}}}),))
        plan = repository.backfill_sync_history("owner-a", dry_run=True)
        self.assertEqual(plan["snapshots"], 3)
        self.assertEqual(plan["activity_records"], 3)
        self.assertEqual(plan["planned_upserts"], 2)
        self.assertEqual(len(self.rows()), 0)
        repository.upsert_activities("owner-a", [live], "2026-10-05T08:00:00Z")
        result = repository.backfill_sync_history("owner-a", dry_run=False)
        self.assertEqual(result["snapshots"], 3)
        self.assertEqual(len(self.rows()), 1)
        self.assertEqual(self.rows()[0][3]["km"], 12)

    def test_backfill_keeps_later_identity_conflict_after_compaction(self):
        garmin = activity("garmin", "g1")
        strava = activity("strava", "s1")
        merged = activity("garmin", "g1", records=[
            {"source": "garmin", "source_activity_id": "g1"},
            {"source": "strava", "source_activity_id": "s1"},
        ])
        with psycopg.connect(self.url) as conn:
            for stamp, item in [
                ("2026-10-02T08:00:00Z", garmin),
                ("2026-10-03T08:00:00Z", strava),
                ("2026-10-04T08:00:00Z", merged),
            ]:
                conn.execute("insert into sync_history (document, received_at) values (%s,%s)",
                             (Jsonb({"received_at": stamp, "payload": {"summary": {"activities": [item]}}}), stamp))
        result = repository.backfill_sync_history("owner-a", dry_run=False)
        self.assertEqual(result["planned_upserts"], 3)
        self.assertEqual(result["conflicts"], 1)
        self.assertEqual(len(self.rows()), 2)
