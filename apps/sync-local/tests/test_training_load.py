import unittest
from datetime import date, timedelta
from unittest.mock import patch

from garmin_sync import training_load as tl
from garmin_sync.activity_merge import merge_by_order
from garmin_sync.intervals_icu_provider import normalize_activity
from garmin_sync.provider_registry import load_order, wellness_policy
from tests.test_intervals_provider import MADRID, RIDE


class ThresholdsTest(unittest.TestCase):
    def test_profile_wins_over_garmin(self):
        limits = tl.thresholds({"profile": {"ftp": 281, "lactate_hr": 168}},
                               {"cycling_ftp": {"ftp": 329}, "lactate_threshold": {"heart_rate": 172}})
        self.assertEqual(limits, {"ftp_w": 281, "ftp_source": "profile", "lthr_bpm": 168, "lthr_source": "profile"})

    def test_falls_back_to_garmin_then_max_hr(self):
        limits = tl.thresholds({"max_hr": 190}, {"cycling_ftp": {"watts": 250}})
        self.assertEqual(limits["ftp_w"], 250)
        self.assertEqual(limits["ftp_source"], "garmin")
        self.assertEqual(limits["lthr_bpm"], 169)
        self.assertEqual(limits["lthr_source"], "estimated_from_max_hr")

    def test_nothing_known_gives_nothing(self):
        self.assertEqual(tl.thresholds(None, None), {})
        self.assertEqual(tl.thresholds({"ftp": "abc", "lactate_hr": 20}, {}), {})


class ActivityLoadTest(unittest.TestCase):
    limits = {"ftp_w": 250, "lthr_bpm": 160}

    def test_power_tss_if_and_vi(self):
        # One hour at FTP is 100 TSS by definition.
        ride = {"sport": "cycling", "duration_s": 3600, "normalized_power": 250, "avg_power": 220}
        load = tl.activity_load(ride, self.limits)
        self.assertEqual(load["tss"], 100.0)
        self.assertEqual(load["intensity_factor"], 1.0)
        self.assertEqual(load["variability_index"], 1.14)
        self.assertEqual(load["tss_method"], "power")

    def test_two_hours_at_if_07(self):
        ride = {"sport": "cycling", "duration_s": 7200, "normalized_power": 175}
        self.assertEqual(tl.activity_load(ride, self.limits)["tss"], 98.0)

    def test_hr_tss_without_power(self):
        run = {"sport": "running", "duration_s": 3600, "avg_hr": 144}
        load = tl.activity_load(run, self.limits)
        self.assertEqual(load["tss"], 81.0)  # (144/160)^2 * 100
        self.assertEqual(load["tss_method"], "hr")
        self.assertNotIn("intensity_factor", load)

    def test_running_power_is_not_treated_as_cycling_power(self):
        run = {"sport": "running", "duration_s": 3600, "avg_power": 300, "avg_hr": 144}
        self.assertEqual(tl.activity_load(run, self.limits)["tss_method"], "hr")

    def test_activity_ftp_wins(self):
        ride = {"sport": "cycling", "duration_s": 3600, "normalized_power": 200, "ftp_at_activity": 200}
        self.assertEqual(tl.activity_load(ride, self.limits)["tss"], 100.0)

    def test_provider_tss_is_kept(self):
        ride = {"sport": "cycling", "duration_s": 3600, "normalized_power": 250, "tss": 77, "source": "intervals"}
        load = tl.activity_load(ride, self.limits)
        self.assertEqual((load["tss"], load["tss_method"]), (77.0, "intervals"))

    def test_absurd_values_are_rejected(self):
        self.assertEqual(tl.activity_load({"sport": "cycling", "duration_s": 3600, "normalized_power": 900},
                                          {"ftp_w": 250}), {})
        self.assertEqual(tl.activity_load({"sport": "running", "duration_s": 3600, "avg_hr": 40}, self.limits), {})
        self.assertEqual(tl.activity_load({"sport": "running", "avg_hr": 150}, self.limits), {})

    def test_enrich_never_overwrites_provider_values(self):
        ride = {"sport": "cycling", "duration_s": 3600, "normalized_power": 250, "intensity_factor": 0.9}
        enriched = tl.enrich_activities([ride], self.limits)[0]
        self.assertEqual(enriched["intensity_factor"], 0.9)
        self.assertEqual(enriched["tss"], 100.0)
        self.assertNotIn("tss", ride)  # input untouched


class FitnessSeriesTest(unittest.TestCase):
    def test_constant_load_converges_and_rest_freshens(self):
        start = date(2026, 1, 1)
        daily = {start + timedelta(days=i): 60.0 for i in range(200)}
        series = tl.fitness_series(daily, start + timedelta(days=199))
        last = series[start + timedelta(days=199)]
        self.assertAlmostEqual(last["ctl"], 60, delta=0.5)
        self.assertAlmostEqual(last["atl"], 60, delta=0.1)
        rested = tl.fitness_series(daily, start + timedelta(days=206))[start + timedelta(days=206)]
        self.assertGreater(rested["tsb"], 15)  # a week off: fatigue drops faster than fitness

    def test_first_day_and_tsb_convention(self):
        day = date(2026, 3, 1)
        series = tl.fitness_series({day: 70.0}, day)
        self.assertEqual(series[day], {"ctl": 1.7, "atl": 10.0, "tsb": -8.3, "tss": 70.0})

    def test_daily_sums_and_wellness_shape(self):
        acts = [{"date": "2026-03-01", "tss": 40}, {"local_date": "2026-03-01", "date": "x", "tss": 30},
                {"date": "2026-03-02"}]
        daily = tl.daily_tss(acts)
        self.assertEqual(daily, {date(2026, 3, 1): 70.0})
        days = tl.wellness_days(tl.fitness_series(daily, date(2026, 3, 2)), [date(2026, 3, 2), date(2026, 2, 1)])
        self.assertEqual(list(days), ["2026-03-02"])
        self.assertEqual(days["2026-03-02"]["ctl"], {"value": 1.6, "observed_at": "2026-03-02"})

    def test_summary_flags_warm_up(self):
        today = date(2026, 3, 10)
        acts = tl.enrich_activities([{"date": "2026-03-01", "sport": "running", "duration_s": 3600, "avg_hr": 150}],
                                    {"lthr_bpm": 160, "lthr_source": "profile"})
        series = tl.fitness_series(tl.daily_tss(acts), today)
        result = tl.summary(acts, {"lthr_bpm": 160, "lthr_source": "profile"}, series, today)
        self.assertEqual(result["tss_methods"], {"hr": 1})
        self.assertTrue(result["warming_up"])
        self.assertEqual(result["history_days"], 10)
        self.assertEqual(result["lthr_source"], "profile")


class ProviderOrderTest(unittest.TestCase):
    def test_intervals_first_trainer_fallback_by_default(self):
        self.assertEqual(load_order({}), ("intervals", "trainer", "zepp"))
        self.assertEqual(load_order({"LOAD_METRICS_PROVIDERS": "trainer"}), ("trainer",))
        self.assertEqual(wellness_policy(("zepp", "garmin"), load_order({}))["ctl"], ("trainer", "zepp"))

    def test_intervals_tss_travels_through_merge(self):
        intervals = normalize_activity(RIDE, MADRID)
        self.assertEqual(intervals["tss"], 95)
        garmin = {k: v for k, v in intervals.items() if k not in {"training_load", "tss"}}
        garmin.update(id="g1", source="garmin", source_activity_id="g1", training_load=180)  # Garmin EPOC
        merged = merge_by_order({"garmin": [garmin], "intervals": [intervals]}, ("garmin", "intervals"))[0]
        self.assertEqual(merged["training_load"], 180)
        self.assertEqual(merged["tss"], 95)
        load = tl.activity_load(merged, {"ftp_w": 250})
        self.assertEqual(load["tss_method"], "intervals")


class SyncIntegrationTest(unittest.TestCase):
    def test_wellness_uses_own_load_without_intervals(self):
        from garmin_sync.sync import collect_wellness_history
        from tests.test_zepp_sync_payload import DATES, FakeGarmin, FakeZeppProvider

        first = DATES[0] - timedelta(days=60)
        daily = {first + timedelta(days=i): 50.0 for i in range((DATES[-1] - first).days + 1)}
        series = tl.fitness_series(daily, DATES[-1])
        with patch.dict("os.environ", {"INTERVALS_WELLNESS_LOOKBACK_DAYS": "10"}):
            wellness = collect_wellness_history(FakeGarmin(), DATES, FakeZeppProvider(), "Europe/Madrid",
                                                None, computed_load=series)
        today = DATES[-1]
        self.assertEqual(wellness["effective"]["ctl"]["source"], "trainer")
        self.assertEqual(wellness["effective"]["ctl"]["value"], series[today]["ctl"])
        week_ago = (today - timedelta(days=7)).isoformat()
        self.assertEqual(wellness["history"][week_ago]["effective"]["tsb"]["source"], "trainer")
        self.assertNotIn("intervals", wellness["provider_status"])


if __name__ == "__main__":
    unittest.main()
