import os
import unittest
import uuid
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from threading import Barrier

import psycopg
from psycopg import sql
from psycopg.types.json import Jsonb

from app import store

DATABASE_URL_ENV = "STAGE2A_TEST_DATABASE_URL"
MIGRATION_PATH = Path(__file__).resolve().parents[1] / "migrations" / "20261211_create_training_plan_activity_links.sql"
ACTIVITIES_MIGRATION_PATH = Path(__file__).resolve().parents[1] / "migrations" / "20261130_create_activities.sql"


@unittest.skipUnless(os.getenv(DATABASE_URL_ENV), "requires disposable Stage 2a PostgreSQL")
class TrainingPlanActivityMigrationTests(unittest.TestCase):
    def setUp(self):
        self.base_url = os.environ[DATABASE_URL_ENV]
        options = psycopg.conninfo.conninfo_to_dict(self.base_url)
        if options.get("host") not in {"127.0.0.1", "localhost", "::1"}:
            raise RuntimeError("Stage 2a migration tests require a loopback PostgreSQL host")
        if not (options.get("dbname") or "").startswith("stage2a_test"):
            raise RuntimeError("Stage 2a migration tests require a dedicated disposable database")

        self.schema = "stage2a_" + uuid.uuid4().hex
        with psycopg.connect(self.base_url, autocommit=True) as conn:
            conn.execute(sql.SQL("CREATE SCHEMA {}").format(sql.Identifier(self.schema)))
        self.addCleanup(self.drop_schema)
        self.database_url = psycopg.conninfo.make_conninfo(
            self.base_url,
            options=f"-csearch_path={self.schema}",
        )
        with psycopg.connect(self.database_url) as conn:
            store.ensure_schema(conn)
            conn.execute(ACTIVITIES_MIGRATION_PATH.read_text(encoding="utf-8"))

    def drop_schema(self):
        with psycopg.connect(self.base_url, autocommit=True) as conn:
            conn.execute(
                sql.SQL("DROP SCHEMA IF EXISTS {} CASCADE").format(sql.Identifier(self.schema))
            )

    def run_migration(self):
        conn = psycopg.connect(self.database_url, autocommit=True)
        try:
            conn.execute(MIGRATION_PATH.read_text(encoding="utf-8"))
        finally:
            conn.close()

    def add_plan(self, plan_id, owner_id="owner-a", revision=1):
        with psycopg.connect(self.database_url) as conn:
            conn.execute(
                """
                INSERT INTO training_plans
                    (id, owner_id, status, start_date, end_date, objective, mode, document, revision)
                VALUES (%s, %s, 'superseded', '2026-12-01', '2026-12-07', '10K', 'running', %s, %s)
                """,
                (plan_id, owner_id, Jsonb({"test_plan": plan_id}), revision),
            )

    def add_session(self, session_id, plan_id, owner_id="owner-a", activity_id=None, sport="running", status="planned"):
        with psycopg.connect(self.database_url) as conn:
            sequence = conn.execute(
                "SELECT COALESCE(MAX(sequence), -1) + 1 FROM planned_sessions "
                "WHERE training_plan_id = %s AND session_date = '2026-12-02'",
                (plan_id,),
            ).fetchone()[0]
            conn.execute(
                """
                INSERT INTO planned_sessions
                    (id, training_plan_id, owner_id, session_date, sequence, sport, session_type,
                     status, optional, completed_activity_id, document)
                VALUES (%s, %s, %s, '2026-12-02', %s, %s, 'easy', %s, false, %s, %s)
                """,
                (session_id, plan_id, owner_id, sequence, sport, status, activity_id, Jsonb({"title": session_id})),
            )

    def add_activity(self, activity_id, owner_id="owner-a", sport="running"):
        with psycopg.connect(self.database_url) as conn:
            conn.execute(
                """
                INSERT INTO activities
                    (id, owner_id, activity_date, sport, document, last_seen_at)
                VALUES (%s, %s, '2026-12-02', %s, %s, now())
                """,
                (activity_id, owner_id, sport, Jsonb({"test_activity": str(activity_id)})),
            )

    def fetchall(self, query, params=()):
        with psycopg.connect(self.database_url) as conn:
            return conn.execute(query, params).fetchall()

    def assert_migration_rolled_back(self):
        with psycopg.connect(self.database_url) as conn:
            self.assertIsNone(conn.execute("SELECT to_regclass('training_plan_revisions')").fetchone()[0])
            self.assertIsNone(conn.execute("SELECT to_regclass('planned_session_activities')").fetchone()[0])
            self.assertIsNone(conn.execute("SELECT to_regclass('training_plan_activity_audit')").fetchone()[0])
            self.assertEqual(
                conn.execute(
                    "SELECT count(*) FROM pg_constraint WHERE conrelid IN "
                    "('training_plans'::regclass, 'planned_sessions'::regclass) AND conname IN "
                    "('training_plans_owner_id_id_key', 'planned_sessions_owner_id_id_key', "
                    "'planned_sessions_owner_plan_id_id_key')"
                ).fetchone()[0],
                0,
            )

    def assert_rejected_atomically(self):
        with self.assertRaises(psycopg.Error):
            self.run_migration()
        self.assert_migration_rolled_back()

    def test_empty_and_whitespace_legacy_values_create_no_import(self):
        self.add_plan("plan-empty")
        for session_id, legacy in (("session-null", None), ("session-empty", ""), ("session-space", " \t\n")):
            self.add_session(session_id, "plan-empty", activity_id=legacy)

        self.run_migration()

        self.assertEqual(self.fetchall("SELECT count(*) FROM planned_session_activities")[0][0], 0)
        self.assertEqual(self.fetchall("SELECT count(*) FROM training_plan_revisions")[0][0], 0)
        self.assertEqual(self.fetchall("SELECT count(*) FROM training_plan_activity_audit")[0][0], 0)
        self.assertEqual(
            self.fetchall("SELECT id, completed_activity_id FROM planned_sessions ORDER BY id"),
            [("session-empty", ""), ("session-null", None), ("session-space", " \t\n")],
        )

    def test_uuid_and_activity_prefix_import_snapshot_and_audit(self):
        activity_uuid = uuid.uuid4()
        prefixed_uuid = uuid.uuid4()
        self.add_plan("plan-a")
        self.add_plan("plan-b", revision=3)
        self.add_session("session-a", "plan-a", activity_id=str(activity_uuid), status="partial")
        self.add_session("session-a-empty", "plan-a", activity_id="")
        self.add_session("session-b", "plan-b", activity_id=f"activity:{prefixed_uuid}", status="completed")
        self.add_activity(activity_uuid)
        self.add_activity(prefixed_uuid)
        original_sessions = self.fetchall(
            "SELECT id, status, completed_activity_id FROM planned_sessions ORDER BY id"
        )

        self.run_migration()

        self.assertEqual(
            self.fetchall(
                "SELECT owner_id, session_id, activity_id, position "
                "FROM planned_session_activities ORDER BY session_id"
            ),
            [("owner-a", "session-a", activity_uuid, 0), ("owner-a", "session-b", prefixed_uuid, 0)],
        )
        revisions = self.fetchall(
            "SELECT plan_id, owner_id, revision, snapshot, actor_id, change_summary "
            "FROM training_plan_revisions ORDER BY plan_id"
        )
        self.assertEqual([(row[0], row[1], row[2]) for row in revisions], [("plan-a", "owner-a", 1), ("plan-b", "owner-a", 3)])
        self.assertEqual(revisions[0][3]["plan"]["id"], "plan-a")
        self.assertEqual(len(revisions[0][3]["sessions"]), 2)
        self.assertEqual(revisions[0][3]["sessions"][0]["completed_activity_id"], str(activity_uuid))
        self.assertEqual(revisions[0][4:], ("migration:20261211", "Import legacy completed_activity_id links"))
        self.assertEqual(
            self.fetchall("SELECT action, count(*) FROM training_plan_activity_audit GROUP BY action"),
            [("legacy_import", 2)],
        )
        self.assertEqual(
            self.fetchall("SELECT id FROM training_plan_activity_audit ORDER BY id")[0][0].split(":", 1)[0],
            "legacy-import",
        )
        self.assertEqual(
            self.fetchall("SELECT id, status, completed_activity_id FROM planned_sessions ORDER BY id"),
            original_sessions,
        )

    def test_repeated_migration_is_a_noop(self):
        activity_uuid = uuid.uuid4()
        self.add_plan("plan-repeat")
        self.add_session("session-repeat", "plan-repeat", activity_id=f" activity:{activity_uuid} ")
        self.add_activity(activity_uuid)

        self.run_migration()
        before = (
            self.fetchall("SELECT * FROM training_plan_revisions ORDER BY plan_id, revision"),
            self.fetchall("SELECT * FROM planned_session_activities ORDER BY session_id, position"),
            self.fetchall("SELECT * FROM training_plan_activity_audit ORDER BY id"),
        )
        self.run_migration()
        after = (
            self.fetchall("SELECT * FROM training_plan_revisions ORDER BY plan_id, revision"),
            self.fetchall("SELECT * FROM planned_session_activities ORDER BY session_id, position"),
            self.fetchall("SELECT * FROM training_plan_activity_audit ORDER BY id"),
        )
        self.assertEqual(after, before)

    def test_malformed_legacy_value_rolls_back_schema_and_data(self):
        self.add_plan("plan-malformed")
        self.add_session("session-malformed", "plan-malformed", activity_id="not-an-activity-id")
        self.assert_rejected_atomically()
        self.assertEqual(
            self.fetchall("SELECT completed_activity_id FROM planned_sessions WHERE id = 'session-malformed'"),
            [("not-an-activity-id",)],
        )

    def test_missing_activity_rolls_back_schema_and_data(self):
        self.add_plan("plan-orphan")
        self.add_session("session-orphan", "plan-orphan", activity_id=str(uuid.uuid4()))
        self.assert_rejected_atomically()

    def test_foreign_owner_activity_rolls_back_schema_and_data(self):
        activity_uuid = uuid.uuid4()
        self.add_plan("plan-owner")
        self.add_session("session-owner", "plan-owner", activity_id=str(activity_uuid))
        self.add_activity(activity_uuid, owner_id="owner-b")
        self.assert_rejected_atomically()

    def test_session_owner_mismatch_rolls_back_schema_and_data(self):
        activity_uuid = uuid.uuid4()
        self.add_plan("plan-session-owner")
        self.add_session("session-session-owner", "plan-session-owner", owner_id="owner-b", activity_id=str(activity_uuid))
        self.add_activity(activity_uuid)
        self.assert_rejected_atomically()

    def test_incompatible_sport_rolls_back_schema_and_data(self):
        activity_uuid = uuid.uuid4()
        self.add_plan("plan-sport")
        self.add_session("session-sport", "plan-sport", activity_id=str(activity_uuid), sport="cycling")
        self.add_activity(activity_uuid, sport="running")
        self.assert_rejected_atomically()

    def test_duplicate_legacy_activity_across_plans_rolls_back(self):
        activity_uuid = uuid.uuid4()
        self.add_plan("plan-duplicate-a")
        self.add_plan("plan-duplicate-b")
        self.add_session("session-duplicate-a", "plan-duplicate-a", activity_id=str(activity_uuid))
        self.add_session("session-duplicate-b", "plan-duplicate-b", activity_id=str(activity_uuid))
        self.add_activity(activity_uuid)
        self.assert_rejected_atomically()

    def test_existing_link_conflict_is_not_hidden_on_rerun(self):
        activity_uuid = uuid.uuid4()
        self.add_plan("plan-conflict")
        self.add_session("session-conflict", "plan-conflict", activity_id=str(activity_uuid))
        self.add_activity(activity_uuid)
        self.run_migration()
        with psycopg.connect(self.database_url) as conn:
            conn.execute(
                "UPDATE planned_session_activities SET position = 1 "
                "WHERE session_id = 'session-conflict'"
            )

        with self.assertRaises(psycopg.Error):
            self.run_migration()
        self.assertEqual(
            self.fetchall("SELECT position FROM planned_session_activities WHERE session_id = 'session-conflict'"),
            [(1,)],
        )

    def test_existing_snapshot_conflict_is_not_hidden_on_rerun(self):
        activity_uuid = uuid.uuid4()
        self.add_plan("plan-snapshot-conflict")
        self.add_session("session-snapshot-conflict", "plan-snapshot-conflict", activity_id=str(activity_uuid))
        self.add_activity(activity_uuid)
        self.run_migration()
        with psycopg.connect(self.database_url) as conn:
            conn.execute(
                "UPDATE training_plan_revisions SET snapshot = %s WHERE plan_id = 'plan-snapshot-conflict'",
                (Jsonb({"conflict": True}),),
            )

        with self.assertRaises(psycopg.Error):
            self.run_migration()
        self.assertEqual(
            self.fetchall("SELECT snapshot FROM training_plan_revisions WHERE plan_id = 'plan-snapshot-conflict'"),
            [({"conflict": True},)],
        )

    def test_existing_audit_conflict_is_not_hidden_on_rerun(self):
        activity_uuid = uuid.uuid4()
        self.add_plan("plan-audit-conflict")
        self.add_session("session-audit-conflict", "plan-audit-conflict", activity_id=str(activity_uuid))
        self.add_activity(activity_uuid)
        self.run_migration()
        with psycopg.connect(self.database_url) as conn:
            conn.execute(
                "UPDATE training_plan_activity_audit SET details = %s",
                (Jsonb({"conflict": True}),),
            )

        with self.assertRaises(psycopg.Error):
            self.run_migration()
        self.assertEqual(
            self.fetchall("SELECT details FROM training_plan_activity_audit"),
            [({"conflict": True},)],
        )

    def test_parent_constraints_protect_owner_scope_and_history(self):
        activity_uuid = uuid.uuid4()
        self.add_plan("plan-protected")
        self.add_plan("plan-other")
        self.add_session("session-protected", "plan-protected", activity_id=str(activity_uuid))
        self.add_session("session-other", "plan-other")
        self.add_activity(activity_uuid)
        self.run_migration()

        self.assertEqual(
            self.fetchall("SELECT count(*) FROM pg_indexes WHERE schemaname = %s AND indexname IN "
                          "('planned_session_activities_owner_session_position_idx', "
                          "'training_plan_activity_audit_owner_plan_created_idx')", (self.schema,))[0][0],
            2,
        )
        with self.assertRaises(psycopg.errors.ForeignKeyViolation):
            with psycopg.connect(self.database_url) as conn:
                conn.execute(
                    "INSERT INTO planned_session_activities (owner_id, session_id, activity_id, position) "
                    "VALUES ('owner-b', 'session-protected', %s, 1)",
                    (uuid.uuid4(),),
                )
        with self.assertRaises(psycopg.errors.ForeignKeyViolation):
            with psycopg.connect(self.database_url) as conn:
                conn.execute(
                    "INSERT INTO training_plan_activity_audit "
                    "(id, owner_id, plan_id, session_id, actor_id, action) "
                    "VALUES ('wrong-plan-session', 'owner-a', 'plan-protected', 'session-other', "
                    "'test-actor', 'result_changed')"
                )
        for statement in (
            "DELETE FROM training_plans WHERE id = 'plan-protected'",
            "DELETE FROM planned_sessions WHERE id = 'session-protected'",
            "DELETE FROM activities WHERE id = %s",
        ):
            with self.subTest(statement=statement):
                with self.assertRaises(psycopg.errors.ForeignKeyViolation):
                    with psycopg.connect(self.database_url) as conn:
                        if "%s" in statement:
                            conn.execute(statement, (activity_uuid,))
                        else:
                            conn.execute(statement)

    def test_database_uniqueness_serializes_competing_links_across_plans(self):
        activity_uuid = uuid.uuid4()
        self.add_plan("plan-race-a")
        self.add_plan("plan-race-b")
        self.add_session("session-race-a", "plan-race-a")
        self.add_session("session-race-b", "plan-race-b")
        self.add_activity(activity_uuid)
        self.run_migration()
        barrier = Barrier(2)

        def link(session_id):
            try:
                with psycopg.connect(self.database_url) as conn:
                    barrier.wait(timeout=10)
                    conn.execute(
                        "INSERT INTO planned_session_activities (owner_id, session_id, activity_id, position) "
                        "VALUES ('owner-a', %s, %s, 0)",
                        (session_id, activity_uuid),
                    )
                return "linked"
            except psycopg.errors.UniqueViolation:
                return "conflict"

        with ThreadPoolExecutor(max_workers=2) as executor:
            outcomes = list(executor.map(link, ("session-race-a", "session-race-b")))

        self.assertCountEqual(outcomes, ["linked", "conflict"])
        self.assertEqual(
            self.fetchall("SELECT count(*) FROM planned_session_activities WHERE activity_id = %s", (activity_uuid,))[0][0],
            1,
        )


if __name__ == "__main__":
    unittest.main()