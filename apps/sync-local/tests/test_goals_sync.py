import unittest
from datetime import date

from garmin_sync import goals_sync
from garmin_sync.intervals_icu_provider import IntervalsIcuProvider, normalize_race, race_event_body

GOAL = {
    "id": "g1", "priority": "A", "course_name": "Largo",
    "event": {"name": "Castellón Gravel Race", "start_date": "2027-02-21", "sports": ["gravel"],
              "courses": [{"name": "Largo", "distance_km": 110}]},
}


class _Response:
    def __init__(self, status, payload=None):
        self.status_code, self._payload = status, payload

    def json(self):
        return self._payload

    def raise_for_status(self):
        if self.status_code >= 400:
            raise RuntimeError(self.status_code)


class RaceNormalizeTest(unittest.TestCase):
    def test_event_body_uses_priority_uid_and_course_distance(self):
        body = race_event_body(GOAL)
        self.assertEqual(body["category"], "RACE_A")
        self.assertEqual(body["type"], "GravelRide")
        self.assertEqual(body["uid"], "trainer-goal-g1")
        self.assertEqual(body["distance"], 110000)
        self.assertEqual(body["start_date_local"], "2027-02-21T00:00:00")

    def test_normalize_race_prefers_shared_event(self):
        record = {"id": 9, "category": "RACE_B", "name": "Millars", "start_date_local": "2027-03-14T00:00:00",
                  "type": "Ride", "shared_event_id": 42}
        shared = {"name": "Millars UCI Gran Fondo", "types": ["Ride"], "country": "ES", "location": "Castellón",
                  "website": "https://example.org", "courses": [{"name": "Gran Fondo", "distance": 152400,
                                                                  "elevation_gain": 2600}]}
        race = normalize_race(record, shared)
        self.assertEqual(race["name"], "Millars UCI Gran Fondo")
        self.assertEqual(race["sports"], ["cycling"])
        self.assertEqual(race["courses"], [{"name": "Gran Fondo", "distance_km": 152.4, "elevation_m": 2600}])
        self.assertEqual(race["city"], "Castellón")
        self.assertIsNone(normalize_race({**record, "type": "Ride"}, {"website": "ftp://x"})["website"])


class GoalsSyncTest(unittest.TestCase):
    def make_provider(self, calls):
        def get(url, params=None, auth=None, headers=None, timeout=None):
            calls.append(("intervals_get", url, params))
            if url.endswith("/athlete/0/events"):
                return _Response(200, [
                    {"id": 9, "category": "RACE_B", "name": "Millars", "start_date_local": "2027-03-14T00:00:00",
                     "type": "Ride"},
                    {"id": 10, "category": "WORKOUT", "name": "Rodaje"},
                ])
            return _Response(404)

        def post(url, params=None, json=None, auth=None, headers=None, timeout=None):
            calls.append(("intervals_post", url, params, json))
            return _Response(200, {"id": 555})

        return IntervalsIcuProvider("key", http_get=get, http_post=post)

    def test_exports_confirmed_goals_and_imports_races(self):
        calls = []
        provider = self.make_provider(calls)

        def backend_get(url, headers=None, timeout=None):
            calls.append(("backend_get", url))
            return _Response(200, {"goals": [GOAL]})

        def backend_post(url, json=None, headers=None, timeout=None):
            calls.append(("backend_post", url, json))
            if url.endswith("/goals/import-intervals"):
                return _Response(200, {"imported": [{}], "errors": []})
            return _Response(200, {})

        summary = goals_sync.run_goals_sync(provider, "https://api", {"X-Sync-Secret": "s"}, today=date(2026, 12, 17),
                                            client_get=backend_get, client_post=backend_post)
        self.assertEqual(summary, {"exported": 1, "export_failed": 0, "imported": 1, "import_errors": 0, "status": "ok"})
        intervals_post = [c for c in calls if c[0] == "intervals_post"][0]
        self.assertEqual(intervals_post[2], {"upsertOnUid": "true"})
        recorded = [c for c in calls if c[0] == "backend_post" and c[1].endswith("/goals/g1/intervals-export")][0]
        self.assertEqual(recorded[2], {"ok": True, "intervals_event_id": "555"})
        imported = [c for c in calls if c[0] == "backend_post" and c[1].endswith("/goals/import-intervals")][0]
        self.assertEqual([r["id"] for r in imported[2]["races"]], ["9"])
        events_call = [c for c in calls if c[0] == "intervals_get"][0]
        self.assertEqual(events_call[2]["category"], "RACE_A,RACE_B,RACE_C")

    def test_backend_flag_off_writes_nothing(self):
        calls = []
        provider = self.make_provider(calls)
        summary = goals_sync.run_goals_sync(provider, "https://api", {}, client_get=lambda *a, **k: _Response(404),
                                            client_post=lambda *a, **k: self.fail("must not post"))
        self.assertEqual(summary["status"], "backend_disabled")
        self.assertEqual([c for c in calls if c[0] == "intervals_post"], [])

    def test_disabled_without_key(self):
        summary = goals_sync.run_goals_sync(IntervalsIcuProvider(""), "https://api", {},
                                            client_get=lambda *a, **k: self.fail("no call"))
        self.assertEqual(summary["status"], "disabled")

    def test_flag(self):
        import os
        from unittest import mock
        with mock.patch.dict(os.environ, {"GOALS_SYNC_ENABLED": "1"}):
            self.assertTrue(goals_sync.enabled())
        with mock.patch.dict(os.environ, {}, clear=True):
            self.assertFalse(goals_sync.enabled())


if __name__ == "__main__":
    unittest.main()


class CoachGoalsTest(unittest.TestCase):
    def test_goals_become_races_and_win_over_saved(self):
        from garmin_sync.coach_v5 import goals_to_races, race_calendar
        goals = [
            {**GOAL, "target": {"kind": "time", "value": "4:30"}},
            {"id": "g2", "priority": "B", "status": "active", "target": {"kind": "finish"},
             "event": {"name": "Millars UCI Gran Fondo", "start_date": "2027-03-14", "sports": ["cycling"]}},
            {"id": "g3", "status": "cancelled", "event": {"name": "X", "start_date": "2027-04-01"}},
        ]
        races = goals_to_races(goals)
        self.assertEqual([r["name"] for r in races], ["Castellón Gravel Race", "Millars UCI Gran Fondo"])
        self.assertEqual(races[0]["distance_km"], 110)
        self.assertEqual(races[0]["target"], "4:30")
        calendar = race_calendar("¿cómo preparo mis carreras?", {
            "goals": goals, "saved_races": [{"name": "castellon", "date": "2027-02-21", "source": "pregunta anterior"}],
        }, date(2026, 12, 17))
        self.assertEqual(calendar[0]["source"], "objetivo")
        self.assertEqual(calendar[0]["priority"], "A")
        self.assertEqual(calendar[1]["weeks_after_previous"], 3.0)
        self.assertEqual(len(calendar), 2)

    def test_fetch_goals_tolerates_missing_endpoint(self):
        from unittest import mock
        import httpx
        from garmin_sync import ai_worker
        request = httpx.Request("GET", "https://api/goals")
        error = httpx.HTTPStatusError("404", request=request, response=httpx.Response(404, request=request))
        with mock.patch.object(ai_worker, "get_json", side_effect=error):
            self.assertEqual(ai_worker.fetch_goals(), [])
        with mock.patch.object(ai_worker, "get_json", return_value={"goals": [GOAL, "bad"]}):
            self.assertEqual(ai_worker.fetch_goals(), [GOAL])
