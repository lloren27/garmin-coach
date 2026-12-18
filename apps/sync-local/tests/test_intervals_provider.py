import unittest
from datetime import date
from zoneinfo import ZoneInfo

from garmin_sync.activity_merge import merge_by_order
from garmin_sync.intervals_icu_provider import IntervalsIcuProvider, normalize_activity, normalize_wellness
from garmin_sync.provider_registry import activity_order, wellness_order, wellness_policy
from garmin_sync.wellness_resolver import EFFECTIVE_SOURCE_POLICY, resolve_from_providers, resolve_wellness

MADRID = ZoneInfo("Europe/Madrid")

RIDE = {
    "id": "i123", "start_date_local": "2026-12-14T09:30:00", "start_date": "2026-12-14T08:30:00Z",
    "type": "Ride", "name": "Salida", "distance": 63010.0, "moving_time": 7800, "elapsed_time": 8100,
    "average_heartrate": 128, "max_heartrate": 165, "icu_average_watts": 180, "icu_weighted_avg_watts": 199,
    "icu_training_load": 95, "total_elevation_gain": 640, "icu_intensity": 72.5, "source": "GARMIN_CONNECT",
}


class _Response:
    def __init__(self, status, payload):
        self.status_code, self._payload = status, payload

    def json(self):
        return self._payload


def fake_get(routes, calls=None):
    def get(url, params=None, auth=None, headers=None, timeout=None):
        if calls is not None:
            calls.append((url, params, auth))
        for suffix, response in routes.items():
            if url.endswith(suffix):
                return response
        return _Response(404, None)
    return get


class NormalizeTest(unittest.TestCase):
    def test_activity_fields(self):
        activity = normalize_activity(RIDE, MADRID)
        self.assertEqual(activity["id"], "intervals:i123")
        self.assertEqual((activity["sport"], activity["date"], activity["km"]), ("cycling", "2026-12-14", 63.01))
        self.assertEqual((activity["normalized_power"], activity["training_load"]), (199, 95))
        self.assertEqual(activity["intensity_factor"], 0.72)
        self.assertEqual(activity["started_at_utc"], "2026-12-14T08:30:00+00:00")
        rich = normalize_activity(dict(RIDE, icu_rolling_ftp=262, decoupling=4.31, icu_lap_count=5, race=True), MADRID)
        self.assertEqual((rich["rolling_ftp"], rich["decoupling_pct"], rich["lap_count"], rich["race"]),
                         (262, 4.31, 5, True))

    def test_wellness_camel_and_snake(self):
        camel = normalize_wellness({"id": "2026-12-14", "restingHR": 44, "hrv": 61.2, "sleepSecs": 25200,
                                    "sleepScore": 78, "ctl": 52.3, "atl": 60.1, "steps": 9000})
        self.assertEqual(camel["sleep"], {"total_minutes": 420, "times_unavailable": True, "score": 78})
        self.assertEqual(camel["tsb"]["value"], -7.8)
        snake = normalize_wellness({"id": "2026-12-14", "resting_hr": 45, "sleep_secs": 21600})
        self.assertEqual((snake["resting_hr"]["value"], snake["sleep"]["total_minutes"]), (45, 360))


class ProviderTest(unittest.TestCase):
    def test_disabled_without_key(self):
        provider = IntervalsIcuProvider("")
        self.assertEqual(provider.fetch_activities(date(2026, 12, 1), date(2026, 12, 17))[1]["status"], "disabled")

    def test_skips_strava_sourced_and_uses_api_key_auth(self):
        calls = []
        strava_stub = {"id": "i9", "start_date_local": "2026-12-15T10:00:00", "type": "Run", "source": "STRAVA",
                       "elapsed_time": 2400}
        provider = IntervalsIcuProvider("secret", http_get=fake_get(
            {"/athlete/0/activities": _Response(200, [RIDE, strava_stub])}, calls))
        activities, status = provider.fetch_activities(date(2026, 12, 1), date(2026, 12, 17))
        self.assertEqual([a["id"] for a in activities], ["intervals:i123"])
        self.assertEqual(status, {"status": "ok", "records_received": 1, "skipped_strava_sourced": 1})
        self.assertEqual(calls[0][2], ("API_KEY", "secret"))
        self.assertEqual(calls[0][1], {"oldest": "2026-12-01", "newest": "2026-12-17"})

    def test_auth_error(self):
        provider = IntervalsIcuProvider("bad", http_get=fake_get({"/athlete/0/wellness": _Response(401, None)}))
        self.assertEqual(provider.fetch_wellness([date(2026, 12, 14)])[1]["status"], "auth_error")


class RegistryAndMergeTest(unittest.TestCase):
    def test_default_wellness_policy_keeps_previous_behaviour(self):
        policy = wellness_policy(wellness_order({}))
        for metric, sources in EFFECTIVE_SOURCE_POLICY.items():
            if metric in {"atl", "ctl", "tsb"}:
                continue
            self.assertEqual(policy[metric][:len(sources)], sources, metric)

    def test_load_metrics_prefer_intervals_when_configured(self):
        # trAIner's own computation is always available (nothing to connect) and sits between.
        self.assertEqual(wellness_policy(("zepp", "garmin", "intervals"))["ctl"], ("intervals", "trainer", "zepp"))
        self.assertEqual(wellness_policy(("zepp", "garmin"))["ctl"], ("trainer", "zepp"))
        self.assertEqual(wellness_policy(("zepp", "intervals"), ("zepp", "intervals"))["tsb"], ("zepp", "intervals"))

    def test_user_order_changes_priority(self):
        policy = wellness_policy(wellness_order({"WELLNESS_PROVIDERS": "intervals,garmin"}))
        self.assertEqual(policy["sleep"], ("intervals", "garmin"))
        self.assertEqual(policy["hrv"], ("intervals",))
        self.assertNotIn("stress", policy)
        self.assertEqual(activity_order({"ACTIVITY_PROVIDERS": "intervals, strava, nope"}), ("intervals", "strava"))

    def test_intervals_sleep_without_times_is_valid(self):
        resolved = resolve_wellness({}, {}, "2026-12-14",
                                    others={"intervals": normalize_wellness({"id": "2026-12-14", "sleepSecs": 25200})},
                                    policy=wellness_policy(("zepp", "garmin", "intervals")))
        self.assertEqual(resolved["sleep"]["source"], "intervals")

    def test_merge_prefers_first_provider(self):
        garmin = dict(normalize_activity(RIDE, MADRID), id="g1", source="garmin", source_activity_id="g1")
        intervals = normalize_activity(RIDE, MADRID)
        merged = merge_by_order({"garmin": [garmin], "intervals": [intervals]}, ("garmin", "intervals"))
        self.assertEqual(len(merged), 1)
        self.assertEqual(merged[0]["source"], "garmin")
        self.assertEqual({r["source"] for r in merged[0]["source_records"]}, {"garmin", "intervals"})
        merged = merge_by_order({"garmin": [garmin], "intervals": [intervals]}, ("intervals", "garmin"))
        self.assertEqual(merged[0]["source"], "intervals")

    def test_merge_keeps_garmin_best_20min_power_when_intervals_wins(self):
        garmin = dict(normalize_activity(RIDE, MADRID), id="g1", source="garmin", source_activity_id="g1",
                      best_20min_power=266)
        intervals = normalize_activity(RIDE, MADRID)
        merged = merge_by_order({"garmin": [garmin], "intervals": [intervals]}, ("intervals", "garmin"))
        self.assertEqual((merged[0]["source"], merged[0].get("best_20min_power")), ("intervals", 266))


if __name__ == "__main__":
    unittest.main()


class SyncIntegrationTest(unittest.TestCase):
    def test_wellness_history_gets_intervals_baseline_days(self):
        from datetime import timedelta
        from unittest.mock import patch

        from garmin_sync.sync import collect_wellness_history
        from tests.test_zepp_sync_payload import DATES, FakeGarmin, FakeZeppProvider

        class FakeIntervals:
            enabled = True

            def __init__(self):
                self.asked = []

            def fetch_wellness(self, dates):
                self.asked = dates
                return ({d.isoformat(): normalize_wellness({"id": d.isoformat(), "restingHR": 45, "ctl": 60,
                                                            "atl": 55, "hrv": 50}) for d in dates},
                        {"status": "ok", "records_received": len(dates)})

        intervals = FakeIntervals()
        with patch.dict("os.environ", {"INTERVALS_WELLNESS_LOOKBACK_DAYS": "10"}):
            wellness = collect_wellness_history(FakeGarmin(), DATES, FakeZeppProvider(), "Europe/Madrid", intervals)
        self.assertEqual(len(intervals.asked), 13)
        oldest = (DATES[0] - timedelta(days=10)).isoformat()
        self.assertEqual(wellness["history"][oldest]["effective"]["hrv"]["source"], "intervals")
        self.assertEqual(wellness["history"][oldest]["effective"]["ctl"]["value"], 60)
        self.assertEqual(wellness["effective"]["ctl"]["source"], "intervals")
        self.assertIn("intervals", wellness["provider_status"])

    def test_merge_fills_missing_load_from_intervals(self):
        intervals = normalize_activity(dict(RIDE, type="Run", icu_weighted_avg_watts=None), MADRID)
        garmin = {k: v for k, v in intervals.items() if k not in {"training_load", "intensity_factor"}}
        garmin.update(id="g1", source="garmin", source_activity_id="g1")
        merged = merge_by_order({"garmin": [garmin], "intervals": [intervals]}, ("garmin", "intervals"))
        self.assertEqual(merged[0]["source"], "garmin")
        self.assertEqual(merged[0]["training_load"], 95)
        self.assertEqual(merged[0]["enriched_from"]["training_load"], "intervals")
