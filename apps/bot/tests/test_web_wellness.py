from __future__ import annotations

import json
import importlib.util
import os
import uuid
import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

from fastapi.testclient import TestClient

from app import main, store


class WebWellnessTests(unittest.TestCase):
    def setUp(self) -> None:
        self.client = TestClient(main.app, base_url="https://coach.example.test")
        self.addCleanup(self.client.close)
        self.enterContext(patch.object(main, "settings", type("Settings", (), {
            "web_enabled": True, "web_wellness_enabled": True, "web_public_origin": "https://coach.example.test",
            "web_sync_owner_id": "owner-a", "web_trusted_proxy_ips": "",
        })()))
        self.enterContext(patch.object(main.web_auth, "DATABASE_URL", "postgresql://unused"))
        main.app.dependency_overrides[main.require_web_account] = lambda: {"owner_id": "owner-a"}
        self.addCleanup(main.app.dependency_overrides.clear)

    def test_disabled_flag_hides_endpoint_and_does_not_read_data(self) -> None:
        with patch.object(main.settings, "web_wellness_enabled", False), \
             patch.object(store, "load_wellness_day") as read_day:
            response = self.client.get("/api/web/wellness?date=2026-09-22")
        self.assertEqual(response.status_code, 404)
        read_day.assert_not_called()

    def test_unauthenticated_cannot_read_wellness(self) -> None:
        main.app.dependency_overrides.pop(main.require_web_account)
        response = self.client.get("/api/web/wellness?date=2026-09-22")
        self.assertEqual(response.status_code, 401)

    def test_sources_and_optional_fields_are_preserved(self) -> None:
        effective = {"date": "2026-09-22", "sleep": {"source": "zepp", "total_minutes": 400},
                     "resting_hr": {"source": "garmin", "value": 50},
                     "steps": {"source": "unknown", "value": 4}}
        with patch.object(store, "load_wellness_day", return_value=effective):
            response = self.client.get("/api/web/wellness?date=2026-09-22")
        self.assertEqual(response.json(), {"date": "2026-09-22", "sleep": effective["sleep"],
                                           "resting_hr": effective["resting_hr"]})

    def test_rejects_owner_query_and_future_dates(self) -> None:
        self.assertEqual(self.client.get("/api/web/wellness?owner_id=owner-b").status_code, 422)
        self.assertEqual(self.client.get("/api/web/wellness?date=9999-12-31").status_code, 422)

    def test_reads_requested_historical_day_for_authenticated_owner(self) -> None:
        effective = {"date": "2026-09-22", "steps": {"value": 0, "source": "zepp"},
                     "private": "do not return"}
        with patch.object(store, "load_wellness_day", return_value=effective, create=True) as read_day, \
             patch.object(main, "load_sync", side_effect=AssertionError("global sync read")), \
             patch.object(main, "load_sync_history", side_effect=AssertionError("global history read")):
            response = self.client.get("/api/web/wellness?date=2026-09-22")
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json(), {"date": "2026-09-22", "steps": {"value": 0, "source": "zepp"}})
        read_day.assert_called_once_with("owner-a", "2026-09-22")

    def test_other_owner_cannot_read_wellness(self) -> None:
        main.app.dependency_overrides[main.require_web_account] = lambda: {"owner_id": "owner-b"}
        with patch.object(store, "load_wellness_day", create=True) as read_day:
            response = self.client.get("/api/web/wellness?date=2026-09-22")
        self.assertEqual(response.status_code, 404)
        read_day.assert_not_called()

    def test_missing_day_returns_date_only(self) -> None:
        with patch.object(store, "load_wellness_day", return_value=None, create=True):
            response = self.client.get("/api/web/wellness?date=2026-09-22")
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json(), {"date": "2026-09-22"})


class WellnessDayStoreTests(unittest.TestCase):
    def test_file_read_uses_exact_owner_and_date(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "wellness_history.json"
            path.write_text(json.dumps({
                "owner-a": {"2026-09-22": {"effective": {"date": "2026-09-22", "steps": {"value": 10}}}},
                "owner-b": {"2026-09-22": {"effective": {"date": "2026-09-22", "steps": {"value": 99}}}},
            }))
            with patch.object(store, "DATABASE_URL", None), patch.object(store, "WELLNESS_HISTORY_FILE", path):
                self.assertEqual(store.load_wellness_day("owner-a", "2026-09-22")["steps"]["value"], 10)
                self.assertIsNone(store.load_wellness_day("owner-a", "2026-09-21"))

    def test_postgres_read_filters_owner_date_and_effective_source_without_ddl(self) -> None:
        conn = Mock()
        conn.__enter__ = Mock(return_value=conn)
        conn.__exit__ = Mock(return_value=False)
        conn.execute.return_value.fetchone.return_value = ({"date": "2026-09-22"},)
        with patch.object(store, "DATABASE_URL", "postgresql://unused"), \
             patch("psycopg.connect", return_value=conn):
            result = store.load_wellness_day("owner-a", "2026-09-22")
        self.assertEqual(result, {"date": "2026-09-22"})
        self.assertEqual(conn.execute.call_count, 2)
        self.assertIn("READ ONLY", conn.execute.call_args_list[0].args[0].upper())
        query_call = conn.execute.call_args_list[1]
        self.assertIn("wellness_daily", query_call.args[0])
        self.assertIn("owner_id = %s", query_call.args[0])
        self.assertIn("wellness_date = %s", query_call.args[0])
        self.assertIn("source = 'effective'", query_call.args[0])
        self.assertEqual(query_call.args[1], ("owner-a", "2026-09-22"))


@unittest.skipUnless(os.getenv("STAGE2A_TEST_DATABASE_URL"), "requires disposable PostgreSQL")
class WellnessPostgresIntegrationTests(unittest.TestCase):
    def setUp(self) -> None:
        import psycopg
        from psycopg import sql

        base_url = os.environ["STAGE2A_TEST_DATABASE_URL"]
        options = psycopg.conninfo.conninfo_to_dict(base_url)
        if options.get("host") not in {"127.0.0.1", "localhost", "::1"} or not (options.get("dbname") or "").startswith("stage2a_test"):
            raise RuntimeError("Wellness tests require a dedicated loopback stage2a_test database")
        self.schema = "wellness_" + uuid.uuid4().hex
        with psycopg.connect(base_url, autocommit=True) as conn:
            conn.execute(sql.SQL("CREATE SCHEMA {}").format(sql.Identifier(self.schema)))
        def drop_schema():
            with psycopg.connect(base_url, autocommit=True) as conn:
                conn.execute(sql.SQL("DROP SCHEMA {} CASCADE").format(sql.Identifier(self.schema)))
        self.addCleanup(drop_schema)
        url = psycopg.conninfo.make_conninfo(base_url, options=f"-csearch_path={self.schema}")
        self.enterContext(patch.object(store, "DATABASE_URL", url))
        self.enterContext(patch.object(main, "settings", type("Settings", (), {
            "web_enabled": True, "web_wellness_enabled": True,
            "web_public_origin": "https://coach.example.test", "web_sync_owner_id": "owner-a",
            "web_trusted_proxy_ips": "",
        })()))
        self.client = TestClient(main.app, base_url="https://coach.example.test")
        self.addCleanup(self.client.close)
        main.app.dependency_overrides[main.require_web_account] = lambda: {"owner_id": "owner-a"}
        self.addCleanup(main.app.dependency_overrides.clear)

    def test_persisted_effective_values_follow_existing_policy_and_owner(self) -> None:
        resolver_path = Path(__file__).resolve().parents[2] / "sync-local/garmin_sync/wellness_resolver.py"
        spec = importlib.util.spec_from_file_location("wellness_resolver_integration", resolver_path)
        resolver = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(resolver)
        day = "2026-09-22"
        garmin = {"steps": {"value": 100}, "resting_hr": {"value": 55},
                  "vo2max": {"value": 46}, "stress": {"avg": 22},
                  "sleep": {"total_minutes": 400, "start": "2026-09-21T22:00:00Z", "end": "2026-09-22T05:00:00Z"}}
        zepp = {"steps": {"value": 0}, "resting_hr": {"value": 51}, "stress": {"avg": 17},
                "atl": {"value": 12}, "sleep": {"total_minutes": 420}}
        effective = resolver.resolve_wellness(garmin, zepp, day)
        self.assertEqual(effective["steps"], {"value": 0, "source": "zepp"})
        self.assertEqual(effective["resting_hr"]["source"], "zepp")
        self.assertEqual(effective["sleep"]["source"], "garmin")
        self.assertEqual(effective["stress"]["source"], "zepp")
        self.assertEqual(effective["atl"]["source"], "zepp")
        self.assertEqual(effective["vo2max"]["source"], "garmin")
        self.assertNotIn("ctl", effective)
        store.upsert_wellness_days_postgres({"garmin": {day: garmin}, "zepp": {day: zepp},
                                            "history": {day: {"effective": effective}}}, "owner-a")
        other = resolver.resolve_wellness({"steps": {"value": 9999}}, {}, day)
        store.upsert_wellness_days_postgres({"history": {day: {"effective": other}}}, "owner-b")
        response = self.client.get(f"/api/web/wellness?date={day}")
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json(), effective)
        self.assertEqual(self.client.get("/api/web/wellness?date=2026-09-21").json(), {"date": "2026-09-21"})
        main.app.dependency_overrides[main.require_web_account] = lambda: {"owner_id": "owner-b"}
        self.assertEqual(self.client.get(f"/api/web/wellness?date={day}").status_code, 404)
        with patch.object(main.settings, "web_sync_owner_id", "owner-b"):
            self.assertEqual(self.client.get(f"/api/web/wellness?date={day}").json(), other)
            self.assertEqual(self.client.get("/api/web/wellness?date=2026-09-21").json(), {"date": "2026-09-21"})
        main.app.dependency_overrides[main.require_web_account] = lambda: {"owner_id": "owner-a"}
        with patch.object(main.settings, "web_wellness_enabled", False):
            self.assertEqual(self.client.get(f"/api/web/wellness?date={day}").status_code, 404)
        self.assertEqual(store.load_wellness_day("owner-b", day), other)


if __name__ == "__main__":
    unittest.main()
