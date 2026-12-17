"""Goals/events routes against an isolated PostgreSQL schema."""
import os
import unittest
import uuid
from dataclasses import replace
from pathlib import Path
from unittest.mock import patch

import psycopg
from fastapi.testclient import TestClient

from app import events_catalog, main, store, web_auth

ORIGIN = "https://coach.example.test"
MIGRATION = Path(__file__).resolve().parents[1] / "migrations" / "20261217_create_events_and_goals.sql"


@unittest.skipUnless(os.getenv("WEB_TEST_DATABASE_URL"), "requires disposable WEB_TEST_DATABASE_URL")
class WebGoalsRoutesTests(unittest.TestCase):
    def setUp(self):
        self.base_url = os.environ["WEB_TEST_DATABASE_URL"]
        self.schema = "web_goals_test_" + uuid.uuid4().hex
        with psycopg.connect(self.base_url) as conn:
            conn.execute(f"create schema {self.schema}")
        self.addCleanup(self.drop_schema)
        self.url = psycopg.conninfo.make_conninfo(self.base_url, options=f"-csearch_path={self.schema}")
        self.enterContext(patch.object(web_auth, "DATABASE_URL", self.url))
        self.enterContext(patch.object(events_catalog, "DATABASE_URL", self.url))
        self.settings = replace(main.settings, web_enabled=True, web_public_origin=ORIGIN,
                                sync_secret="internal-only", goals_enabled=True, web_sync_owner_id="owner-a")
        self.enterContext(patch.object(main, "settings", self.settings))
        web_auth.ensure_web_schema()
        with psycopg.connect(self.url, autocommit=True) as conn:
            conn.execute(MIGRATION.read_text(encoding="utf-8"))
        web_auth.create_initial_account("owner-a", "me@example.test", "strong-passphrase-123")
        self.client = TestClient(main.app, base_url=ORIGIN)
        self.addCleanup(self.client.close)
        login = self.client.post("/api/web/session", json={"email": "me@example.test", "password": "strong-passphrase-123"},
                                 headers={"Origin": ORIGIN})
        self.headers = {"Origin": ORIGIN, "x-csrf-token": login.json()["csrf_token"]}

    def drop_schema(self):
        with psycopg.connect(self.base_url) as conn:
            conn.execute(f"drop schema {self.schema} cascade")

    def test_flag_off_hides_routes(self):
        with patch.object(main, "settings", replace(self.settings, goals_enabled=False)):
            self.assertEqual(self.client.get("/api/web/events").status_code, 404)
            self.assertEqual(self.client.get("/goals", headers={"x-sync-secret": "internal-only"}).status_code, 404)

    def test_requires_login_csrf_and_sync_secret(self):
        anonymous = TestClient(main.app, base_url=ORIGIN)
        self.addCleanup(anonymous.close)
        self.assertEqual(anonymous.get("/api/web/goals").status_code, 401)
        no_csrf = self.client.post("/api/web/events", json={}, headers={"Origin": ORIGIN})
        self.assertEqual(no_csrf.status_code, 403)
        self.assertEqual(self.client.get("/goals", headers={"x-sync-secret": "wrong"}).status_code, 401)

    def test_search_create_goal_and_export_flow(self):
        payload = {"name": "Castellón Gravel Race", "sports": ["gravel"], "start_date": "2027-02-21", "country": "ES"}
        created = self.client.post("/api/web/events", json=payload, headers=self.headers).json()
        self.assertTrue(created["created"])
        self.assertEqual(self.client.post("/api/web/events", json={**payload, "name": "x"}, headers=self.headers).status_code, 422)
        duplicate = self.client.post("/api/web/events", json=payload, headers=self.headers).json()
        self.assertFalse(duplicate["created"])
        found = self.client.get("/api/web/events", params={"q": "castellon", "from": "2027-01-01"}).json()["events"]
        self.assertEqual([e["id"] for e in found], [created["event"]["id"]])
        self.assertEqual(self.client.get("/api/web/events", params={"from": "mañana"}).status_code, 422)
        goal = self.client.post("/api/web/goals", json={"event_id": created["event"]["id"], "priority": "A"},
                                headers=self.headers).json()
        self.assertEqual(self.client.patch(f"/api/web/goals/{uuid.uuid4()}", json={"priority": "B"},
                                           headers=self.headers).status_code, 404)
        sync = {"x-sync-secret": "internal-only"}
        self.assertEqual(self.client.get("/goals/intervals-exports", headers=sync).json()["goals"], [])
        self.client.patch(f"/api/web/goals/{goal['id']}", json={"export_to_intervals": True}, headers=self.headers)
        pending = self.client.get("/goals/intervals-exports", headers=sync).json()["goals"]
        self.assertEqual([g["id"] for g in pending], [goal["id"]])
        recorded = self.client.post(f"/goals/{goal['id']}/intervals-export", json={"ok": True, "intervals_event_id": "55"},
                                    headers=sync).json()
        self.assertEqual(recorded["intervals_export"], "exported")
        self.assertEqual(len(self.client.get("/goals", headers=sync).json()["goals"]), 1)

    def test_edit_event_route(self):
        created = self.client.post("/api/web/events", json={"name": "Castellón Gravel Race", "sports": ["gravel"],
                                                            "start_date": "2027-02-21",
                                                            "courses": [{"name": "Largo", "distance_km": 1000}]},
                                   headers=self.headers).json()["event"]
        edited = self.client.patch(f"/api/web/events/{created['id']}", json={"courses": [{"name": "Largo", "distance_km": 100}]},
                                   headers=self.headers)
        self.assertEqual(edited.status_code, 200)
        self.assertEqual(edited.json()["courses"][0]["distance_km"], 100.0)
        self.assertEqual(self.client.patch("/api/web/events/not-a-uuid", json={"name": "abc"}, headers=self.headers).status_code, 404)
        self.assertEqual(self.client.patch("/api/web/goals/not-a-uuid", json={"priority": "B"}, headers=self.headers).status_code, 404)
        self.assertEqual(self.client.patch(f"/api/web/events/{created['id']}", json={"courses": [{"name": "Largo", "distance_km": 5000}]},
                                           headers=self.headers).status_code, 422)

    def test_import_intervals_races_reports_errors(self):
        races = [
            {"id": 1, "category": "RACE_A", "name": "Millars UCI Gran Fondo", "start_date_local": "2027-03-14T00:00:00",
             "sports": ["cycling"]},
            {"id": 2, "category": "WORKOUT", "name": "Rodaje", "start_date_local": "2027-03-10T00:00:00"},
        ]
        result = self.client.post("/goals/import-intervals", json={"races": races},
                                  headers={"x-sync-secret": "internal-only"}).json()
        self.assertEqual(len(result["imported"]), 1)
        self.assertEqual(result["errors"][0]["id"], "2")
        goals = self.client.get("/api/web/goals").json()["goals"]
        self.assertEqual(goals[0]["event"]["name"], "Millars UCI Gran Fondo")

    def test_goal_plan_preview_and_save(self):
        self.enterContext(patch.object(store, "DATABASE_URL", self.url))
        self.enterContext(patch.object(main, "load_profile", return_value={"ftp": 281}))
        headers = self.headers
        self.assertEqual(self.client.post("/api/web/goals/plan/preview", json={}, headers=headers).status_code, 422)
        event = self.client.post("/api/web/events", json={"name": "Castellón Gravel Race", "sports": ["gravel"],
                                                          "start_date": "2027-02-21"}, headers=headers).json()["event"]
        self.client.post("/api/web/goals", json={"event_id": event["id"]}, headers=headers)
        preview = self.client.post("/api/web/goals/plan/preview", json={"availability": {"days": [1, 3, 5, 6]}},
                                   headers=headers)
        self.assertEqual(preview.status_code, 200)
        plan = preview.json()["plan"]
        self.assertEqual(plan["goal_plan"]["ftp"], 281)
        self.assertTrue(plan["sessions"])
        self.assertEqual(self.client.post("/api/web/goals/plan/preview", json={"availability": {"days": [9]}},
                                          headers=headers).status_code, 422)
        self.assertEqual(self.client.post("/api/web/goals/plan", json={}, headers=headers).status_code, 422)
        saved = self.client.post("/api/web/goals/plan", json={"confirm": True}, headers=headers)
        self.assertEqual(saved.status_code, 200)
        active = store.load_active_training_plan("owner-a")
        self.assertEqual(active["id"], saved.json()["plan_id"])
        self.assertTrue(active.get("goal_plan", {}).get("macro") or active.get("document", {}).get("goal_plan"))
        self.assertEqual(self.client.post("/api/web/goals/plan/adjust", json={"reason": "x"}, headers=headers).status_code, 422)
        proposal = self.client.post("/api/web/goals/plan/adjust", json={"reason": "fatigue"}, headers=headers).json()
        self.assertFalse(proposal["saved"])
        self.assertEqual(store.load_active_training_plan("owner-a")["id"], saved.json()["plan_id"])
        self.assertEqual(proposal["proposal"]["readiness"], "recovery")
        applied = self.client.post("/api/web/goals/plan/adjust", json={"reason": "fatigue", "confirm": True},
                                   headers=headers).json()
        self.assertTrue(applied["saved"])
        self.assertEqual(store.load_active_training_plan("owner-a")["id"], applied["plan_id"])


if __name__ == "__main__":
    unittest.main()
