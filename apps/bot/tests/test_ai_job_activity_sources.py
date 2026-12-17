"""Owner- and job-scoped activity identity access for the worker."""
import unittest
import uuid
from datetime import date
from dataclasses import replace
from types import SimpleNamespace
from unittest.mock import patch

from fastapi import HTTPException

from app import activity_repository, main, telegram_links


class ActivityIdentityRepositoryTests(unittest.TestCase):
    def test_returns_all_exact_sources_and_only_safe_summary_fields(self):
        activity_id = uuid.uuid4()
        identities = [
            {"source": "strava", "source_activity_id": "strava-synthetic"},
            {"source": "garmin", "source_activity_id": "garmin-synthetic"},
        ]

        class Cursor:
            def fetchall(self):
                return [(activity_id, date(2026, 12, 14), None, "running", {
                    "km": 8.5, "duration_s": 2500, "avg_hr": 140,
                    "route": "must-not-leak", "avg_power": None,
                }, True, identities)]

        class Connection:
            query = ""
            params = None

            def __enter__(self):
                return self

            def __exit__(self, *_args):
                return False

            def execute(self, query, params=None):
                self.query = query
                self.params = params
                return Cursor() if "SELECT a.id" in query else None

        connection = Connection()
        with patch.object(activity_repository, "DATABASE_URL", "test-dsn"), patch.object(
            activity_repository.psycopg, "connect", return_value=connection,
        ):
            result = activity_repository.read_activity_identity_candidates(
                "authorized-owner", date(2026, 12, 14), date(2026, 12, 15), "running",
            )

        self.assertIn("a.owner_id=%s", connection.query)
        self.assertEqual(connection.params, (
            "authorized-owner", date(2026, 12, 14), date(2026, 12, 15), "running",
            activity_repository.ACTIVITY_CANDIDATE_LIMIT + 1,
        ))
        self.assertEqual(result["activities"][0]["activity_ref"], str(activity_id))
        self.assertEqual(result["activities"][0]["source_records"], identities)
        self.assertEqual(result["activities"][0]["summary"], {
            "distance_km": 8.5, "duration_s": 2500, "avg_hr": 140,
        })
        self.assertTrue(result["activities"][0]["has_conflict"])
        self.assertFalse(result["truncated"])

    def test_rejects_unscoped_or_unsupported_queries(self):
        with self.assertRaises(ValueError):
            activity_repository.read_activity_identity_candidates(
                "", date(2026, 12, 14), date(2026, 12, 15), "running",
            )
        with self.assertRaises(ValueError):
            activity_repository.read_activity_identity_candidates(
                "owner", date(2026, 12, 14), date(2026, 12, 15), "other",
            )


class AiJobActivityEndpointTests(unittest.TestCase):
    def setUp(self):
        self.job = {
            "id": "job-synthetic", "delivery_channel": "telegram", "owner_id": "owner-a",
            "chat_id": "chat-a", "user_id": "user-a", "status": "running",
        }
        self.request = SimpleNamespace(query_params={
            "start_date": "2026-12-14", "end_date_exclusive": "2026-12-15", "sport": "running",
        })

    def test_derives_owner_from_authorized_job_and_keeps_nonprimary_garmin_source(self):
        activity_rows = [{
            "activity_ref": "internal-synthetic", "sport": "running",
            "source_records": [
                {"source": "strava", "source_activity_id": "strava-synthetic"},
                {"source": "garmin", "source_activity_id": "garmin-synthetic"},
            ],
        }]
        with patch.object(main, "require_sync_secret"), patch.object(main, "load_ai_job", return_value=self.job), \
             patch.object(main, "settings", replace(
                 main.settings, web_sync_owner_id="owner-a", sync_secret="secret",
             )), \
             patch.object(telegram_links, "is_authorized_telegram_job", return_value=True), \
             patch.object(activity_repository, "read_activity_identity_candidates", return_value={
                 "activities": activity_rows, "truncated": False,
             }) as read:
            result = main.activities_for_job(
                "job-synthetic", date(2026, 12, 14), date(2026, 12, 15), "running", self.request,
            )

        read.assert_called_once_with(
            "owner-a", date(2026, 12, 14), date(2026, 12, 15), "running",
        )
        self.assertEqual(result["activities"], activity_rows)
        self.assertFalse(result["truncated"])

    def test_telegram_job_without_owner_uses_allowlisted_owner_not_chat_id(self):
        job = {**self.job, "owner_id": None, "chat_id": "untrusted-chat-id"}
        with patch.object(main, "require_sync_secret"), patch.object(main, "load_ai_job", return_value=job), \
             patch.object(main, "settings", replace(
                 main.settings, web_sync_owner_id=None, telegram_allowed_user_id="owner-a", sync_secret="secret",
             )), \
             patch.object(telegram_links, "is_authorized_telegram_job", return_value=True), \
             patch.object(activity_repository, "read_activity_identity_candidates", return_value={
                 "activities": [], "truncated": False,
             }) as read:
            main.activities_for_job(
                "job-synthetic", date(2026, 12, 14), date(2026, 12, 15), "running", self.request,
            )
        read.assert_called_once_with(
            "owner-a", date(2026, 12, 14), date(2026, 12, 15), "running",
        )

    def test_rejects_owner_query_parameter_and_unlinked_web_owner(self):
        invalid_request = SimpleNamespace(query_params={
            "start_date": "2026-12-14", "end_date_exclusive": "2026-12-15",
            "sport": "running", "owner_id": "attacker",
        })
        with patch.object(main, "require_sync_secret"), patch.object(
            main, "settings", replace(main.settings, sync_secret="secret"),
        ), patch.object(main, "load_ai_job", return_value=self.job):
            with self.assertRaises(HTTPException) as raised:
                main.activities_for_job(
                    "job-synthetic", date(2026, 12, 14), date(2026, 12, 15), "running", invalid_request,
                )
        self.assertEqual(raised.exception.status_code, 422)

        web_job = {**self.job, "delivery_channel": "web", "owner_id": "owner-b", "chat_id": None}
        with patch.object(main, "require_sync_secret"), patch.object(main, "load_ai_job", return_value=web_job), \
             patch.object(main, "settings", replace(
                 main.settings, web_sync_owner_id="owner-a", sync_secret="secret",
             )), \
             patch.object(activity_repository, "read_activity_identity_candidates") as read:
            with self.assertRaises(HTTPException) as raised:
                main.activities_for_job(
                    "job-synthetic", date(2026, 12, 14), date(2026, 12, 15), "running", self.request,
                )
        self.assertEqual(raised.exception.status_code, 404)
        read.assert_not_called()