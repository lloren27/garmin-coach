import unittest
from unittest.mock import patch

from fastapi import HTTPException

from app import main


class CoachWellnessDaysTests(unittest.TestCase):
    def test_keeps_only_effective_views(self):
        days = {"2026-12-01": {"effective": {"date": "2026-12-01", "resting_hr": {"value": 50}}, "sources": {}},
                "2026-12-02": {"sources": {"garmin": {}}}}
        with patch.object(main.store, "load_wellness_history", return_value=days) as load:
            result = main._effective_wellness_days("owner-1")
        load.assert_called_once_with(main.COACH_WELLNESS_DAYS, "owner-1")
        self.assertEqual(list(result), ["2026-12-01"])

    def test_missing_owner_or_store_error_returns_empty(self):
        self.assertEqual(main._effective_wellness_days(None), {})
        with patch.object(main.store, "load_wellness_history", side_effect=RuntimeError("db")):
            self.assertEqual(main._effective_wellness_days("owner-1"), {})

    def test_endpoint_requires_sync_secret(self):
        with patch.object(main, "require_sync_secret", side_effect=HTTPException(status_code=401)):
            with self.assertRaises(HTTPException):
                main.wellness_history(None)


if __name__ == "__main__":
    unittest.main()
