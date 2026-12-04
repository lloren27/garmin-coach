"""Web sessions run against an isolated PostgreSQL schema."""
import os
import unittest
import uuid
from dataclasses import replace
from unittest.mock import patch

import psycopg
from fastapi.testclient import TestClient

from app import main, web_auth

ORIGIN = "https://coach.example.test"


@unittest.skipUnless(os.getenv("WEB_TEST_DATABASE_URL"), "requires disposable WEB_TEST_DATABASE_URL")
class WebRoutesAuthTests(unittest.TestCase):
    def setUp(self):
        self.base_url = os.environ["WEB_TEST_DATABASE_URL"]
        self.schema = "web_routes_test_" + uuid.uuid4().hex
        with psycopg.connect(self.base_url) as conn:
            conn.execute(f"create schema {self.schema}")
        self.addCleanup(self.drop_schema)
        self.url = psycopg.conninfo.make_conninfo(self.base_url, options=f"-csearch_path={self.schema}")
        self.enterContext(patch.object(web_auth, "DATABASE_URL", self.url))
        self.enterContext(patch.object(main, "settings", replace(main.settings,
            web_enabled=True, web_public_origin=ORIGIN, sync_secret="internal-only")))
        web_auth.ensure_web_schema()
        self.account_id = web_auth.create_initial_account("owner-a", "me@example.test", "strong-passphrase-123")
        self.client = TestClient(main.app, base_url=ORIGIN)
        self.addCleanup(self.client.close)

    def drop_schema(self):
        with psycopg.connect(self.base_url) as conn:
            conn.execute(f"drop schema {self.schema} cascade")

    def login(self, password="strong-passphrase-123", origin=ORIGIN):
        return self.client.post("/api/web/session", json={"email": "me@example.test", "password": password},
                                headers={"Origin": origin})

    def test_login_creates_secure_session_and_me_uses_current_owner(self):
        response = self.login()
        self.assertEqual(response.status_code, 200)
        self.assertIn("__Host-coach_session=", response.headers["set-cookie"])
        self.assertIn("Secure", response.headers["set-cookie"])
        self.assertIn("HttpOnly", response.headers["set-cookie"])
        self.assertIn("samesite=lax", response.headers["set-cookie"].lower())
        self.assertIn("Content-Security-Policy", response.headers)
        self.assertEqual(self.client.get("/api/web/me").json()["owner_id"], "owner-a")
        with psycopg.connect(self.url) as conn:
            conn.execute("update web_accounts set owner_id='owner-b' where id=%s", (self.account_id,))
        self.assertEqual(self.client.get("/api/web/me").json()["owner_id"], "owner-b")
        with psycopg.connect(self.url) as conn:
            conn.execute("update web_accounts set disabled_at=now() where id=%s", (self.account_id,))
        self.assertEqual(self.client.get("/api/web/me").status_code, 401)

    def test_login_rotates_session_and_logout_needs_csrf(self):
        first = self.login()
        first_cookie = first.cookies.get("__Host-coach_session")
        csrf = first.json()["csrf_token"]
        second = self.login()
        second_cookie = second.cookies.get("__Host-coach_session")
        self.assertNotEqual(first_cookie, second_cookie)
        self.assertEqual(self.client.delete("/api/web/session", headers={"Origin": ORIGIN}).status_code, 403)
        self.assertEqual(self.client.delete("/api/web/session", headers={"Origin": ORIGIN,
            "X-CSRF-Token": second.json()["csrf_token"]}).status_code, 204)
        self.assertEqual(self.client.get("/api/web/me").status_code, 401)
        self.client.cookies.set("__Host-coach_session", first_cookie)
        self.assertEqual(self.client.get("/api/web/me").status_code, 401)

    def test_expired_session_rejected(self):
        self.login()
        with psycopg.connect(self.url) as conn:
            conn.execute("update web_sessions set expires_at=now()-interval '1 second'")
        self.assertEqual(self.client.get("/api/web/me").status_code, 401)

    def test_bad_origin_bad_password_and_rate_delay(self):
        self.assertEqual(self.login(origin="https://evil.example").status_code, 403)
        self.assertEqual(self.login(password="incorrect-passphrase").status_code, 401)
        self.assertEqual(self.login(password="incorrect-passphrase").status_code, 429)

    def test_web_cookie_and_sync_secret_do_not_cross_auth_boundaries(self):
        self.login()
        self.assertEqual(self.client.get("/status").status_code, 401)
        self.client.cookies.clear()
        self.assertEqual(self.client.get("/api/web/me", headers={"X-Sync-Secret": "internal-only"}).status_code, 401)
        self.assertEqual(self.client.get("/api/web/activities?month=2026-11",
                                         headers={"X-Sync-Secret": "internal-only"}).status_code, 401)
        self.assertEqual(self.client.get("/api/web/activities/11111111-1111-4111-8111-111111111111",
                                         headers={"X-Sync-Secret": "internal-only"}).status_code, 401)

    def test_web_off_returns_404_and_requires_postgres_when_enabled(self):
        with patch.object(main, "settings", replace(main.settings, web_enabled=False)):
            self.assertEqual(self.client.get("/api/web/me").status_code, 404)
            self.assertEqual(self.client.get("/api/web/activities?month=2026-11").status_code, 404)
            self.assertEqual(self.client.get("/api/web/activities/11111111-1111-4111-8111-111111111111").status_code, 404)
        with patch.object(web_auth, "DATABASE_URL", None):
            self.assertEqual(self.client.get("/api/web/me").status_code, 503)
