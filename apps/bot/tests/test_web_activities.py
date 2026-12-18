import unittest
from datetime import date, datetime, timezone
from unittest.mock import patch

from fastapi.testclient import TestClient

from app import main
from app.web_dashboard import build_dashboard
from app.web_activities import (
    aggregate_activities,
    get_activity_detail,
    get_activity_month,
    project_activity,
)


class ActivityProjectionTests(unittest.TestCase):
    def row(self, *, sport="running", document=None, has_conflict=False):
        return {
            "id": "activity-uuid",
            "activity_date": date(2026, 11, 23),
            "started_at_utc": datetime(2026, 11, 22, 23, 30, tzinfo=timezone.utc),
            "sport": sport,
            "document": document or {},
            "last_seen_at": datetime(2026, 11, 29, 10, tzinfo=timezone.utc),
            "has_conflict": has_conflict,
        }

    def test_projection_uses_persisted_date_and_normalizes_started_at(self):
        result = project_activity(self.row(document={"duration_s": 3600, "km": 10.126}))
        self.assertEqual(result, {
            "id": "activity-uuid", "date": "2026-11-23",
            "started_at": "2026-11-22T23:30:00+00:00", "sport": "running",
            "duration_minutes": 60, "distance_km": 10.13,
            "has_conflict": False, "last_seen_at": "2026-11-29T10:00:00+00:00",
            "training_load": None, "intensity": None,
        })

    def test_invalid_metrics_do_not_contribute_and_strength_has_no_distance(self):
        for invalid in (True, -1, float("inf"), float("nan"), 10 ** 400, "60", None):
            with self.subTest(value=invalid):
                result = project_activity(self.row(document={"duration_s": invalid, "km": invalid}))
                self.assertIsNone(result["duration_minutes"])
                self.assertIsNone(result["distance_km"])
        strength = project_activity(self.row(sport="strength", document={"duration_s": 1800, "km": 20}))
        self.assertEqual(strength["duration_minutes"], 30)
        self.assertIsNone(strength["distance_km"])

    def test_aggregate_counts_conflicting_rows_once_and_marks_totals_provisional(self):
        activities = [
            project_activity(self.row(document={"duration_s": 3600, "km": 10}, has_conflict=True)),
            project_activity(self.row(document={"duration_s": 1800, "km": 5}, has_conflict=True)),
        ]
        result = aggregate_activities(activities)
        self.assertEqual(result["sports"]["running"], {
            "sessions": 2, "duration_minutes": 90, "distance_km": 15.0,
        })
        self.assertEqual(result["conflicted_activities"], 2)
        self.assertTrue(result["totals_provisional"])


class ActivityServiceTests(unittest.TestCase):
    def row(self, activity_id, *, sport="running", document=None, has_conflict=False):
        return {
            "id": activity_id,
            "activity_date": date(2026, 11, 23),
            "started_at_utc": datetime(2026, 11, 22, 23, 30, tzinfo=timezone.utc),
            "sport": sport,
            "document": document or {},
            "last_seen_at": datetime(2026, 11, 29, 10, tzinfo=timezone.utc),
            "has_conflict": has_conflict,
        }

    def test_month_uses_full_filtered_aggregates_and_projects_only_page(self):
        first = self.row("11111111-1111-4111-8111-111111111111", document={"duration_s": 3600, "km": 10})
        second = self.row("22222222-2222-4222-8222-222222222222", document={"duration_s": 1800, "km": 5}, has_conflict=True)
        repository_result = {"items": [first], "aggregate_rows": [first, second], "total": 2}
        with patch("app.web_activities.activity_repository.read_activity_month", return_value=repository_result) as read_month:
            result = get_activity_month("owner-a", "2026-11", None, 1, 0)

        read_month.assert_called_once_with("owner-a", date(2026, 11, 1), date(2026, 12, 1), None, 1, 0)
        self.assertEqual(result["month"], "2026-11")
        self.assertEqual(result["range"], {"start": "2026-11-01", "end_exclusive": "2026-12-01"})
        self.assertEqual(result["items"][0]["id"], first["id"])
        self.assertNotIn("document", result["items"][0])
        self.assertNotIn("last_seen_at", result["items"][0])
        self.assertEqual((result["total"], result["limit"], result["offset"], result["has_more"]), (2, 1, 0, True))
        self.assertEqual(result["sports"]["running"]["sessions"], 2)
        self.assertEqual(result["conflicted_activities"], 1)
        self.assertTrue(result["totals_provisional"])

    def test_month_validation_is_strict_and_rejects_unsupported_sports(self):
        with patch("app.web_activities.activity_repository.read_activity_month") as read_month:
            for month in ("2026-1", "2026-13", "2026-02-01", "202602", " 2026-02"):
                with self.subTest(month=month), self.assertRaises(ValueError):
                    get_activity_month("owner-a", month, None, 50, 0)
            for sport in ("skiing", "RUNNING", ""):
                with self.subTest(sport=sport), self.assertRaises(ValueError):
                    get_activity_month("owner-a", "2026-02", sport, 50, 0)
            for limit, offset in ((0, 0), (101, 0), (50, -1)):
                with self.subTest(limit=limit, offset=offset), self.assertRaises(ValueError):
                    get_activity_month("owner-a", "2026-02", None, limit, offset)
            read_month.assert_not_called()

    def test_month_bounds_cover_all_month_lengths_and_year_rollover(self):
        expected = {
            "2025-02": "2025-03-01",
            "2024-02": "2024-03-01",
            "2026-04": "2026-05-01",
            "2026-01": "2026-02-01",
            "2026-12": "2027-01-01",
        }
        with patch("app.web_activities.activity_repository.read_activity_month", return_value={
            "items": [], "aggregate_rows": [], "total": 0,
        }):
            for month, end_exclusive in expected.items():
                with self.subTest(month=month):
                    result = get_activity_month("owner-a", month, None, 50, 0)
                    self.assertEqual(result["range"]["end_exclusive"], end_exclusive)

    def test_detail_returns_allowlisted_metrics_and_unique_provider_names(self):
        row = self.row(
            "11111111-1111-4111-8111-111111111111",
            document={"duration_s": 3650, "km": 12.34, "avg_hr": 145, "max_hr": 190,
                      "secret": "do not expose", "source_activity_id": "provider-id"},
        )
        row["sources"] = ["garmin", "strava", "garmin"]
        with patch("app.web_activities.activity_repository.read_activity_detail", return_value=row) as read_detail:
            result = get_activity_detail("owner-a", row["id"])

        read_detail.assert_called_once()
        self.assertEqual(result["sources"], ["garmin", "strava"])
        self.assertEqual(result["duration_s"], 3650)
        self.assertEqual(result["distance_km"], 12.34)
        self.assertEqual(result["avg_hr"], 145)
        self.assertEqual(result["max_hr"], 190)
        self.assertNotIn("document", result)
        self.assertNotIn("secret", str(result))
        self.assertNotIn("provider-id", str(result))

    def test_detail_omits_invalid_optional_metrics_and_keeps_strength_distance_null(self):
        row = self.row("11111111-1111-4111-8111-111111111111", sport="strength",
                       document={"duration_s": True, "km": 20, "avg_hr": float("nan"), "max_hr": -1})
        row["sources"] = []
        with patch("app.web_activities.activity_repository.read_activity_detail", return_value=row):
            result = get_activity_detail("owner-a", row["id"])
        self.assertIsNone(result["distance_km"])
        self.assertNotIn("duration_s", result)
        self.assertNotIn("avg_hr", result)
        self.assertNotIn("max_hr", result)

    def test_detail_returns_none_for_missing_or_foreign_activity(self):
        with patch("app.web_activities.activity_repository.read_activity_detail", return_value=None):
            self.assertIsNone(get_activity_detail("owner-a", "11111111-1111-4111-8111-111111111111"))

    def test_month_history_matches_weekly_dashboard_across_month_boundary(self):
        rows = [
            self.row("11111111-1111-4111-8111-111111111111", document={"duration_s": 3600, "km": 10}),
            self.row("22222222-2222-4222-8222-222222222222", sport="cycling",
                     document={"duration_s": 1800, "km": 20}, has_conflict=True),
            self.row("33333333-3333-4333-8333-333333333333", sport="swimming", document={"duration_s": 1200}),
        ]
        rows[0]["activity_date"] = date(2026, 10, 31)
        rows[0]["started_at_utc"] = datetime(2026, 11, 1, 0, 30, tzinfo=timezone.utc)
        rows[1]["activity_date"] = date(2026, 11, 1)
        rows[2]["activity_date"] = date(2026, 11, 1)

        def monthly_result(owner_id, start, end_exclusive, sport, limit, offset):
            matching = [row for row in rows if start <= row["activity_date"] < end_exclusive]
            return {"items": matching[offset:offset + limit], "aggregate_rows": matching, "total": len(matching)}

        with patch("app.web_activities.activity_repository.read_activity_month", side_effect=monthly_result):
            october = get_activity_month("owner-a", "2026-10", None, 100, 0)
            november = get_activity_month("owner-a", "2026-11", None, 100, 0)

        history_week = [
            item for item in october["items"] + november["items"]
            if "2026-10-26" <= item["date"] < "2026-11-02" and item["sport"] in {"running", "cycling", "strength"}
        ]
        dashboard = build_dashboard(rows, None, "2026-10-26", datetime(2026, 11, 4, tzinfo=timezone.utc))
        self.assertEqual({item["id"] for item in history_week}, {item["id"] for item in dashboard["activities"]})
        self.assertEqual(
            aggregate_activities(history_week)["sports"],
            {sport: dashboard["sports"][sport] for sport in ("running", "cycling", "strength")}
            | {"swimming": {"sessions": 0, "duration_minutes": 0, "distance_km": 0.0},
               "other": {"sessions": 0, "duration_minutes": 0, "distance_km": 0.0}},
        )
        self.assertEqual(aggregate_activities(history_week)["conflicted_activities"], dashboard["conflicted_activities"])


class ActivityRouteTests(unittest.TestCase):
    def setUp(self):
        self.client = TestClient(main.app, base_url="https://coach.example.test")
        self.addCleanup(self.client.close)
        self.enterContext(patch.object(main, "settings", type("Settings", (), {
            "web_enabled": True, "web_public_origin": "https://coach.example.test",
            "web_sync_owner_id": "owner-a", "web_trusted_proxy_ips": "",
        })()))
        self.enterContext(patch.object(main.web_auth, "DATABASE_URL", "postgresql://unused"))
        main.app.dependency_overrides[main.require_web_account] = lambda: {
            "account_id": "account-a", "owner_id": "owner-a", "email": "a@example.test", "csrf_token": "csrf",
        }
        self.addCleanup(main.app.dependency_overrides.clear)

    def test_month_route_uses_authenticated_owner_and_does_not_load_sync(self):
        month_data = {"month": "2026-11", "range": {"start": "2026-11-01", "end_exclusive": "2026-12-01"},
                      "sport": None, "items": [], "total": 0, "limit": 50, "offset": 0, "has_more": False,
                      "sports": {}, "conflicted_activities": 0, "totals_provisional": False}
        with patch.object(main, "get_activity_month", return_value=month_data) as get_month, \
             patch.object(main, "load_sync") as load_sync:
            response = self.client.get("/api/web/activities?month=2026-11")
        self.assertEqual(response.status_code, 200)
        get_month.assert_called_once_with("owner-a", "2026-11", None, 50, 0)
        load_sync.assert_not_called()

    def test_detail_route_hides_foreign_and_nonexistent_ids_identically(self):
        with patch.object(main, "get_activity_detail", return_value=None) as get_detail, \
             patch.object(main, "load_sync") as load_sync:
            response = self.client.get("/api/web/activities/11111111-1111-4111-8111-111111111111")
        self.assertEqual(response.status_code, 404)
        get_detail.assert_called_once_with("owner-a", "11111111-1111-4111-8111-111111111111")
        load_sync.assert_not_called()

    def test_detail_rejects_owner_query_and_sanitizes_database_errors(self):
        with patch.object(main, "get_activity_detail") as get_detail:
            response = self.client.get("/api/web/activities/11111111-1111-4111-8111-111111111111?owner_id=owner-b")
        self.assertEqual(response.status_code, 422)
        get_detail.assert_not_called()
        with patch.object(main, "get_activity_detail", side_effect=RuntimeError("private detail record")):
            with self.assertLogs(main.logger, level="ERROR"):
                response = self.client.get("/api/web/activities/11111111-1111-4111-8111-111111111111")
        self.assertEqual(response.status_code, 503)
        self.assertNotIn("private detail record", response.text)

    def test_owner_id_query_is_rejected_and_database_errors_are_sanitized(self):
        with patch.object(main, "get_activity_month") as get_month:
            response = self.client.get("/api/web/activities?month=2026-11&owner_id=owner-b")
        self.assertEqual(response.status_code, 422)
        get_month.assert_not_called()
        with patch.object(main, "get_activity_month", side_effect=RuntimeError("private database detail")):
            with self.assertLogs(main.logger, level="ERROR"):
                response = self.client.get("/api/web/activities?month=2026-11")
        self.assertEqual(response.status_code, 503)
        self.assertNotIn("private database detail", response.text)

    def test_invalid_month_sport_and_pagination_are_rejected(self):
        with patch("app.web_activities.activity_repository.read_activity_month") as read_month:
            for query in (
                "month=2026-1", "month=2026-02-01", "month=2026-13",
                "month=2026-11&sport=skiing", "month=2026-11&limit=0",
                "month=2026-11&limit=101", "month=2026-11&offset=-1",
            ):
                with self.subTest(query=query):
                    self.assertEqual(self.client.get(f"/api/web/activities?{query}").status_code, 422)
            read_month.assert_not_called()

    def test_invalid_detail_uuid_is_rejected(self):
        response = self.client.get("/api/web/activities/not-a-uuid")
        self.assertEqual(response.status_code, 422)

    def test_routes_return_404_when_web_is_disabled(self):
        main.app.dependency_overrides.clear()
        with patch.object(main.settings, "web_enabled", False):
            self.assertEqual(self.client.get("/api/web/activities?month=2026-11").status_code, 404)
            self.assertEqual(
                self.client.get("/api/web/activities/11111111-1111-4111-8111-111111111111").status_code,
                404,
            )


if __name__ == "__main__":
    unittest.main()