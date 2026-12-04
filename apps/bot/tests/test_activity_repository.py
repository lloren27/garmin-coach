"""Activity persistence against an explicit disposable PostgreSQL database."""
from __future__ import annotations

from datetime import date, datetime, timezone
import os
from pathlib import Path
import tempfile
import threading
import time
import unittest
import uuid
from unittest.mock import MagicMock, patch

import psycopg
from psycopg.types.json import Jsonb

from app import activity_repository as repository, store
from scripts import backfill_activities as backfill_cli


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
        database_url_patch = patch.object(repository, "DATABASE_URL", self.url)
        database_url_patch.start()
        self.addCleanup(database_url_patch.stop)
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

    def test_saved_sync_updates_persisted_activities_with_web_disabled(self):
        first = activity("garmin", "g1")
        merged = activity("garmin", "g1", km=12, records=[
            {"source": "garmin", "source_activity_id": "g1"},
            {"source": "strava", "source_activity_id": "s1"},
        ])
        with patch.object(store, "DATABASE_URL", self.url), \
             patch.dict(os.environ, {"WEB_ENABLED": "false", "WEB_SYNC_OWNER_ID": "owner-a"}):
            store.save_sync({"summary": {"activities": [first]}})
            store.save_sync({"summary": {"activities": [merged]}})
        rows = self.rows()
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0][3]["km"], 12)
        with psycopg.connect(self.url) as conn:
            self.assertEqual(conn.execute("select count(*) from sync_history").fetchone()[0], 2)
            self.assertEqual(conn.execute("select count(*) from activity_source_records").fetchone()[0], 2)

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

    def test_read_activity_range_filters_owner_exclusive_end_and_marks_conflicts(self):
        repository.upsert_activities("owner-a", [activity("garmin", "a1", local_date="2026-10-02")], "2026-10-02T08:00:00Z")
        repository.upsert_activities("owner-a", [activity("garmin", "a2", local_date="2026-10-03")], "2026-10-03T08:00:00Z")
        repository.upsert_activities("owner-b", [activity("garmin", "b1", local_date="2026-10-02")], "2026-10-02T08:00:00Z")
        with psycopg.connect(self.url) as conn:
            first_id = conn.execute(
                "select id from activities where owner_id=%s and activity_date=%s", ("owner-a", "2026-10-02")
            ).fetchone()[0]
            last_id = conn.execute(
                "select id from activities where owner_id=%s and activity_date=%s", ("owner-a", "2026-10-03")
            ).fetchone()[0]
            conn.execute(
                "insert into activity_conflicts(id, owner_id, fingerprint, activity_ids, source_records) "
                "values (%s,%s,%s,%s,%s)",
                (uuid.uuid4(), "owner-a", "range-conflict", [first_id, last_id], Jsonb([])),
            )
            other_owner_id = conn.execute(
                "select id from activities where owner_id=%s", ("owner-b",)
            ).fetchone()[0]

        rows = repository.read_activity_range("owner-a", date(2026, 10, 2), date(2026, 10, 3))

        self.assertEqual([row["id"] for row in rows], [str(first_id)])
        self.assertTrue(rows[0]["has_conflict"])
        other_rows = repository.read_activity_range("owner-b", date(2026, 10, 2), date(2026, 10, 3))
        self.assertEqual([row["id"] for row in other_rows], [str(other_owner_id)])
        self.assertFalse(other_rows[0]["has_conflict"])
        self.assertNotIn("owner_id", other_rows[0])

    def test_read_activity_month_filters_owner_sport_and_paginates_in_stable_order(self):
        def insert(owner_id, activity_id, day, started_at, sport, document):
            with psycopg.connect(self.url) as conn:
                conn.execute(
                    "insert into activities(id, owner_id, activity_date, started_at_utc, sport, document, last_seen_at) "
                    "values (%s,%s,%s,%s,%s,%s,%s)",
                    (activity_id, owner_id, day, started_at, sport, Jsonb(document), "2026-11-30T12:00:00Z"),
                )

        latest = uuid.UUID("ffffffff-ffff-4fff-8fff-ffffffffffff")
        tie_high = uuid.UUID("eeeeeeee-eeee-4eee-8eee-eeeeeeeeeeee")
        tie_low = uuid.UUID("dddddddd-dddd-4ddd-8ddd-dddddddddddd")
        null_start = uuid.UUID("cccccccc-cccc-4ccc-8ccc-cccccccccccc")
        foreign = uuid.UUID("bbbbbbbb-bbbb-4bbb-8bbb-bbbbbbbbbbbb")
        insert("owner-a", tie_high, date(2026, 11, 20), "2026-11-20T10:00:00Z", "running", {"duration_s": 120, "km": 3})
        insert("owner-a", tie_low, date(2026, 11, 20), "2026-11-20T10:00:00Z", "running", {"duration_s": 60, "km": 2})
        insert("owner-a", latest, date(2026, 11, 20), "2026-11-20T11:00:00Z", "rowing", {"duration_s": 180})
        insert("owner-a", null_start, date(2026, 11, 20), None, "swimming", {"duration_s": 240})
        insert("owner-b", foreign, date(2026, 11, 20), "2026-11-20T12:00:00Z", "running", {"duration_s": 999, "km": 99})
        with psycopg.connect(self.url) as conn:
            conn.execute(
                "insert into activity_conflicts(id, owner_id, fingerprint, activity_ids, source_records) "
                "values (%s,%s,%s,%s,%s)",
                (uuid.uuid4(), "owner-a", "month-conflict", [tie_high, tie_low], Jsonb([])),
            )
            conn.execute(
                "insert into activity_source_records(owner_id, source, source_activity_id, activity_id) "
                "values (%s,%s,%s,%s),(%s,%s,%s,%s)",
                ("owner-a", "garmin", "provider-a", tie_high, "owner-b", "strava", "provider-a", foreign),
            )

        result = repository.read_activity_month("owner-a", date(2026, 11, 1), date(2026, 12, 1), None, 2, 0)
        self.assertEqual(result["total"], 4)
        self.assertEqual([row["id"] for row in result["items"]], [str(latest), str(tie_high)])
        self.assertEqual([row["id"] for row in result["aggregate_rows"]],
                         [str(latest), str(tie_high), str(tie_low), str(null_start)])
        self.assertTrue(result["aggregate_rows"][1]["has_conflict"])
        self.assertTrue(result["aggregate_rows"][2]["has_conflict"])
        running = repository.read_activity_month("owner-a", date(2026, 11, 1), date(2026, 12, 1), "running", 50, 0)
        self.assertEqual(running["total"], 2)
        self.assertEqual([row["id"] for row in running["items"]], [str(tie_high), str(tie_low)])
        other = repository.read_activity_month("owner-a", date(2026, 11, 1), date(2026, 12, 1), "other", 50, 0)
        self.assertEqual(other["total"], 1)
        self.assertEqual(other["items"][0]["id"], str(latest))

    def test_read_activity_month_honors_leap_day_and_year_boundary(self):
        leap_day = activity("garmin", "leap", local_date="2024-02-29")
        new_year = activity("garmin", "new-year", local_date="2025-01-01")
        repository.upsert_activities("owner-a", [leap_day, new_year], "2025-01-02T08:00:00Z")
        february = repository.read_activity_month("owner-a", date(2024, 2, 1), date(2024, 3, 1), None, 100, 0)
        january = repository.read_activity_month("owner-a", date(2025, 1, 1), date(2025, 2, 1), None, 100, 0)
        self.assertEqual([row["activity_date"] for row in february["items"]], [date(2024, 2, 29)])
        self.assertEqual([row["activity_date"] for row in january["items"]], [date(2025, 1, 1)])

    def test_read_activity_month_pages_are_stable_and_aggregates_do_not_depend_on_page(self):
        rows = [activity("garmin", f"page-{index:02d}") for index in range(51)]
        repository.upsert_activities("owner-a", rows, "2026-10-03T08:00:00Z")
        first = repository.read_activity_month("owner-a", date(2026, 10, 1), date(2026, 11, 1), None, 50, 0)
        first_again = repository.read_activity_month(
            "owner-a", date(2026, 10, 1), date(2026, 11, 1), None, 50, 0,
        )
        second = repository.read_activity_month("owner-a", date(2026, 10, 1), date(2026, 11, 1), None, 50, 50)

        first_ids = [row["id"] for row in first["items"]]
        second_ids = [row["id"] for row in second["items"]]
        self.assertEqual(first["total"], second["total"])
        self.assertEqual(first["total"], 51)
        self.assertEqual(len(first_ids), 50)
        self.assertEqual(len(second_ids), 1)
        self.assertFalse(set(first_ids) & set(second_ids))
        self.assertEqual(first_ids, [row["id"] for row in first_again["items"]])
        self.assertEqual([row["id"] for row in first["aggregate_rows"]],
                         [row["id"] for row in second["aggregate_rows"]])

    def test_read_activity_detail_scopes_activity_and_sources_to_owner(self):
        repository.upsert_activities("owner-a", [activity("garmin", "same")], "2026-10-02T08:00:00Z")
        activity_id = self.rows()[0][0]
        repository.upsert_activities("owner-b", [activity("garmin", "same")], "2026-10-02T08:00:00Z")
        owner_b_activity_id = next(row[0] for row in self.rows() if row[0] != activity_id)
        with psycopg.connect(self.url) as conn:
            conn.execute(
                "insert into activity_source_records(owner_id, source, source_activity_id, activity_id) "
                "values (%s,%s,%s,%s),(%s,%s,%s,%s)",
                ("owner-a", "strava", "same-id", activity_id,
                 "owner-b", "zepp", "same-id", owner_b_activity_id),
            )

        detail = repository.read_activity_detail("owner-a", activity_id)
        self.assertEqual(detail["sources"], ["garmin", "strava"])
        self.assertNotIn("owner_id", detail)
        self.assertIsNone(repository.read_activity_detail("owner-b", activity_id))
        self.assertIsNone(repository.read_activity_detail("owner-a", owner_b_activity_id))
        self.assertIsNone(repository.read_activity_detail("owner-a", uuid.uuid4()))

    def test_read_activity_month_keeps_page_and_totals_on_one_repeatable_read_snapshot(self):
        repository.upsert_activities("owner-a", [activity("garmin", "initial", local_date="2026-11-20")], "2026-11-20T08:00:00Z")
        concurrent = activity("garmin", "concurrent", local_date="2026-11-21")
        original_connect = psycopg.connect
        inserted = []

        class ResultProxy:
            def __init__(self, result):
                self.result = result

            def fetchall(self):
                rows = self.result.fetchall()
                if not inserted:
                    with original_connect(self_url) as writer:
                        writer.execute(
                            "insert into activities(id, owner_id, activity_date, started_at_utc, sport, document, last_seen_at) "
                            "values (%s,%s,%s,%s,%s,%s,%s)",
                            (uuid.uuid4(), "owner-a", "2026-11-21", "2026-11-20T22:30:00Z", "running",
                             Jsonb(concurrent), "2026-11-21T08:00:00Z"),
                        )
                    inserted.append(True)
                return rows

        class ConnectionProxy:
            def __init__(self, connection):
                self.connection = connection

            def __enter__(self):
                self.connection.__enter__()
                return self

            def __exit__(self, *args):
                return self.connection.__exit__(*args)

            def execute(self, query, params=None):
                result = self.connection.execute(query, params) if params is not None else self.connection.execute(query)
                if "limit %s offset %s" in query.lower():
                    return ResultProxy(result)
                return result

        self_url = self.url
        with patch.object(repository.psycopg, "connect", side_effect=lambda *args, **kwargs: ConnectionProxy(original_connect(*args, **kwargs))):
            first_response = repository.read_activity_month(
                "owner-a", date(2026, 11, 1), date(2026, 12, 1), None, 50, 0,
            )
        self.assertEqual(inserted, [True])
        self.assertEqual(first_response["total"], 1)
        self.assertEqual(len(first_response["aggregate_rows"]), 1)
        next_response = repository.read_activity_month(
            "owner-a", date(2026, 11, 1), date(2026, 12, 1), None, 50, 0,
        )
        self.assertEqual(next_response["total"], 2)

    def test_apply_exposes_each_write_connection_to_abort_control(self):
        item = activity("garmin", "g1")
        with psycopg.connect(self.url) as conn:
            conn.execute(
                "insert into sync_history (document, received_at) values (%s,%s)",
                (Jsonb({"payload": {"summary": {"activities": [item]}}}), "2026-10-02T08:00:00Z"),
            )
        connections = []

        def stop_before_write(connection):
            connections.append(connection)
            if len(connections) == 2:
                raise RuntimeError("write canceled")

        with self.assertRaisesRegex(RuntimeError, "write canceled"):
            repository.backfill_sync_history(
                "owner-a", dry_run=False, connection_callback=stop_before_write,
            )
        self.assertEqual(len(connections), 2)
        self.assertEqual(self.rows(), [])

    def test_backfill_statement_timeout_interrupts_slow_query(self):
        with patch.object(repository, "BACKFILL_STATEMENT_TIMEOUT_MS", 100):
            options = repository._backfill_connection_options(self.url)
        for slow_pass in (1, 2):
            with self.subTest(slow_pass=slow_pass):
                with psycopg.connect(self.url, options=options) as conn:
                    with self.assertRaises(psycopg.errors.QueryCanceled):
                        for pass_number in (1, 2):
                            with conn.cursor(name=f"timeout_pass_{pass_number}") as cursor:
                                if pass_number == slow_pass:
                                    cursor.execute("select pg_sleep(0.5) from generate_series(1, 25)")
                                else:
                                    cursor.execute("select generate_series(1, 25)")
                                cursor.fetchmany(25)

    def test_backfill_lock_timeout_interrupts_blocked_query(self):
        with psycopg.connect(self.url) as conn:
            conn.execute("create table timeout_probe (id integer)")
        with patch.object(repository, "BACKFILL_LOCK_TIMEOUT_MS", 100):
            options = repository._backfill_connection_options(self.url)
        with psycopg.connect(self.url) as blocker:
            blocker.execute("lock table timeout_probe in access exclusive mode")
            with psycopg.connect(self.url, options=options) as waiting:
                with self.assertRaises(psycopg.errors.LockNotAvailable):
                    waiting.execute("select * from timeout_probe")

    def test_backfill_idle_timeout_closes_abandoned_transaction(self):
        with patch.object(repository, "BACKFILL_IDLE_TIMEOUT_MS", 150):
            options = repository._backfill_connection_options(self.url)
        with self.assertRaises(psycopg.errors.IdleInTransactionSessionTimeout):
            with psycopg.connect(self.url, options=options) as conn:
                with conn.cursor(name="timeout_pass_1") as cursor:
                    cursor.execute("select generate_series(1, 25)")
                    cursor.fetchmany(25)
                time.sleep(0.4)
                with conn.cursor(name="timeout_pass_2") as cursor:
                    cursor.execute("select generate_series(1, 25)")
                    cursor.fetchmany(25)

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

    def test_dry_run_is_read_only_and_returns_snapshot_metadata(self):
        rejected_write = []

        def verify_read_only(conn):
            with self.assertRaises(psycopg.errors.ReadOnlySqlTransaction):
                conn.execute("insert into sync_history (document, received_at) values ('{}', now())")
            rejected_write.append(True)
            conn.rollback()

        result = repository.backfill_sync_history(
            "owner-a", dry_run=True, connection_callback=verify_read_only
        )
        self.assertEqual(rejected_write, [True])
        self.assertTrue(result["snapshot_captured_at"])
        self.assertTrue(result["snapshot_id"])

    def test_stop_file_cancels_a_query_blocked_on_table_lock(self):
        with tempfile.TemporaryDirectory() as directory:
            stop_file = Path(directory) / "stop"
            attached = threading.Event()
            signal_stopper = type("Signal", (), {"stop_event": threading.Event(), "reason": None})()
            watchdog = backfill_cli.ResourceWatchdog(
                max_seconds=15,
                max_rss_bytes=1024 * 1024,
                min_cgroup_headroom_bytes=1024,
                stop_file=stop_file,
                signal_stopper=signal_stopper,
                resource_probe=lambda: {
                    "rss_bytes": 1024,
                    "memory_current_bytes": 1024,
                    "memory_max_bytes": 1024 * 1024,
                },
                interval_seconds=0.05,
            )
            errors = []

            def register_connection(connection):
                watchdog.attach_connection(connection)
                attached.set()

            def run_backfill():
                try:
                    repository.backfill_sync_history(
                        "owner-a", dry_run=True, connection_callback=register_connection,
                        progress_callback=watchdog.raise_if_aborted,
                    )
                except Exception as error:
                    errors.append(error)

            watchdog.start()
            with psycopg.connect(self.url) as blocker:
                blocker.execute("lock table sync_history in access exclusive mode")
                worker = threading.Thread(target=run_backfill)
                worker.start()
                try:
                    self.assertTrue(attached.wait(2))
                    time.sleep(0.1)
                    started_at = time.monotonic()
                    stop_file.touch()
                    worker.join(3)
                    self.assertFalse(worker.is_alive(), "blocked fetch was not cancelled promptly")
                    self.assertLess(time.monotonic() - started_at, 3)
                    self.assertTrue(errors)
                    with self.assertRaisesRegex(backfill_cli.BackfillAborted, "stop file"):
                        watchdog.raise_if_aborted()
                finally:
                    watchdog.stop()
                    worker.join(1)

    def test_insert_between_passes_is_not_visible_in_the_captured_snapshot(self):
        original_iter = repository._iter_sync_history
        inserted_between_passes = []
        existing = activity("garmin", "before")
        concurrent = activity("garmin", "during")
        stamp = "2026-10-02T08:00:00Z"
        with psycopg.connect(self.url) as conn:
            conn.execute(
                "insert into sync_history (document, received_at) values (%s,%s)",
                (Jsonb({"received_at": stamp, "payload": {"summary": {"activities": [existing]}}}), stamp),
            )

        def insert_before_replay(conn, cursor_name, progress_callback=None):
            if cursor_name == "activity_backfill_replay":
                with psycopg.connect(self.url) as writer:
                    writer.execute(
                        "insert into sync_history (document, received_at) values (%s,%s)",
                        (Jsonb({"received_at": "2026-10-03T08:00:00Z",
                               "payload": {"summary": {"activities": [concurrent]}}}),
                         "2026-10-03T08:00:00Z"),
                    )
                inserted_between_passes.append(True)
            return original_iter(conn, cursor_name, progress_callback)

        with patch.object(repository, "_iter_sync_history", side_effect=insert_before_replay):
            result = repository.backfill_sync_history("owner-a", dry_run=True)

        self.assertEqual(inserted_between_passes, [True])
        self.assertEqual(result["snapshots"], 1)
        self.assertEqual(result["activity_records"], 1)
        self.assertEqual(result["planned_upserts"], 1)
        self.assertEqual(result["distinct_activities"], 1)
        with psycopg.connect(self.url) as conn:
            self.assertEqual(conn.execute("select count(*) from sync_history").fetchone()[0], 2)

    def test_dry_run_aggregates_match_apply_state(self):
        garmin = activity("garmin", "g1", local_date="2026-10-04")
        linked = activity("garmin", "g1", km=11, local_date="2026-10-05", records=[
            {"source": "garmin", "source_activity_id": "g1"},
            {"source": "strava", "source_activity_id": "s2"},
        ])
        cycling = activity("strava", "s1", local_date="2026-12-31")
        cycling["sport"] = "cycling"
        conflict = activity("garmin", "g1", records=[
            {"source": "garmin", "source_activity_id": "g1"},
            {"source": "strava", "source_activity_id": "s2"},
            {"source": "strava", "source_activity_id": "s1"},
        ])
        corrected = activity("garmin", "g1", km=12, local_date="2026-10-05", records=linked["source_records"])
        events = [
            ("2026-10-02T08:00:00Z", garmin),
            ("2026-10-03T08:00:00Z", linked),
            ("2026-10-04T08:00:00Z", cycling),
            ("2026-10-05T08:00:00Z", conflict),
            ("2026-10-06T08:00:00Z", corrected),
        ]
        with psycopg.connect(self.url) as conn:
            for stamp, item in events:
                conn.execute(
                    "insert into sync_history (document, received_at) values (%s,%s)",
                    (Jsonb({"received_at": stamp, "payload": {"summary": {"activities": [item]}}}), stamp),
                )

        dry_run = repository.backfill_sync_history("owner-a", dry_run=True)
        self.assertEqual(dry_run["planned_upserts"], 5)
        self.assertEqual(dry_run["distinct_activities"], 2)
        self.assertEqual(dry_run["duplicate_candidates"], 3)
        self.assertEqual(dry_run["would_link"], 1)
        self.assertEqual(dry_run["would_conflict"], 1)
        self.assertEqual(dry_run["first_activity_date"], "2026-10-05")
        self.assertEqual(dry_run["last_activity_date"], "2026-12-31")
        self.assertEqual(dry_run["activities_by_sport"], {"cycling": 1, "running": 1})
        self.assertEqual(dry_run["activities_by_iso_week"], {"2026-W41": 1, "2026-W53": 1})
        self.assertEqual((dry_run["inserted"], dry_run["updated"], dry_run["linked"], dry_run["conflicts"]),
                         (0, 0, 0, 0))
        self.assertEqual(len(self.rows()), 0)

        applied = repository.backfill_sync_history("owner-a", dry_run=False)
        rows = self.rows()
        self.assertEqual(applied["planned_upserts"], dry_run["planned_upserts"])
        self.assertEqual(applied["conflicts"], dry_run["would_conflict"])
        self.assertEqual(len(rows), dry_run["distinct_activities"])
        self.assertEqual(sorted(row[1].isoformat() for row in rows), ["2026-10-05", "2026-12-31"])
        self.assertEqual(sorted(row[3]["km"] for row in rows), [10, 12])

    def test_repeated_conflict_events_create_one_audited_conflict(self):
        garmin = activity("garmin", "g1")
        strava = activity("strava", "s1")
        merged = activity("garmin", "g1", records=[
            {"source": "garmin", "source_activity_id": "g1"},
            {"source": "strava", "source_activity_id": "s1"},
        ])
        for day, item in enumerate((garmin, strava, merged, garmin, merged, garmin, merged), start=1):
            stamp = f"2026-10-{day:02d}T08:00:00Z"
            with psycopg.connect(self.url) as conn:
                conn.execute(
                    "insert into sync_history (document, received_at) values (%s,%s)",
                    (Jsonb({"received_at": stamp, "payload": {"summary": {"activities": [item]}}}), stamp),
                )

        predicted = repository.backfill_sync_history("owner-a", dry_run=True)
        applied = repository.backfill_sync_history("owner-a", dry_run=False)
        self.assertEqual(predicted["would_conflict"], 3)
        self.assertEqual(applied["conflicts"], 3)
        self.assertEqual(predicted["distinct_activities"], 2)
        with psycopg.connect(self.url) as conn:
            self.assertEqual(conn.execute("select count(*) from activity_conflicts").fetchone()[0], 1)


class BackfillTransactionUnitTests(unittest.TestCase):
    def test_dry_run_configures_read_only_repeatable_read_and_connection_timeouts(self):
        connection = MagicMock()
        connection.__enter__.return_value = connection
        connection.transaction.return_value.__enter__.return_value = None
        cursor = MagicMock()
        cursor.__enter__.return_value = cursor
        cursor.fetchmany.return_value = []
        connection.cursor.return_value = cursor
        snapshot_at = datetime.fromisoformat("2026-11-30T23:00:00+00:00")
        connection.execute.side_effect = [
            MagicMock(fetchone=MagicMock(return_value=(150000,))),
            MagicMock(fetchone=MagicMock(return_value=(snapshot_at, "snapshot-id"))),
            MagicMock(fetchone=MagicMock(return_value=None)),
        ]

        with patch.object(repository, "DATABASE_URL", "postgresql://test"), \
                patch.object(repository.psycopg, "connect") as connect:
            connect.return_value.__enter__.return_value = connection
            result = repository.backfill_sync_history("owner-a", dry_run=True)

        options = repository._backfill_connection_options("postgresql://test")
        connect.assert_called_once_with("postgresql://test", autocommit=True, options=options)
        self.assertEqual(connection.isolation_level, repository.psycopg.IsolationLevel.REPEATABLE_READ)
        self.assertTrue(connection.read_only)
        self.assertFalse(connection.autocommit)
        self.assertEqual(result["snapshot_id"], "snapshot-id")
        self.assertEqual(result["snapshot_captured_at"], snapshot_at.isoformat())
        self.assertIn("pg_current_snapshot", connection.execute.call_args_list[1].args[0])
        self.assertEqual(cursor.__exit__.call_count, 2)
        self.assertEqual(connection.cursor.call_args_list, [
            unittest.mock.call(name="activity_backfill_scan"),
            unittest.mock.call(name="activity_backfill_replay"),
        ])


class TwoPassSimulationUnitTests(unittest.TestCase):
    def test_document_digest_matches_python_numeric_equality(self):
        self.assertEqual(repository._document_digest({"value": 1}), repository._document_digest({"value": 1.0}))
        self.assertEqual(repository._document_digest({"value": True}), repository._document_digest({"value": 1}))

    def test_compaction_simulation_emits_identity_and_local_week_aggregates(self):
        garmin = activity("garmin", "g1", local_date="2026-10-04")
        linked = activity("garmin", "g1", km=11, local_date="2026-10-05", records=[
            {"source": "garmin", "source_activity_id": "g1"},
            {"source": "strava", "source_activity_id": "s2"},
        ])
        cycling = activity("strava", "s1", local_date="2026-12-31")
        cycling["sport"] = "cycling"
        conflict = activity("garmin", "g1", records=[
            {"source": "garmin", "source_activity_id": "g1"},
            {"source": "strava", "source_activity_id": "s2"},
            {"source": "strava", "source_activity_id": "s1"},
        ])
        corrected = activity("garmin", "g1", km=12, local_date="2026-10-05", records=linked["source_records"])
        events = [
            ({"payload": {"summary": {"activities": [item]}}}, datetime.fromisoformat(stamp))
            for stamp, item in [
                ("2026-10-02T08:00:00+00:00", garmin),
                ("2026-10-03T08:00:00+00:00", linked),
                ("2026-10-04T08:00:00+00:00", cycling),
                ("2026-10-05T08:00:00+00:00", conflict),
                ("2026-10-06T08:00:00+00:00", corrected),
            ]
        ]
        opened_and_closed = []

        class FakeCursor:
            def __init__(self, name):
                self.name = name
                self.offset = 0

            def __enter__(self):
                opened_and_closed.append(("open", self.name))
                return self

            def __exit__(self, exc_type, exc_value, traceback):
                opened_and_closed.append(("close", self.name))

            def execute(self, query):
                self.query = query

            def fetchmany(self, size):
                rows = events[self.offset:self.offset + size]
                self.offset += len(rows)
                return rows

        class FakeConnection:
            def cursor(self, name):
                return FakeCursor(name)

            def execute(self, query):
                return MagicMock(fetchone=MagicMock(return_value=None))

        result = {
            "snapshots": 0, "activity_records": 0, "first_sync": None, "last_sync": None,
            "planned_upserts": 0, "duplicate_candidates": 0, "would_link": 0,
            "would_conflict": 0,
        }
        repository._simulate_two_passes(FakeConnection(), result)

        self.assertEqual(result["snapshots"], 5)
        self.assertEqual(result["activity_records"], 5)
        self.assertEqual(result["planned_upserts"], 5)
        self.assertEqual(result["duplicate_candidates"], 3)
        self.assertEqual(result["would_link"], 1)
        self.assertEqual(result["would_conflict"], 1)
        self.assertEqual(result["distinct_activities"], 2)
        self.assertEqual(result["first_activity_date"], "2026-10-05")
        self.assertEqual(result["last_activity_date"], "2026-12-31")
        self.assertEqual(result["activities_by_sport"], {"cycling": 1, "running": 1})
        self.assertEqual(result["activities_by_iso_week"], {"2026-W41": 1, "2026-W53": 1})
        self.assertEqual(opened_and_closed, [
            ("open", "activity_backfill_scan"), ("close", "activity_backfill_scan"),
            ("open", "activity_backfill_replay"), ("close", "activity_backfill_replay"),
        ])

    def test_abort_callback_prevents_opening_the_second_cursor(self):
        document = {"payload": {"summary": {"activities": [activity("garmin", "g1")]}}}
        events = [(document, datetime.fromisoformat("2026-10-02T08:00:00+00:00"))]
        cursor_names = []

        class FakeCursor:
            def __init__(self, name):
                self.name = name
                self.offset = 0

            def __enter__(self):
                cursor_names.append(self.name)
                return self

            def __exit__(self, exc_type, exc_value, traceback):
                return None

            def execute(self, query):
                return None

            def fetchmany(self, size):
                rows = events[self.offset:self.offset + size]
                self.offset += len(rows)
                return rows

        class FakeConnection:
            def cursor(self, name):
                return FakeCursor(name)

            def execute(self, query):
                return MagicMock(fetchone=MagicMock(return_value=None))

        checks = 0

        def abort_before_replay():
            nonlocal checks
            checks += 1
            if checks == 6:
                raise backfill_cli.BackfillAborted("stop requested")

        result = {
            "snapshots": 0, "activity_records": 0, "first_sync": None, "last_sync": None,
            "planned_upserts": 0, "duplicate_candidates": 0, "would_link": 0,
            "would_conflict": 0,
        }
        with self.assertRaisesRegex(backfill_cli.BackfillAborted, "stop requested"):
            repository._simulate_two_passes(FakeConnection(), result, abort_before_replay)
        self.assertEqual(cursor_names, ["activity_backfill_scan"])
