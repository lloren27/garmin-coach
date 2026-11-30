import unittest
from datetime import datetime
from pathlib import Path
from unittest.mock import patch
from zoneinfo import ZoneInfo

from fastapi.testclient import TestClient
from app import main
from app.web_dashboard import build_dashboard

MADRID = ZoneInfo("Europe/Madrid")
NOW = datetime(2026, 11, 29, 12, 0, tzinfo=MADRID)
SYNC = {
    "received_at": "2026-11-29T10:00:00+00:00",
    "payload": {
        "summary": {"activities": [
            {"id": "run", "date": "2026-11-23", "sport": "running", "km": 10, "duration_s": 3600},
            {"id": "bike", "date": "2026-11-24", "sport": "cycling", "km": 40, "duration_s": 5400},
            {"id": "strength", "date": "2026-11-29", "sport": "strength", "km": 0, "duration_s": 1800},
            {"id": "old", "date": "2026-11-22", "sport": "running", "km": 99, "duration_s": 1000},
        ]},
        "activity_provider_status": {"garmin": {"status": "ok", "last_success_at": "2026-11-29T09:00:00Z"}},
        "wellness": {"provider_status": {"zepp": {"status": "api_error", "last_success_at": "2026-11-28T08:00:00Z"}}},
    },
}


class DashboardCalculationTests(unittest.TestCase):
    def test_calendar_week_separates_sports_and_marks_today_incomplete(self):
        result = build_dashboard(SYNC, "2026-11-23", NOW)
        self.assertEqual(result["week"], {"start": "2026-11-23", "end": "2026-11-29", "in_progress": True, "today_incomplete": True})
        self.assertEqual(result["sports"]["running"], {"sessions": 1, "duration_minutes": 60, "distance_km": 10.0})
        self.assertEqual(result["sports"]["cycling"], {"sessions": 1, "duration_minutes": 90, "distance_km": 40.0})
        self.assertEqual(result["sports"]["strength"], {"sessions": 1, "duration_minutes": 30})
        self.assertEqual([x["id"] for x in result["activities"]], ["strength", "bike", "run"])
        self.assertEqual(result["data_status"], "fresh")
        self.assertEqual(result["providers"]["activity"]["garmin"]["status"], "ok")
        self.assertEqual(result["providers"]["wellness"]["zepp"]["status"], "api_error")
        self.assertNotIn("last_error", str(result))

    def test_missing_sync_is_explicit_and_future_week_rejected(self):
        result = build_dashboard(None, "2026-11-23", NOW)
        self.assertEqual(result["data_status"], "missing")
        self.assertEqual(result["sports"]["running"]["sessions"], 0)
        with self.assertRaises(ValueError):
            build_dashboard(SYNC, "2026-11-24", NOW)

    def test_madrid_date_controls_week_at_utc_boundary(self):
        now = datetime(2026, 11, 30, 0, 30, tzinfo=MADRID)
        result = build_dashboard(SYNC, None, now)
        self.assertEqual(result["week"]["start"], "2026-11-30")
        self.assertEqual(result["sports"]["running"]["sessions"], 0)


class DashboardRouteTests(unittest.TestCase):
    def setUp(self):
        self.client = TestClient(main.app, base_url="https://coach.example.test")
        self.addCleanup(self.client.close)
        self.enterContext(patch.object(main, "settings", type("Settings", (), {
            "web_enabled": True, "web_public_origin": "https://coach.example.test",
            "web_sync_owner_id": "owner-a", "web_trusted_proxy_ips": "",
        })()))
        self.enterContext(patch.object(main.web_auth, "DATABASE_URL", "postgresql://unused"))
        main.app.dependency_overrides[main.require_web_account] = lambda: {"account_id": "a", "owner_id": "owner-a", "email": "a@test", "csrf_token": "x"}
        self.addCleanup(main.app.dependency_overrides.clear)

    def test_dashboard_requires_valid_monday_and_owner(self):
        with patch.object(main, "load_sync", return_value=SYNC):
            self.assertEqual(self.client.get("/api/web/dashboard?week=2026-11-24").status_code, 422)
            response = self.client.get("/api/web/dashboard?week=2026-11-23")
            self.assertEqual(response.status_code, 200)
            self.assertEqual(response.json()["week"]["start"], "2026-11-23")
        main.app.dependency_overrides[main.require_web_account] = lambda: {"owner_id": "other"}
        self.assertEqual(self.client.get("/api/web/dashboard?week=2026-11-23").status_code, 404)

    def test_dashboard_reports_missing_owner_binding(self):
        with patch.object(main.settings, "web_sync_owner_id", None):
            self.assertEqual(self.client.get("/api/web/dashboard?week=2026-11-23").status_code, 503)

    def test_spa_fallback_and_cache_headers(self):
        with patch.object(main, "WEB_DIST", Path(__file__).resolve().parents[3] / "apps" / "web" / "dist"):
            self.assertEqual(self.client.get("/api/web/unknown").status_code, 404)
            index = self.client.get("/history/2026-11")
            self.assertEqual(index.status_code, 200)
            self.assertIn("no-store", index.headers["cache-control"])
            assets = list(main.WEB_DIST.glob("assets/*"))
            self.assertTrue(assets)
            asset = self.client.get("/assets/" + assets[0].name)
            self.assertEqual(asset.status_code, 200)
            self.assertIn("immutable", asset.headers["cache-control"])
