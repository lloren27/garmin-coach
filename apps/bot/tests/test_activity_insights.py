import unittest
from datetime import date

from app.activity_insights import detail_metrics, form, form_status, intensity, weekly_load


class IntensityTests(unittest.TestCase):
    def test_power_wins_over_training_effect(self):
        result = intensity({"normalized_power": 266, "ftp_at_activity": 280, "training_effect": 2.1})
        self.assertEqual(result, {"level": "very_hard", "basis": "intensity_factor", "value": 0.95})

    def test_percentage_if_is_normalised(self):
        self.assertEqual(intensity({"intensity_factor": 72})["level"], "easy")

    def test_training_effect_uses_the_higher_of_aerobic_and_anaerobic(self):
        self.assertEqual(intensity({"training_effect": 2.8, "anaerobic_training_effect": 4.1})["level"], "hard")
        self.assertEqual(intensity({"training_effect": 3.2})["level"], "moderate")

    def test_no_data_means_no_label(self):
        self.assertIsNone(intensity({"avg_hr": 140}))
        self.assertIsNone(intensity({"training_effect": True}))


class DetailMetricsTests(unittest.TestCase):
    def test_running_shows_pace_not_speed(self):
        result = detail_metrics({"pace": "5:12", "avg_speed_kmh": 11.5, "training_load": 88.4,
                                 "training_effect": 3.4, "decoupling_pct": -1.24, "calories": 0}, "running")
        self.assertEqual(result, {"pace": "5:12", "training_load": 88, "aerobic_te": 3.4, "decoupling_pct": -1.2})

    def test_cycling_power_and_if(self):
        result = detail_metrics({"avg_power": 210, "normalized_power": 235, "max_power": 820,
                                 "rolling_ftp": 270, "elevation_gain_m": 1200.4, "indoor": True}, "cycling")
        self.assertEqual(result["intensity_factor"], 0.87)
        self.assertEqual(result["normalized_power_w"], 235)
        self.assertEqual(result["elevation_gain_m"], 1200)
        self.assertTrue(result["indoor"])

    def test_tss_and_variability_index(self):
        result = detail_metrics({"tss": 98.4, "variability_index": 1.134, "tss_method": "power"}, "cycling")
        self.assertEqual(result, {"tss": 98, "variability_index": 1.13})

    def test_bad_values_are_dropped(self):
        self.assertEqual(detail_metrics({"pace": "<b>", "avg_power": float("nan"), "max_power": -3}, "running"), {})


class WeeklyLoadTests(unittest.TestCase):
    def row(self, day, load, sport="cycling"):
        return {"day": date.fromisoformat(day), "sport": sport, "document": {"training_load": load}}

    def test_average_skips_empty_weeks_before_history_starts(self):
        monday = date(2026, 11, 23)
        previous = [self.row("2026-11-10", 100), self.row("2026-11-17", 200)]
        result = weekly_load([self.row("2026-11-24", 90), self.row("2026-11-25", 60, "running")], previous, monday)
        self.assertEqual(result["previous_weeks_average"], 150)
        self.assertEqual(result["previous_weeks_counted"], 2)
        self.assertEqual(result["change_pct"], 0)
        self.assertEqual(result["by_sport"], {"cycling": 90, "running": 60})

    def test_no_history(self):
        result = weekly_load([], [], date(2026, 11, 23))
        self.assertIsNone(result["previous_weeks_average"])
        self.assertIsNone(result["change_pct"])


class FormTests(unittest.TestCase):
    def test_zones(self):
        self.assertEqual([form_status(v) for v in (-35, -15, 0, 10, 30)],
                         ["overreaching", "productive", "balanced", "fresh", "detraining"])

    def test_uses_latest_day_and_same_source_for_trend(self):
        days = {
            "2026-11-27": {"ctl": {"value": 62, "source": "intervals"}, "atl": {"value": 58, "source": "intervals"}},
            "2026-11-20": {"ctl": {"value": 5, "source": "zepp"}, "atl": {"value": 6, "source": "zepp"}},
            "2026-11-19": {"ctl": {"value": 59, "source": "intervals"}, "atl": {"value": 50, "source": "intervals"}},
        }
        result = form(days, date(2026, 11, 29))
        self.assertEqual(result["date"], "2026-11-27")
        self.assertEqual(result["tsb"], 4.0)
        self.assertEqual(result["status"], "balanced")
        self.assertEqual(result["ctl_change_7d"], 3.0)

    def test_too_old_is_none(self):
        days = {"2026-11-01": {"ctl": 50, "atl": 40}}
        self.assertIsNone(form(days, date(2026, 11, 29)))


if __name__ == "__main__":
    unittest.main()
