"""Integrated authenticated web-chat lifecycle against disposable PostgreSQL."""
from __future__ import annotations

import os
import secrets
import unittest
import uuid
from dataclasses import replace
from pathlib import Path
from unittest.mock import patch

import psycopg
from fastapi.testclient import TestClient
from psycopg import sql

from app import main, store, web_auth


ORIGIN = "https://coach.example.test"


@unittest.skipUnless(os.getenv("P03_TEST_DATABASE_URL"), "isolated PostgreSQL required")
class WebChatIntegrationTests(unittest.TestCase):
    def setUp(self):
        self.base_url = os.environ["P03_TEST_DATABASE_URL"]
        self.schema = "web_chat_integration_" + uuid.uuid4().hex
        with psycopg.connect(self.base_url, autocommit=True) as conn:
            conn.execute(sql.SQL("create schema {}").format(sql.Identifier(self.schema)))
        self.addCleanup(self.drop_schema)
        self.database_url = psycopg.conninfo.make_conninfo(
            self.base_url, options=f"-csearch_path={self.schema}"
        )

        migrations = Path(__file__).resolve().parents[1] / "migrations"
        with psycopg.connect(self.database_url) as conn:
            store.ensure_schema(conn)
            for name in (
                "20261129_create_web_accounts.sql",
                "20261204_add_ai_job_delivery_channel.sql",
                "20261209_create_web_chat.sql",
            ):
                conn.execute((migrations / name).read_text(encoding="utf-8"))

        self.account_id = str(uuid.uuid4())
        self.token = secrets.token_urlsafe(32)
        self.csrf = secrets.token_urlsafe(32)
        with psycopg.connect(self.database_url) as conn:
            conn.execute(
                "insert into web_accounts (id, owner_id, email, password_hash) "
                "values (%s, 'owner-integration', 'integration@example.test', 'unused')",
                (self.account_id,),
            )
            conn.execute(
                "insert into web_sessions (id, account_id, token_hash, csrf_secret, expires_at) "
                "values (%s, %s, %s, %s, now() + interval '1 day')",
                (str(uuid.uuid4()), self.account_id, web_auth._token_hash(self.token), self.csrf),
            )

        self.store_database = patch.object(store, "DATABASE_URL", self.database_url)
        self.store_database.start()
        self.addCleanup(self.store_database.stop)
        self.auth_database = patch.object(web_auth, "DATABASE_URL", self.database_url)
        self.auth_database.start()
        self.addCleanup(self.auth_database.stop)
        self.settings = patch.object(
            main,
            "settings",
            replace(
                main.settings,
                web_enabled=True,
                web_public_origin=ORIGIN,
                web_sync_owner_id="owner-integration",
                sync_secret="integration-secret",
            ),
        )
        self.settings.start()
        self.addCleanup(self.settings.stop)

        self.client = TestClient(main.app, base_url=ORIGIN)
        self.client.cookies.set(main.WEB_SESSION_COOKIE, self.token)
        self.addCleanup(self.client.close)

    def drop_schema(self):
        with psycopg.connect(self.base_url, autocommit=True) as conn:
            conn.execute(
                sql.SQL("drop schema if exists {} cascade").format(sql.Identifier(self.schema))
            )

    def test_authenticated_chat_survives_worker_lifecycle_and_incremental_polling(self):
        session = self.client.get("/api/web/me")
        self.assertEqual(session.status_code, 200)
        self.assertEqual(session.json()["owner_id"], "owner-integration")

        initial = self.client.get("/api/web/chat/jobs")
        self.assertEqual(initial.status_code, 200)
        self.assertEqual(initial.json(), {"jobs": [], "since": None})

        created = self.client.post(
            "/api/web/chat/jobs",
            json={"text": "Resume mi semana de entrenamiento."},
            headers={
                "Origin": ORIGIN,
                "X-CSRF-Token": self.csrf,
                "Idempotency-Key": "integration-lifecycle-1",
            },
        )
        self.assertEqual(created.status_code, 202)
        job = created.json()
        self.assertEqual(job["status"], "queued")
        self.assertNotIn("owner_id", job)
        self.assertNotIn("chat_id", job)

        claimed = store.claim_next_ai_job()
        self.assertEqual(claimed["id"], job["id"])
        processing = self.client.get(
            "/api/web/chat/jobs", params={"since": job["updated_at"]}
        )
        self.assertEqual(processing.status_code, 200)
        processing_job = next(item for item in processing.json()["jobs"] if item["id"] == job["id"])
        self.assertEqual(processing_job["status"], "processing")

        store.complete_ai_job(job["id"], answer="La semana suma tres sesiones.")
        completed = self.client.get(
            "/api/web/chat/jobs", params={"since": processing.json()["since"]}
        )
        self.assertEqual(completed.status_code, 200)
        completed_job = next(item for item in completed.json()["jobs"] if item["id"] == job["id"])
        self.assertEqual(completed_job["status"], "completed")
        self.assertEqual(completed_job["answer"], "La semana suma tres sesiones.")

        unchanged = self.client.get(
            "/api/web/chat/jobs", params={"since": completed.json()["since"]}
        )
        self.assertEqual(unchanged.status_code, 200)
        self.assertEqual(unchanged.json()["jobs"], [])