import unittest

from garmin_sync import workouts_sync
from garmin_sync.intervals_icu_provider import IntervalsIcuProvider


class _Response:
    def __init__(self, status, payload=None):
        self.status_code, self._payload = status, payload

    def json(self):
        return self._payload

    def raise_for_status(self):
        if self.status_code >= 400:
            raise RuntimeError(self.status_code)


EVENT = {"category": "WORKOUT", "start_date_local": "2027-01-12T00:00:00", "type": "VirtualRide", "name": "Umbral",
         "external_id": "trainer-session-s1", "filename": "x.zwo", "file_contents_base64": "PHg+"}
PLAN = {"upsert": [{"session_id": "s1", "hash": "h1", "event": EVENT}],
        "delete": [{"session_id": "s0", "event_id": "77"}]}


class WorkoutsSyncTest(unittest.TestCase):
    def setUp(self):
        self.calls = []

        def post(url, params=None, json=None, auth=None, headers=None, timeout=None):
            self.calls.append(("intervals_post", url, params, json, auth))
            return self.bulk_response

        def put(url, json=None, auth=None, headers=None, timeout=None):
            self.calls.append(("intervals_put", url, json))
            return self.delete_response

        self.bulk_response = _Response(200, [{"id": 991, "external_id": "trainer-session-s1"}])
        self.delete_response = _Response(200, [])
        self.provider = IntervalsIcuProvider("key", http_post=post, http_put=put)

    def backend(self, plan=PLAN, status=200):
        def get(url, headers=None, timeout=None):
            self.calls.append(("backend_get", url))
            return _Response(status, plan)

        def post(url, json=None, headers=None, timeout=None):
            self.calls.append(("backend_post", url, json))
            return _Response(200, {"saved": 1})
        return get, post

    def test_pushes_upcoming_workouts_deletes_stale_ones_and_reports_back(self):
        get, post = self.backend()
        result = workouts_sync.run_workouts_sync(self.provider, "https://api", {"X-Sync-Secret": "s"},
                                                 client_get=get, client_post=post)
        self.assertEqual(result, {"pushed": 1, "deleted": 1, "status": "ok"})
        bulk = next(c for c in self.calls if c[0] == "intervals_post")
        self.assertTrue(bulk[1].endswith("/athlete/0/events/bulk"))
        self.assertEqual((bulk[2], bulk[3], bulk[4]), ({"upsert": "true"}, [EVENT], ("API_KEY", "key")))
        delete = next(c for c in self.calls if c[0] == "intervals_put")
        self.assertTrue(delete[1].endswith("/events/bulk-delete"))
        self.assertEqual(delete[2], [{"id": 77}])
        report = next(c for c in self.calls if c[0] == "backend_post")
        self.assertEqual(report[2], {"pushed": [{"session_id": "s1", "event_id": "991", "hash": "h1"}],
                                     "deleted": ["s0"]})

    def test_intervals_error_reports_nothing(self):
        self.bulk_response = _Response(401)
        get, post = self.backend()
        result = workouts_sync.run_workouts_sync(self.provider, "https://api", {}, client_get=get, client_post=post)
        self.assertEqual(result, {"pushed": 0, "deleted": 0, "status": "auth_error"})
        self.assertFalse([c for c in self.calls if c[0] in {"backend_post", "intervals_put"}])

    def test_nothing_to_do_makes_no_calls_to_intervals(self):
        get, post = self.backend({"upsert": [], "delete": []})
        self.assertEqual(workouts_sync.run_workouts_sync(self.provider, "https://api", {}, client_get=get, client_post=post),
                         {"pushed": 0, "deleted": 0, "status": "ok"})
        self.assertEqual([c[0] for c in self.calls], ["backend_get"])

    def test_disabled_without_key_or_backend(self):
        self.assertEqual(workouts_sync.run_workouts_sync(IntervalsIcuProvider(""), "https://api", {})["status"], "disabled")
        get, post = self.backend(status=404)
        self.assertEqual(workouts_sync.run_workouts_sync(self.provider, "https://api", {}, client_get=get,
                                                         client_post=post)["status"], "backend_disabled")

    def test_flag(self):
        import os
        from unittest.mock import patch
        with patch.dict(os.environ, {"WORKOUTS_SYNC_ENABLED": "1"}):
            self.assertTrue(workouts_sync.enabled())
        with patch.dict(os.environ, {}, clear=True):
            self.assertFalse(workouts_sync.enabled())


if __name__ == "__main__":
    unittest.main()
