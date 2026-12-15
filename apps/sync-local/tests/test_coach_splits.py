"""Synthetic-only tests for Garmin lap normalization and safe comparisons."""
import copy
import json
import unittest
from pathlib import Path

from garmin_sync.coach_splits import normalize_garmin_splits


FIXTURE = Path(__file__).parent / "fixtures" / "coach_v4_garmin_splits_synthetic.json"
EDGE_FIXTURE = Path(__file__).parent / "fixtures" / "coach_v4_garmin_splits_edges_synthetic.json"


def load_cases():
    return json.loads(FIXTURE.read_text(encoding="utf-8"))["activities"]


class CoachSplitsTests(unittest.TestCase):
    def setUp(self):
        self.run, self.cycle = load_cases()

    def normalize(self, case, *, units=None):
        return normalize_garmin_splits(
            case["activity"], case["summary"], case["response"], units=units,
        )

    def test_synthetic_complete_run_matches_expected_and_keeps_lap_dtos_when_has_splits_false(self):
        result = self.normalize(self.run)
        expected = self.run["expected"]
        self.assertTrue(result["integrity"]["verified"])
        self.assertFalse(result["record_semantics"]["hasSplits"])
        self.assertEqual(len(result["laps"]), 3)
        self.assertEqual(
            [lap["duration_basis"] for lap in result["laps"]],
            expected["duration_basis_by_lap"],
        )
        self.assertEqual(result["ranking"]["fastest_lap_index"], expected["fastest_lap_index"])
        self.assertEqual(result["ranking"]["slowest_lap_index"], expected["slowest_lap_index"])
        self.assertEqual(result["ranking"]["metric"], "pace_s_per_km")
        self.assertAlmostEqual(result["ranking"]["fastest_value"], 300)
        self.assertEqual(result["units"]["distance"], "m")
        self.assertEqual(result["record_semantics"]["eventDTO_count"], 3)

    def test_synthetic_cycle_keeps_speed_and_power_separate(self):
        result = self.normalize(self.cycle)
        self.assertTrue(result["integrity"]["verified"])
        self.assertEqual(result["ranking"]["metric"], "speed_kmh")
        self.assertAlmostEqual(result["ranking"]["fastest_value"], 10000 / 1350 * 3.6)
        self.assertEqual(result["laps"][0]["power_w"], 150)
        self.assertEqual(result["laps"][0]["max_power_w"], 500)
        self.assertEqual(result["laps"][0]["normalized_power_w"], 170)
        self.assertNotEqual(result["ranking"]["fastest_lap_index"], 1)

    def test_duration_fields_are_reconciled_separately_and_not_mixed(self):
        result = self.normalize(self.run)
        totals = result["integrity"]["duration_totals"]
        self.assertEqual(totals["duration"]["lap_sum_s"], 930)
        self.assertEqual(totals["movingDuration"]["lap_sum_s"], 900)
        self.assertEqual(totals["elapsedDuration"]["lap_sum_s"], 960)
        self.assertTrue(all(item["matches"] for item in totals.values()))
        self.assertEqual(result["laps"][0]["duration_s"], 310)
        self.assertEqual(result["laps"][0]["movingDuration_s"], 300)
        self.assertEqual(result["laps"][0]["elapsedDuration_s"], 320)
        self.assertNotEqual(result["laps"][0]["average_speed_mps"], result["laps"][0]["calculated_speed_mps"])

    def test_multiple_duration_candidates_are_not_selected_arbitrarily(self):
        case = copy.deepcopy(self.run)
        for lap in case["response"]["lapDTOs"]:
            lap["movingDuration"] = lap["duration"]
            lap["elapsedDuration"] = lap["duration"]
        case["summary"]["movingDuration"] = case["summary"]["duration"]
        case["summary"]["elapsedDuration"] = case["summary"]["duration"]
        result = self.normalize(case)
        self.assertTrue(result["integrity"]["verified"])
        self.assertEqual(result["laps"][0]["duration_evidence"]["status"], "ambiguous")
        self.assertIsNone(result["laps"][0]["duration_basis"])
        self.assertFalse(result["ranking"]["available"])
        self.assertEqual(result["ranking"]["reason"], "duration_basis_not_comparable")

    def test_speed_that_matches_no_duration_does_not_create_a_ranking(self):
        case = copy.deepcopy(self.run)
        case["response"]["lapDTOs"][0]["averageSpeed"] = 5.0
        result = self.normalize(case)
        self.assertEqual(result["laps"][0]["duration_evidence"]["status"], "no_match")
        self.assertIsNone(result["laps"][0]["duration_basis"])
        self.assertFalse(result["ranking"]["available"])

    def test_short_final_lap_is_only_a_candidate_without_provider_evidence(self):
        case = copy.deepcopy(self.run)
        last = case["response"]["lapDTOs"][2]
        last.pop("isPartial")
        last["distance"] = 8.19
        last["duration"] = 2.6
        last["movingDuration"] = 2
        last["elapsedDuration"] = 2.6
        last["averageSpeed"] = 3.15
        case["summary"].update({
            "distance": 2008.19, "duration": 612.6,
            "movingDuration": 592, "elapsedDuration": 632.6,
        })
        result = self.normalize(case)
        short_lap = result["laps"][2]
        self.assertEqual(short_lap["completeness"], "indeterminate")
        self.assertTrue(short_lap["candidate_incomplete"])
        self.assertTrue(result["ranking"]["available"])
        self.assertEqual(result["ranking"]["excluded_lap_count"], 1)
        self.assertEqual(result["ranking"]["scope"], "confirmed_complete_laps_only")

    def test_different_lap_distances_are_compared_by_normalized_speed(self):
        case = copy.deepcopy(self.run)
        distances = (600, 900, 1500)
        durations = (180, 270, 450)
        for index, lap in enumerate(case["response"]["lapDTOs"]):
            lap.update({
                "distance": distances[index], "duration": durations[index],
                "movingDuration": durations[index] - 5, "elapsedDuration": durations[index] + 5,
                "averageSpeed": distances[index] / durations[index],
            })
        case["summary"].update({
            "distance": sum(distances), "duration": sum(durations),
            "movingDuration": sum(durations) - 15, "elapsedDuration": sum(durations) + 15,
        })
        result = self.normalize(case)
        self.assertTrue(result["integrity"]["verified"])
        self.assertTrue(result["ranking"]["available"])
        self.assertAlmostEqual(result["ranking"]["fastest_value"], 300)

    def test_count_index_distance_and_duration_mismatches_block_global_ranking(self):
        mutations = (
            lambda case: case["response"]["lapDTOs"].pop(),
            lambda case: case["response"]["lapDTOs"][2].update(lapIndex=2),
            lambda case: case["response"]["lapDTOs"][2].update(lapIndex=4),
            lambda case: case["summary"].update(distance=3010),
            lambda case: case["summary"].update(movingDuration=930),
            lambda case: case["summary"].update(elapsedDuration=962),
        )
        expected_issues = (
            "lap_count_mismatch", "lap_index_duplicate", "lap_index_gap_or_unexpected_range",
            "distance_total_mismatch", "movingDuration_total_mismatch", "elapsedDuration_total_mismatch",
        )
        for mutate, expected_issue in zip(mutations, expected_issues):
            with self.subTest(issue=expected_issue):
                case = copy.deepcopy(self.run)
                mutate(case)
                result = self.normalize(case)
                self.assertFalse(result["integrity"]["verified"])
                self.assertIn(expected_issue, result["integrity"]["issues"])
                self.assertFalse(result["ranking"]["available"])

    def test_null_negative_and_unknown_units_are_reported_and_block_ranking(self):
        mutations = (
            (lambda case: case["response"]["lapDTOs"][0].update(distance=None), "lap_1_distance_unavailable"),
            (lambda case: case["response"]["lapDTOs"][0].update(duration=-1), "lap_1_duration_invalid"),
        )
        for mutate, expected_issue in mutations:
            with self.subTest(issue=expected_issue):
                case = copy.deepcopy(self.run)
                mutate(case)
                result = self.normalize(case)
                self.assertFalse(result["integrity"]["verified"])
                self.assertIn(expected_issue, result["integrity"]["issues"])
                self.assertFalse(result["ranking"]["available"])
        result = self.normalize(self.run, units={"distance": "mi"})
        self.assertIn("unknown_distance_unit", result["integrity"]["issues"])
        self.assertFalse(result["ranking"]["available"])

    def test_explicit_distance_and_duration_rounding_tolerances(self):
        case = copy.deepcopy(self.run)
        case["summary"]["distance"] += 0.9
        case["summary"]["duration"] += 0.9
        result = self.normalize(case)
        self.assertTrue(result["integrity"]["verified"])
        self.assertEqual(result["integrity"]["distance_tolerance_m"], 1.0)
        case["summary"]["distance"] += 0.3
        result = self.normalize(case)
        self.assertFalse(result["integrity"]["verified"])
        self.assertIn("distance_total_mismatch", result["integrity"]["issues"])

    def test_fastest_split_is_not_a_lap_position_and_contradictions_are_flagged(self):
        coherent = self.normalize(self.run)["fastest_splits_by_distance"][0]
        self.assertEqual(coherent["comparison_status"], "comparable")
        self.assertEqual(coherent["contradictory_faster_laps"], [])
        self.assertIsNone(coherent["position_in_activity"])
        case = copy.deepcopy(self.run)
        case["summary"]["fastestSplit_1000"] = 330
        result = self.normalize(case)
        fastest = result["fastest_splits_by_distance"][0]
        self.assertEqual(fastest["semantic"], "garmin_best_by_distance_method_unverified")
        self.assertIsNone(fastest["position_in_activity"])
        self.assertEqual(fastest["comparison_status"], "contradiction")
        self.assertEqual(fastest["contradictory_faster_laps"], [1, 2, 3])
        self.assertFalse(result["best_continuous_segment"]["available"])

    def test_explicit_incomplete_lap_is_excluded_and_fastest_split_remains_distinct(self):
        case = json.loads(EDGE_FIXTURE.read_text(encoding="utf-8"))
        result = normalize_garmin_splits(
            case["activity"], case["summary"], case["response"],
        )
        expected = case["expected"]
        self.assertEqual(result["integrity"]["verified"], expected["integrity_verified"])
        self.assertEqual([lap["completeness"] for lap in result["laps"]], expected["completeness"])
        self.assertEqual(result["ranking"]["available"], expected["ranking_available"])
        self.assertEqual(
            result["fastest_splits_by_distance"][0]["comparison_status"],
            expected["fastest_split_status"],
        )
        self.assertIsNone(result["fastest_splits_by_distance"][0]["position_in_activity"])

    def test_identity_conflicts_or_multiple_garmin_ids_are_rejected(self):
        case = copy.deepcopy(self.run)
        case["activity"]["has_conflict"] = True
        with self.assertRaisesRegex(ValueError, "activity_identity_conflict"):
            self.normalize(case)
        case = copy.deepcopy(self.run)
        case["activity"]["source_records"].append({
            "source": "garmin", "source_activity_id": "another-garmin-id",
        })
        with self.assertRaisesRegex(ValueError, "garmin_identity_missing_or_ambiguous"):
            self.normalize(case)


if __name__ == "__main__":
    unittest.main()