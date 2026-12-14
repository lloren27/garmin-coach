import os
import secrets
import unittest
import uuid
from dataclasses import replace
from datetime import datetime
from pathlib import Path
from unittest.mock import MagicMock, patch
from zoneinfo import ZoneInfo

import psycopg
from fastapi.testclient import TestClient
from psycopg import sql
from psycopg.types.json import Jsonb

from app import config, main, store, web_auth, web_training_plans

MADRID = ZoneInfo("Europe/Madrid")


def training_plan(start_date="2026-01-02", end_date="2026-01-08", **overrides):
    plan = {
        "id": "plan-a",
        "revision": 1,
        "start_date": start_date,
        "end_date": end_date,
        "objective": "Preparar una carrera",
        "mode": "running",
        "owner_id": "owner-a",
        "document": {"private": "do not expose"},
        "sessions": [
            {
                "id": "session-later", "date": "2026-01-04", "sequence": 1,
                "sport": "running", "session_type": "easy", "status": "planned",
                "title": "Rodaje suave", "duration_min": 45, "owner_id": "private-owner",
            },
            {
                "id": "session-first", "date": "2026-01-03", "sequence": 0,
                "sport": "running", "session_type": "long", "status": "planned",
                "distance_km": 12,
            },
        ],
        "phases": [{"name": "Base", "start_date": "2026-01-02", "end_date": "2026-01-08"}],
    }
    plan.update(overrides)
    return plan


class TrainingPlanProjectionTests(unittest.TestCase):
    def get_plan(self, value, now):
        with patch.object(web_training_plans, "load_active_training_plan_postgres", return_value=value) as load:
            result = web_training_plans.get_web_training_plan("owner-a", now=now)
        load.assert_called_once_with("owner-a", read_only=True)
        return result

    def test_no_plan_returns_empty_state(self):
        self.assertEqual(self.get_plan(None, datetime(2026, 1, 1, 12, tzinfo=MADRID)), {"state": "none", "plan": None})

    def test_classifies_plan_by_madrid_calendar_day(self):
        cases = (("2026-01-01", "not_started"), ("2026-01-02", "current"), ("2026-01-08", "current"),
                 ("2026-01-09", "finished"))
        for day, expected in cases:
            with self.subTest(day=day):
                result = self.get_plan(training_plan(), datetime.fromisoformat(f"{day}T12:00:00+01:00"))
                self.assertEqual(result["state"], expected)

    def test_projects_allowlisted_fields_and_sorts_sessions(self):
        result = self.get_plan(training_plan(), datetime(2026, 1, 4, 12, tzinfo=MADRID))
        self.assertEqual([item["id"] for item in result["plan"]["sessions"]], ["session-first", "session-later"])
        self.assertEqual(result["plan"]["sessions"][1]["title"], "Rodaje suave")
        self.assertNotIn("owner_id", result["plan"])
        self.assertNotIn("document", result["plan"])
        self.assertNotIn("owner_id", result["plan"]["sessions"][1])
        self.assertEqual(result["plan"]["phases"], [{
            "name": "Base", "start_date": "2026-01-02", "end_date": "2026-01-08",
        }])

    def test_invalid_date_ranges_are_rejected(self):
        with self.assertRaises(ValueError):
            self.get_plan(training_plan(start_date="2026-01-09", end_date="2026-01-02"),
                          datetime(2026, 1, 4, 12, tzinfo=MADRID))


class TrainingPlanStorageTests(unittest.TestCase):
    def test_read_only_mode_skips_schema_setup_and_starts_read_only_transaction(self):
        connection = MagicMock()
        connection.__enter__.return_value = connection
        connection.execute.return_value.fetchone.return_value = None
        with patch.object(store, "DATABASE_URL", "postgresql://unused"), \
             patch("psycopg.connect", return_value=connection), \
             patch.object(store, "ensure_schema") as ensure_schema:
            self.assertIsNone(store.load_active_training_plan_postgres("owner-a", read_only=True))
        ensure_schema.assert_not_called()
        self.assertEqual(connection.execute.call_args_list[0].args[0], "SET TRANSACTION READ ONLY")

    def test_default_mode_keeps_existing_schema_setup_behavior(self):
        connection = MagicMock()
        connection.__enter__.return_value = connection
        connection.execute.return_value.fetchone.return_value = None
        with patch.object(store, "DATABASE_URL", "postgresql://unused"), \
             patch("psycopg.connect", return_value=connection), \
             patch.object(store, "ensure_schema") as ensure_schema:
            self.assertIsNone(store.load_active_training_plan_postgres("owner-a"))
        ensure_schema.assert_called_once_with(connection)


class TrainingPlanRouteTests(unittest.TestCase):
    def setUp(self):
        self.client = TestClient(main.app, base_url="https://coach.example.test")
        self.addCleanup(self.client.close)
        self.enterContext(patch.object(main, "settings", replace(
            main.settings,
            web_enabled=True,
            web_public_origin="https://coach.example.test",
            web_sync_owner_id="owner-a",
        )))
        self.enterContext(patch.object(web_auth, "DATABASE_URL", "postgresql://unused"))
        main.app.dependency_overrides[main.require_web_account] = lambda: {
            "account_id": "account-a", "owner_id": "owner-a", "email": "a@example.test", "csrf_token": "csrf",
        }
        self.addCleanup(main.app.dependency_overrides.clear)

    def test_authenticated_route_returns_the_owner_plan_without_writes(self):
        expected = {"state": "none", "plan": None}
        with patch.object(web_training_plans, "get_web_training_plan", return_value=expected) as get_plan, \
             patch.object(main, "load_sync") as load_sync, \
             patch.object(main, "save_training_plan") as save_plan:
            response = self.client.get("/api/web/training-plan")
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json(), {**expected, "capabilities": {"activity_links": False, "activity_writes": False}})
        get_plan.assert_called_once_with("owner-a")
        load_sync.assert_not_called()
        save_plan.assert_not_called()

    def test_owner_query_and_mismatched_owner_are_rejected(self):
        with patch.object(web_training_plans, "get_web_training_plan") as get_plan:
            self.assertEqual(self.client.get("/api/web/training-plan?owner_id=owner-a").status_code, 422)
            main.app.dependency_overrides[main.require_web_account] = lambda: {"owner_id": "owner-b"}
            self.assertEqual(self.client.get("/api/web/training-plan").status_code, 404)
        get_plan.assert_not_called()

    def test_read_failure_returns_sanitized_service_unavailable(self):
        with self.assertLogs(main.logger, level="ERROR"):
            with patch.object(web_training_plans, "get_web_training_plan", side_effect=RuntimeError("private detail")):
                response = self.client.get("/api/web/training-plan")
        self.assertEqual(response.status_code, 503)
        self.assertNotIn("private detail", response.text)

    def test_missing_session_and_disabled_web_are_rejected(self):
        main.app.dependency_overrides.pop(main.require_web_account)
        with patch.object(web_auth, "read_web_session", return_value=None):
            self.assertEqual(self.client.get("/api/web/training-plan").status_code, 401)
        with patch.object(main, "settings", replace(main.settings, web_enabled=False)):
            self.assertEqual(self.client.get("/api/web/training-plan").status_code, 404)

    def test_writes_cannot_be_enabled_without_activity_link_reads(self):
        with self.assertRaises(ValueError):
            replace(
                config.settings,
                training_plan_activity_links_enabled=False,
                training_plan_activity_writes_enabled=True,
            )


@unittest.skipUnless(os.getenv("WEB_TEST_DATABASE_URL"), "requires disposable WEB_TEST_DATABASE_URL")
class TrainingPlanStageOneCompatibilityTests(unittest.TestCase):
    def setUp(self):
        self.base_url = os.environ["WEB_TEST_DATABASE_URL"]
        self.schema = "stage1_plan_compat_" + uuid.uuid4().hex
        with psycopg.connect(self.base_url, autocommit=True) as conn:
            conn.execute(sql.SQL("create schema {}").format(sql.Identifier(self.schema)))
        self.addCleanup(self.drop_schema)
        self.url = psycopg.conninfo.make_conninfo(self.base_url, options=f"-csearch_path={self.schema}")
        with psycopg.connect(self.url) as conn:
            store.ensure_schema(conn)
            migration = Path(__file__).resolve().parents[1] / "migrations" / "20261129_create_web_accounts.sql"
            conn.execute(migration.read_text(encoding="utf-8"))

        self.accounts = {owner: str(uuid.uuid4()) for owner in ("owner-a", "owner-b", "empty-owner")}
        self.tokens = {owner: secrets.token_urlsafe(32) for owner in self.accounts}
        with psycopg.connect(self.url) as conn:
            for owner, account_id in self.accounts.items():
                conn.execute(
                    "insert into web_accounts (id, owner_id, email, password_hash) values (%s, %s, %s, 'test-only')",
                    (account_id, owner, f"{owner}@example.test"),
                )
                conn.execute(
                    "insert into web_sessions (id, account_id, token_hash, csrf_secret, expires_at) "
                    "values (%s, %s, %s, 'test-csrf', now() + interval '1 day')",
                    (str(uuid.uuid4()), account_id, web_auth._token_hash(self.tokens[owner])),
                )
            for owner, plan_id, objective in (("owner-a", "plan-a", "10K"), ("owner-b", "plan-b", "Half marathon")):
                conn.execute(
                    "insert into training_plans "
                    "(id, owner_id, status, start_date, end_date, objective, mode, document) "
                    "values (%s, %s, 'active', '2026-12-01', '2026-12-07', %s, 'running', %s)",
                    (plan_id, owner, objective, Jsonb({"phases": []})),
                )
                conn.execute(
                    "insert into planned_sessions "
                    "(id, training_plan_id, owner_id, session_date, sequence, sport, session_type, status, document) "
                    "values (%s, %s, %s, '2026-12-02', 0, 'running', 'easy', 'planned', %s)",
                    (f"session-{owner}", plan_id, owner, Jsonb({"title": f"Run {owner}", "duration_min": 40})),
                )
        self.enterContext(patch.object(store, "DATABASE_URL", self.url))
        self.enterContext(patch.object(web_auth, "DATABASE_URL", self.url))
        self.enterContext(patch.object(config, "settings", replace(
            config.settings,
            training_plan_activity_links_enabled=False,
            training_plan_activity_writes_enabled=False,
        )))
        self.enterContext(patch.object(main, "settings", replace(
            main.settings, web_enabled=True, web_public_origin="https://coach.example.test", web_sync_owner_id="owner-a",
            training_plan_activity_links_enabled=False, training_plan_activity_writes_enabled=False,
        )))
        self.client = TestClient(main.app, base_url="https://coach.example.test")
        self.addCleanup(self.client.close)

    def drop_schema(self):
        with psycopg.connect(self.base_url, autocommit=True) as conn:
            conn.execute(sql.SQL("drop schema if exists {} cascade").format(sql.Identifier(self.schema)))

    def snapshot(self):
        with psycopg.connect(self.url) as conn:
            return (
                conn.execute("select id, owner_id, status, document from training_plans order by id").fetchall(),
                conn.execute("select id, training_plan_id, owner_id, status, document from planned_sessions order by id").fetchall(),
                conn.execute("select id, owner_id, email from web_accounts order by id").fetchall(),
                conn.execute("select id, account_id, token_hash from web_sessions order by id").fetchall(),
            )

    def test_historical_shape_owner_isolation_empty_account_and_read_integrity(self):
        before = self.snapshot()
        self.client.cookies.set(main.WEB_SESSION_COOKIE, self.tokens["owner-a"])
        response = self.client.get("/api/web/training-plan")
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json()["plan"]["objective"], "10K")
        self.assertEqual([session["title"] for session in response.json()["plan"]["sessions"]], ["Run owner-a"])
        self.assertEqual(self.client.get("/api/web/training-plan?owner_id=owner-b").status_code, 422)

        self.client.cookies.set(main.WEB_SESSION_COOKIE, self.tokens["owner-b"])
        self.assertEqual(self.client.get("/api/web/training-plan").status_code, 404)
        with patch.object(main, "settings", replace(main.settings, web_sync_owner_id="owner-b")):
            response = self.client.get("/api/web/training-plan")
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json()["plan"]["objective"], "Half marathon")

        self.client.cookies.set(main.WEB_SESSION_COOKIE, self.tokens["empty-owner"])
        with patch.object(main, "settings", replace(main.settings, web_sync_owner_id="empty-owner")):
            self.assertEqual(self.client.get("/api/web/training-plan").json(), {"state": "none", "plan": None, "capabilities": {"activity_links": False, "activity_writes": False}})
        self.assertEqual(self.snapshot(), before)
