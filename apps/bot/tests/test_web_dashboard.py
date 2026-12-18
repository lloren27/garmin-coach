import unittest
from datetime import date, datetime
from pathlib import Path
from unittest.mock import patch
from zoneinfo import ZoneInfo

import psycopg
from fastapi.testclient import TestClient
from app import activity_repository, main
from app.web_dashboard import build_dashboard, week_bounds

MADRID = ZoneInfo("Europe/Madrid")
NOW = datetime(2026, 11, 29, 12, 0, tzinfo=MADRID)
SYNC = {
    "received_at": "2026-11-29T10:00:00+00:00",
    "payload": {
        "summary": {"activities": [
            {"id": "snapshot-run", "date": "2026-11-24", "sport": "running", "km": 99, "duration_s": 3600},
        ]},
        "activity_provider_status": {"garmin": {"status": "ok", "last_success_at": "2026-11-29T09:00:00Z"}},
        "wellness": {"provider_status": {"zepp": {"status": "api_error", "last_success_at": "2026-11-28T08:00:00Z"}}},
    },
}


def persisted_activity(activity_id, day, sport, document, *, started_at=None, last_seen_at="2026-11-29T10:00:00Z", has_conflict=False):
    return {
        "id": activity_id, "activity_date": date.fromisoformat(day),
        "started_at_utc": datetime.fromisoformat(started_at.replace("Z", "+00:00")) if started_at else None,
        "sport": sport, "document": document,
        "last_seen_at": datetime.fromisoformat(last_seen_at.replace("Z", "+00:00")),
        "has_conflict": has_conflict,
    }


class DashboardCalculationTests(unittest.TestCase):
    def test_calendar_week_separates_sports_and_marks_today_incomplete(self):
        activities = [
            persisted_activity("run", "2026-11-23", "running", {"km": 10, "duration_s": 3600}),
            persisted_activity("bike", "2026-11-24", "cycling", {"km": 40, "duration_s": 5400}),
            persisted_activity("strength", "2026-11-29", "strength", {"km": 0, "duration_s": 1800}),
            persisted_activity("old", "2026-11-22", "running", {"km": 99, "duration_s": 1000}),
        ]
        result = build_dashboard(activities, SYNC, "2026-11-23", NOW)
        self.assertEqual(result["week"], {"start": "2026-11-23", "end": "2026-11-29", "in_progress": True, "today_incomplete": True})
        self.assertEqual(result["sports"]["running"], {"sessions": 1, "duration_minutes": 60, "distance_km": 10.0})
        self.assertEqual(result["sports"]["cycling"], {"sessions": 1, "duration_minutes": 90, "distance_km": 40.0})
        self.assertEqual(result["sports"]["strength"], {"sessions": 1, "duration_minutes": 30})
        self.assertEqual([x["id"] for x in result["activities"]], ["strength", "bike", "run"])
        self.assertEqual(result["data_status"], "fresh")
        self.assertEqual(result["latest_activity_seen_at"], "2026-11-29T10:00:00+00:00")
        self.assertEqual(result["providers"]["activity"]["garmin"]["status"], "ok")
        self.assertEqual(result["providers"]["wellness"]["zepp"]["status"], "api_error")
        self.assertNotIn("last_error", str(result))

    def test_missing_sync_keeps_persisted_activities_and_freshness_unknown(self):
        activities = [persisted_activity("run", "2026-11-23", "running", {"km": 10, "duration_s": 3600})]
        result = build_dashboard(activities, None, "2026-11-23", NOW)
        self.assertEqual(result["data_status"], "missing")
        self.assertEqual(result["sports"]["running"]["sessions"], 1)
        self.assertEqual(result["activities"][0]["id"], "run")
        self.assertEqual(result["latest_activity_seen_at"], "2026-11-29T10:00:00+00:00")

    def test_week_bounds_cover_monday_sunday_year_change_and_leap_day(self):
        self.assertEqual(week_bounds("2026-12-28", NOW), (date(2026, 12, 28), date(2027, 1, 4)))
        self.assertEqual(week_bounds("2024-02-26", NOW), (date(2024, 2, 26), date(2024, 3, 4)))
        with self.assertRaises(ValueError):
            week_bounds("2026-11-24", NOW)
        with self.assertRaises(ValueError):
            week_bounds("20261123", NOW)

    def test_default_week_uses_madrid_and_future_monday_is_valid(self):
        now = datetime(2026, 11, 30, 0, 30, tzinfo=MADRID)
        self.assertEqual(week_bounds(None, now), (date(2026, 11, 30), date(2026, 12, 7)))
        result = build_dashboard([], None, "2026-12-07", now)
        self.assertEqual(result["week"]["start"], "2026-12-07")
        self.assertFalse(result["week"]["in_progress"])

    def test_activity_date_not_utc_start_controls_week_and_conflicts_mark_totals_provisional(self):
        activity = persisted_activity(
            "run", "2026-11-23", "running", {"km": 10, "duration_s": 3600},
            started_at="2026-11-22T23:30:00Z", has_conflict=True,
        )
        result = build_dashboard([activity], None, "2026-11-23", NOW)
        self.assertEqual(result["activities"][0]["date"], "2026-11-23")
        self.assertEqual(result["activities"][0]["started_at"], "2026-11-22T23:30:00+00:00")
        self.assertEqual(result["conflicted_activities"], 1)
        self.assertTrue(result["totals_provisional"])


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
        self.wellness_range = self.enterContext(patch.object(main.store, "load_wellness_range", return_value={}))

    def test_dashboard_adds_weekly_load_comparison_and_form(self):
        rows = [
            persisted_activity("ride", "2026-11-24", "cycling", {"km": 60, "duration_s": 7200, "training_load": 120,
                                                                 "normalized_power": 230, "ftp_at_activity": 280}),
            persisted_activity("old-ride", "2026-11-17", "cycling", {"km": 40, "duration_s": 5400, "training_load": 80}),
        ]
        self.wellness_range.return_value = {
            "2026-11-29": {"ctl": {"value": 63, "source": "intervals"}, "atl": {"value": 80, "source": "intervals"},
                           "tsb": {"value": -17, "source": "intervals"}},
            "2026-11-22": {"ctl": {"value": 60, "source": "intervals"}, "atl": {"value": 55, "source": "intervals"}},
        }
        with patch.object(activity_repository, "read_activity_range", return_value=rows), \
             patch.object(main, "load_sync", return_value=SYNC), \
             patch.object(main, "datetime", wraps=datetime) as fake_datetime:
            fake_datetime.now.return_value = NOW
            response = self.client.get("/api/web/dashboard?week=2026-11-23")
        body = response.json()
        self.assertEqual(response.status_code, 200)
        self.assertEqual([item["id"] for item in body["activities"]], ["ride"])
        self.assertEqual(body["activities"][0]["training_load"], 120)
        self.assertEqual(body["activities"][0]["intensity"]["level"], "moderate")
        self.assertEqual(body["load"]["total"], 120)
        self.assertEqual(body["load"]["previous_weeks_average"], 80)
        self.assertEqual(body["load"]["change_pct"], 50)
        self.assertEqual(body["form"]["status"], "productive")
        self.assertEqual(body["form"]["ctl_change_7d"], 3.0)
        self.assertEqual(body["form"]["source"], "intervals")

    def test_wellness_failure_keeps_the_dashboard(self):
        self.wellness_range.side_effect = psycopg.OperationalError("boom")
        with self.assertLogs(main.logger, level="ERROR"), \
             patch.object(activity_repository, "read_activity_range", return_value=[]), \
             patch.object(main, "load_sync", return_value=SYNC):
            response = self.client.get("/api/web/dashboard?week=2026-11-23")
        self.assertEqual(response.status_code, 200)
        self.assertIsNone(response.json()["form"])

    def test_dashboard_uses_only_persisted_activities_not_snapshot_activities(self):
        persisted = persisted_activity("persisted-run", "2026-11-24", "running", {"km": 10, "duration_s": 3600})
        with patch.object(activity_repository, "read_activity_range", return_value=[persisted]) as read_range, \
             patch.object(main, "load_sync", return_value=SYNC):
            response = self.client.get("/api/web/dashboard?week=2026-11-23")
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json()["sports"]["running"]["distance_km"], 10.0)
        self.assertEqual([item["id"] for item in response.json()["activities"]], ["persisted-run"])
        read_range.assert_called_once_with("owner-a", date(2026, 10, 26), date(2026, 11, 30))

    def test_historical_dashboard_uses_persisted_week_beyond_sync_window(self):
        old_activity = persisted_activity("old-run", "2025-02-17", "running", {"km": 5, "duration_s": 1800})
        with patch.object(activity_repository, "read_activity_range", return_value=[old_activity]), \
             patch.object(main, "load_sync", return_value=SYNC):
            response = self.client.get("/api/web/dashboard?week=2025-02-17")
        self.assertEqual(response.status_code, 200)
        self.assertEqual([item["id"] for item in response.json()["activities"]], ["old-run"])
        self.assertEqual(response.json()["sports"]["running"]["distance_km"], 5.0)

    def test_dashboard_keeps_persisted_activities_when_sync_metadata_is_missing(self):
        persisted = persisted_activity("persisted-run", "2026-11-24", "running", {"km": 10, "duration_s": 3600})
        with patch.object(activity_repository, "read_activity_range", return_value=[persisted]), \
             patch.object(main, "load_sync", return_value=None):
            response = self.client.get("/api/web/dashboard?week=2026-11-23")
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json()["data_status"], "missing")
        self.assertEqual(response.json()["sports"]["running"]["sessions"], 1)
        self.assertEqual([item["id"] for item in response.json()["activities"]], ["persisted-run"])

    def test_empty_persisted_range_is_successful_and_has_no_latest_activity(self):
        with patch.object(activity_repository, "read_activity_range", return_value=[]), \
             patch.object(main, "load_sync", return_value=SYNC):
            response = self.client.get("/api/web/dashboard?week=2026-11-23")
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json()["activities"], [])
        self.assertIsNone(response.json()["latest_activity_seen_at"])

    def test_invalid_week_is_rejected_before_reading_data(self):
        with patch.object(activity_repository, "read_activity_range") as read_range:
            self.assertEqual(self.client.get("/api/web/dashboard?week=2026-11-24").status_code, 422)
            read_range.assert_not_called()

    def test_unlinked_account_is_not_used_to_read_activities_or_sync(self):
        main.app.dependency_overrides[main.require_web_account] = lambda: {"owner_id": "owner-b"}
        with patch.object(activity_repository, "read_activity_range") as read_range, patch.object(main, "load_sync") as load_sync:
            self.assertEqual(self.client.get("/api/web/dashboard?week=2026-11-23").status_code, 404)
        read_range.assert_not_called()
        load_sync.assert_not_called()

    def test_database_errors_are_sanitized_as_service_unavailable(self):
        with self.assertLogs(main.logger, level="ERROR"):
            with patch.object(activity_repository, "read_activity_range", side_effect=psycopg.OperationalError("secret database detail")), \
                 patch.object(main, "load_sync") as load_sync:
                response = self.client.get("/api/web/dashboard?week=2026-11-23")
        self.assertEqual(response.status_code, 503)
        self.assertNotIn("secret database detail", response.text)
        load_sync.assert_not_called()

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

    def test_web_app_manifest_and_icons_are_served(self):
        with patch.object(main, "WEB_DIST", Path(__file__).resolve().parents[3] / "apps" / "web" / "dist"):
            manifest = self.client.get("/manifest.webmanifest")
            self.assertEqual(manifest.status_code, 200)
            self.assertIn("application/manifest+json", manifest.headers["content-type"])
            self.assertEqual(manifest.json()["display"], "standalone")
            for name in ("icon-192.png", "icon-512.png", "icon-maskable-512.png", "apple-touch-icon.png"):
                icon = self.client.get("/" + name)
                self.assertEqual(icon.status_code, 200, name)
                self.assertEqual(icon.headers["content-type"], "image/png")
            index = self.client.get("/")
            self.assertIn("manifest-src 'self'", index.headers["content-security-policy"])
            self.assertIn('rel="manifest"', index.text)
