import json
import os
import tempfile
import unittest
from datetime import date
from pathlib import Path
from unittest.mock import patch

from garmin_sync import run_laps
from garmin_sync.activity_merge import merge_by_order

TODAY = date(2026, 12, 19)
SPLITS = {"lapDTOs": [
    {"duration": 900.0, "movingDuration": 895.0, "distance": 2600.0, "averageHR": 138, "elevationGain": 4.0},
    {"duration": 1800.0, "distance": 6000.0, "averageHR": 169.4, "elevationGain": 12.0},
    {"duration": "x", "distance": 10},
]}


def run(activity_id="111", day="2026-12-18", minutes=45, sport="running", source="garmin"):
    return {"id": activity_id, "source": source, "sport": sport, "date": day, "duration_s": minutes * 60}


class FakeClient:
    def __init__(self, fail=False):
        self.calls = []
        self.fail = fail

    def get_activity_splits(self, activity_id):
        self.calls.append(activity_id)
        if self.fail:
            raise RuntimeError("garmin down")
        return SPLITS


class RunLapsTests(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.TemporaryDirectory()
        self.addCleanup(self.dir.cleanup)
        self.path = Path(self.dir.name) / "laps.json"
        self.enterContext(patch.dict(os.environ, {"RUN_LAPS_ENABLED": "1"}))

    def test_compact_laps(self):
        self.assertEqual(run_laps.compact_laps(SPLITS), [
            {"duration_s": 895.0, "distance_m": 2600.0, "avg_hr": 138, "elevation_gain_m": 4.0},
            {"duration_s": 1800.0, "distance_m": 6000.0, "avg_hr": 169, "elevation_gain_m": 12.0},
        ])
        self.assertEqual(run_laps.compact_laps(None), [])

    def test_disabled_by_default(self):
        with patch.dict(os.environ, {"RUN_LAPS_ENABLED": "0"}):
            client, items = FakeClient(), [run()]
            self.assertEqual(run_laps.attach(client, items, TODAY, path=self.path), {"status": "disabled"})
            self.assertEqual(client.calls, [])

    def test_only_recent_garmin_runs_of_20_to_150_min(self):
        items = [run("1"), run("2", minutes=10), run("3", minutes=200), run("4", day="2026-11-01"),
                 run("5", sport="cycling"), run("6", source="intervals")]
        client = FakeClient()
        status = run_laps.attach(client, items, TODAY, path=self.path)
        self.assertEqual(client.calls, ["1"])
        self.assertEqual(status["fetched"], 1)
        self.assertEqual(len(items[0]["laps"]), 2)
        self.assertNotIn("laps", items[1])

    def test_cache_avoids_refetching_and_prunes_old(self):
        client = FakeClient()
        run_laps.attach(client, [run("1")], TODAY, path=self.path)
        data = json.loads(self.path.read_text())
        data["999"] = {"date": "2026-10-01", "laps": []}
        self.path.write_text(json.dumps(data))
        again, items = FakeClient(), [run("1")]
        status = run_laps.attach(again, items, TODAY, path=self.path)
        self.assertEqual(again.calls, [])
        self.assertEqual(status["cached"], 1)
        self.assertEqual(len(items[0]["laps"]), 2)
        self.assertNotIn("999", json.loads(self.path.read_text()))

    def test_failures_and_fetch_limit(self):
        items = [run(str(i), day="2026-12-18") for i in range(12)]
        status = run_laps.attach(FakeClient(fail=True), items, TODAY, path=self.path)
        self.assertEqual(status["failed"], run_laps.MAX_FETCH_PER_SYNC)
        self.assertFalse(any("laps" in item for item in items))
        self.assertFalse(self.path.exists())  # failures are retried next sync

    def test_laps_survive_merge_when_another_provider_wins(self):
        garmin = {**run("g1"), "km": 8.6, "started_at": "2026-12-18T08:00:00+01:00", "laps": [{"duration_s": 1}]}
        intervals = {"id": "i1", "source": "intervals", "sport": "running", "date": "2026-12-18", "duration_s": 2700,
                     "km": 8.6, "started_at": "2026-12-18T08:00:00+01:00"}
        merged = merge_by_order({"garmin": [garmin], "intervals": [intervals]}, ("intervals", "garmin"))
        self.assertEqual(len(merged), 1)
        self.assertEqual(merged[0]["laps"], [{"duration_s": 1}])


if __name__ == "__main__":
    unittest.main()
