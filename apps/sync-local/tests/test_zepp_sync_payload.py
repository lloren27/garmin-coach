from __future__ import annotations

import unittest
from datetime import date
from unittest.mock import patch

from garmin_sync import sync
from garmin_sync.sync import collect_wellness_history
from garmin_sync.wellness_models import NormalizedWellness, ProviderDayResult


DATES = [date(2026, 9, 20), date(2026, 9, 21), date(2026, 9, 22)]
GARMIN_SLEEP = {
    "dailySleepDTO": {
        "sleepTimeSeconds": 27000,
        "deepSleepSeconds": 4800,
        "lightSleepSeconds": 15000,
        "remSleepSeconds": 5700,
        "awakeSleepSeconds": 1500,
        "sleepStartTimestampGMT": 1758483000000,
        "sleepEndTimestampGMT": 1758510000000,
    },
    "sleepScores": {"overall": {"value": 80}},
}


class FakeGarmin:
    def __init__(self, sleeps: dict[str, dict] | None = None) -> None:
        self.sleeps = sleeps or {}

    def get_user_summary(self, day: str) -> dict:
        return {"totalSteps": 5000, "restingHeartRate": 50, "calendarDate": day}

    def login(self, _tokenstore: str) -> None:
        return None

    def get_sleep_data(self, day: str) -> dict:
        return self.sleeps.get(day, {})

    def get_rhr_day(self, day: str) -> dict:
        return {"restingHeartRate": 50, "calendarDate": day}

    def get_stress_data(self, _day: str) -> dict:
        return {"avgStressLevel": 30}

    def get_all_day_stress(self, _day: str) -> dict:
        return {}

    def __getattr__(self, _name: str):
        return lambda *_args, **_kwargs: {}


class FakeZeppProvider:
    def fetch_days(self, dates: list[date]):
        results = {
            day.isoformat(): ProviderDayResult(
                date=day.isoformat(),
                status="ok",
                data=NormalizedWellness(
                    steps={"value": 8000, "unit": "steps", "source": "zepp", "observed_at": day.isoformat()}
                ),
            )
            for day in dates
        }
        return results, {"status": "ok", "days_requested": len(dates), "days_received": len(dates)}


class NoZeppSleep(FakeZeppProvider):
    pass


class OneDayFailsProvider(FakeZeppProvider):
    def fetch_days(self, dates: list[date]):
        results, _status = super().fetch_days(dates)
        failed = dates[1].isoformat()
        results[failed] = ProviderDayResult(date=failed, status="error", error_kind="api_error")
        return results, {"status": "partial", "days_requested": 3, "days_received": 2}


class AuthErrorZeppProvider:
    def fetch_days(self, dates: list[date]):
        results = {
            day.isoformat(): ProviderDayResult(date=day.isoformat(), status="error", error_kind="auth_error")
            for day in dates
        }
        return results, {"status": "auth_error", "days_requested": len(dates), "days_received": 0}


ZEPPRUN = {
    "id": "zepp:run.watch.helio.zepp.com:42",
    "source": "zepp",
    "source_activity_id": "42",
    "date": "2026-09-24",
    "started_at": "2026-09-24T07:25:00+02:00",
    "name": "Correr al aire libre",
    "sport": "running",
    "type": "7",
    "km": 8.02,
    "duration_s": 2518,
    "hours": 0.7,
    "pace": "5:14/km",
    "avg_speed_kmh": 11.5,
    "avg_hr": 151,
}

STRAVARUN = {
    "id": "strava:123456",
    "source": "strava",
    "source_activity_id": "123456",
    "source_device": "CMF Watch 3 Pro",
    "date": "2026-08-24",
    "started_at": "2026-08-24T07:25:00+02:00",
    "name": "Morning Run",
    "sport": "running",
    "type": "Run",
    "km": 8.02,
    "duration_s": 2518,
    "hours": 0.7,
    "pace": "5:14/km",
    "avg_speed_kmh": 11.5,
    "avg_hr": 151,
}

GARMINRUN = {
    "activityId": "garmin-activity-1",
    "activityName": "Carrera Garmin",
    "activityType": {"typeKey": "running"},
    "startTimeLocal": "2026-09-22T07:00:00",
    "distance": 5000,
    "duration": 1800,
}


class FakeZeppActivityProvider:
    def __init__(self, activities: list[dict] | None = None, status: dict | None = None) -> None:
        self.activities = activities or []
        self.status = status or {"status": "ok", "records_received": len(self.activities)}

    def fetch_activities(self, _start_day: date, _end_day: date):
        return self.activities, self.status


class FakeStravaActivityProvider(FakeZeppActivityProvider):
    pass


class ZeppSyncPayloadTests(unittest.TestCase):
    def test_today_effective_aliases_the_resolved_history_for_today(self) -> None:
        wellness = collect_wellness_history(FakeGarmin(), DATES, FakeZeppProvider(), "Europe/Madrid")

        self.assertIs(wellness["effective"], wellness["history"]["2026-09-22"]["effective"])
        self.assertEqual(wellness["schema_version"], 2)
        self.assertEqual(wellness["timezone"], "Europe/Madrid")
        self.assertEqual(wellness["effective"]["steps"]["source"], "zepp")

    def test_historical_garmin_sleep_falls_back_for_same_date(self) -> None:
        wellness = collect_wellness_history(
            FakeGarmin(sleeps={"2026-09-21": GARMIN_SLEEP}),
            DATES,
            NoZeppSleep(),
            "Europe/Madrid",
        )

        self.assertEqual(wellness["history"]["2026-09-21"]["effective"]["sleep"]["source"], "garmin")

    def test_one_provider_day_failure_is_partial_not_a_failed_history(self) -> None:
        wellness = collect_wellness_history(FakeGarmin(), DATES, OneDayFailsProvider(), "Europe/Madrid")

        status = wellness["provider_status"]["zepp"]
        self.assertEqual(status["status"], "partial")
        self.assertEqual((status["days_requested"], status["days_received"]), (3, 2))
        self.assertIn("2026-09-21", wellness["history"])

    def test_build_payload_merges_a_zepp_only_run_and_publishes_status(self) -> None:
        fake_client = FakeGarmin()
        with (
            patch.object(sync, "Garmin", return_value=fake_client),
            patch.object(sync, "get_activities", return_value=[]),
            patch.object(sync, "load_remote_profile", return_value={"profile": {"lactate_hr": 160}}),
            patch.object(sync, "compact_physiology", return_value={}),
            patch.object(sync, "ZeppProvider", return_value=FakeZeppProvider()),
            patch.object(sync, "ZeppActivityProvider", return_value=FakeZeppActivityProvider([ZEPPRUN])),
            patch.object(sync, "StravaActivityProvider", return_value=FakeStravaActivityProvider()),
            patch.object(sync, "TODAY", date(2026, 9, 24)),
        ):
            payload = sync.build_payload()

        self.assertEqual(payload["summary"]["activities"][-1]["source"], "zepp")
        self.assertEqual(payload["activity_provider_status"]["zepp"]["status"], "ok")
        # trAIner's own load: hrTSS for the run, and CTL/ATL/TSB as the fallback load provider.
        run = payload["summary"]["activities"][-1]
        self.assertEqual(run["tss_method"], "hr")
        self.assertGreater(run["tss"], 0)
        self.assertEqual(payload["training_load"]["lthr_source"], "profile")
        self.assertEqual(payload["wellness"]["effective"]["ctl"]["source"], "trainer")

    def test_build_payload_keeps_only_garmin_activities_when_zepp_has_motion(self) -> None:
        fake_client = FakeGarmin()
        with (
            patch.object(sync, "Garmin", return_value=fake_client),
            patch.object(sync, "get_activities", return_value=[GARMINRUN]),
            patch.object(sync, "load_remote_profile", return_value={}),
            patch.object(sync, "compact_physiology", return_value={}),
            patch.object(sync, "ZeppProvider", return_value=FakeZeppProvider()),
            patch.object(sync, "ZeppActivityProvider", return_value=FakeZeppActivityProvider()),
            patch.object(sync, "StravaActivityProvider", return_value=FakeStravaActivityProvider()),
            patch.object(sync, "TODAY", date(2026, 9, 22)),
        ):
            payload = sync.build_payload()

        self.assertEqual(payload["wellness"]["schema_version"], 2)
        self.assertEqual(payload["summary"]["activities"][0]["id"], "garmin-activity-1")
        self.assertEqual(payload["summary"]["activities"][0]["source"], "garmin")
        self.assertNotIn("zepp-motion-1", str(payload["summary"]["activities"]))

    def test_end_to_end_auth_error_keeps_garmin_activity_and_allowed_fallbacks(self) -> None:
        fake_client = FakeGarmin(sleeps={"2026-09-22": GARMIN_SLEEP})
        with (
            patch.object(sync, "Garmin", return_value=fake_client),
            patch.object(sync, "get_activities", return_value=[GARMINRUN]),
            patch.object(sync, "load_remote_profile", return_value={}),
            patch.object(sync, "compact_physiology", return_value={}),
            patch.object(sync, "ZeppProvider", return_value=AuthErrorZeppProvider()),
            patch.object(
                sync,
                "ZeppActivityProvider",
                return_value=FakeZeppActivityProvider(status={"status": "auth_error", "records_received": 0}),
            ),
            patch.object(sync, "StravaActivityProvider", return_value=FakeStravaActivityProvider()),
            patch.object(sync, "TODAY", date(2026, 9, 22)),
        ):
            payload = sync.build_payload()

        self.assertEqual(payload["wellness"]["provider_status"]["zepp"]["status"], "auth_error")
        self.assertEqual(payload["summary"]["activities"][0]["id"], "garmin-activity-1")
        self.assertEqual(payload["activity_provider_status"]["zepp"]["status"], "auth_error")
        self.assertEqual(payload["wellness"]["effective"]["sleep"]["source"], "garmin")
        self.assertNotIn("stress", payload["wellness"]["effective"])

    def test_build_payload_imports_strava_activity_from_sixty_day_window(self) -> None:
        fake_client = FakeGarmin()
        strava = FakeStravaActivityProvider([STRAVARUN])
        with (
            patch.object(sync, "Garmin", return_value=fake_client),
            patch.object(sync, "get_activities", return_value=[]),
            patch.object(sync, "load_remote_profile", return_value={}),
            patch.object(sync, "compact_physiology", return_value={}),
            patch.object(sync, "ZeppProvider", return_value=FakeZeppProvider()),
            patch.object(sync, "ZeppActivityProvider", return_value=FakeZeppActivityProvider()),
            patch.object(sync, "StravaActivityProvider", return_value=strava),
            patch.object(sync, "TODAY", date(2026, 9, 29)),
        ):
            payload = sync.build_payload()

        self.assertEqual(payload["summary"]["activities"][-1]["id"], "strava:123456")
        self.assertEqual(payload["activity_provider_status"]["strava"]["status"], "ok")
        self.assertEqual(sync._strava_activity_date_range(today=date(2026, 9, 29)), (date(2026, 7, 31), date(2026, 9, 29)))


if __name__ == "__main__":
    unittest.main()
