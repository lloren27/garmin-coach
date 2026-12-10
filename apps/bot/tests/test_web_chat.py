"""Web chat queue and ownership tests against disposable PostgreSQL."""
from __future__ import annotations

import importlib
import os
import secrets
import unittest
import uuid
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import patch

import psycopg
from fastapi.testclient import TestClient
from psycopg.types.json import Jsonb

from app import main, store, web_auth


ORIGIN = "https://coach.example.test"


@unittest.skipUnless(os.getenv("P03_TEST_DATABASE_URL"), "isolated PostgreSQL required")
class WebChatTests(unittest.TestCase):
    def setUp(self):
        self.base_url = os.environ["P03_TEST_DATABASE_URL"]
        self.schema = "web_chat_test_" + uuid.uuid4().hex
        with psycopg.connect(self.base_url, autocommit=True) as conn:
            conn.execute(f'create schema "{self.schema}"')
        self.addCleanup(self.drop_schema)
        self.url = psycopg.conninfo.make_conninfo(
            self.base_url, options=f"-csearch_path={self.schema}"
        )

        self.migrations = Path(__file__).resolve().parents[1] / "migrations"
        with psycopg.connect(self.url) as conn:
            store.ensure_schema(conn)
            conn.execute((self.migrations / "20261129_create_web_accounts.sql").read_text())
            conn.execute(
                (self.migrations / "20261204_add_ai_job_delivery_channel.sql").read_text()
            )
            conn.execute(
                (self.migrations / "20261209_create_web_chat.sql").read_text()
            )

        self.account_a, self.account_b = str(uuid.uuid4()), str(uuid.uuid4())
        self.token_a, self.csrf_a = self.create_account_session(
            self.account_a, "owner-a", "a@example.test"
        )
        self.token_b, self.csrf_b = self.create_account_session(
            self.account_b, "owner-b", "b@example.test"
        )

        self.store_database = patch.object(store, "DATABASE_URL", self.url)
        self.store_database.start()
        self.addCleanup(self.store_database.stop)
        self.auth_database = patch.object(web_auth, "DATABASE_URL", self.url)
        self.auth_database.start()
        self.addCleanup(self.auth_database.stop)
        self.settings = patch.object(
            main,
            "settings",
            replace(
                main.settings,
                web_enabled=True,
                web_public_origin=ORIGIN,
                web_sync_owner_id="owner-a",
                sync_secret="internal-test-secret",
            ),
        )
        self.settings.start()
        self.addCleanup(self.settings.stop)

        self.client_a = self.make_client(self.token_a)
        self.client_b = self.make_client(self.token_b)
        self.addCleanup(self.client_a.close)
        self.addCleanup(self.client_b.close)

    def drop_schema(self):
        with psycopg.connect(self.base_url, autocommit=True) as conn:
            conn.execute(f'drop schema if exists "{self.schema}" cascade')

    def create_account_session(self, account_id: str, owner_id: str, email: str):
        token, csrf = secrets.token_urlsafe(32), secrets.token_urlsafe(32)
        with psycopg.connect(self.url) as conn:
            conn.execute(
                "insert into web_accounts (id, owner_id, email, password_hash) "
                "values (%s, %s, %s, 'unused')",
                (account_id, owner_id, email),
            )
            conn.execute(
                "insert into web_sessions (id, account_id, token_hash, csrf_secret, expires_at) "
                "values (%s, %s, %s, %s, now() + interval '1 day')",
                (str(uuid.uuid4()), account_id, web_auth._token_hash(token), csrf),
            )
        return token, csrf

    def make_client(self, token: str) -> TestClient:
        client = TestClient(main.app, base_url=ORIGIN)
        client.cookies.set(main.WEB_SESSION_COOKIE, token)
        return client

    def post_job(self, client=None, csrf=None, key=None, text="Analiza mi entreno de hoy."):
        client = client or self.client_a
        csrf = csrf or self.csrf_a
        headers = {"Origin": ORIGIN, "X-CSRF-Token": csrf}
        if key is not None:
            headers["Idempotency-Key"] = key
        return client.post("/api/web/chat/jobs", json={"text": text}, headers=headers)

    def insert_job(
        self,
        job_id: str,
        *,
        owner_id: str,
        channel: str = "web",
        status: str = "pending",
        created_at: datetime | None = None,
        expires_at: datetime | None = None,
    ):
        created_at = created_at or datetime.now(timezone.utc)
        document = {
            "id": job_id,
            "delivery_channel": channel,
            "owner_id": owner_id,
            "chat_id": None if channel == "web" else "telegram-chat",
            "user_id": None if channel == "web" else "telegram-user",
            "text": "Consulta sintética.",
            "status": status,
            "created_at": created_at.isoformat(),
        }
        with psycopg.connect(self.url) as conn:
            conn.execute(
                """insert into coach_ai_jobs
                   (id, status, document, created_at, delivery_channel, expires_at)
                   values (%s, %s, %s, %s, %s, %s)""",
                (job_id, status, Jsonb(document), created_at, channel, expires_at),
            )
        return document

    def test_concurrent_idempotency_is_scoped_to_account(self):
        key = "same-query-key"

        def send_once(_):
            client = self.make_client(self.token_a)
            try:
                return self.post_job(client=client, csrf=self.csrf_a, key=key)
            finally:
                client.close()

        with ThreadPoolExecutor(max_workers=2) as pool:
            responses = list(pool.map(send_once, range(2)))

        self.assertTrue(all(response.status_code in {200, 202} for response in responses))
        job_ids = {response.json()["id"] for response in responses}
        self.assertEqual(len(job_ids), 1)
        with psycopg.connect(self.url) as conn:
            self.assertEqual(
                conn.execute("select count(*) from coach_ai_jobs").fetchone()[0], 1
            )
            self.assertEqual(
                conn.execute(
                    "select account_id from web_chat_idempotency where idempotency_key=%s",
                    (key,),
                ).fetchone()[0],
                uuid.UUID(self.account_a),
            )

        from app import web_chat

        other_account_job, created = web_chat.enqueue_job(
            account_id=self.account_b,
            owner_id="owner-b",
            text="Consulta de la otra cuenta.",
            idempotency_key=key,
        )
        self.assertTrue(created)
        self.assertNotIn(other_account_job["id"], job_ids)

        conflict = self.post_job(key=key, text="Otra pregunta con la misma clave.")
        self.assertEqual(conflict.status_code, 409)

    def test_chat_history_returns_more_than_one_hundred_jobs(self):
        with psycopg.connect(self.url) as conn:
            for index in range(101):
                job_id = f"history-{index}"
                conn.execute(
                    """insert into coach_ai_jobs
                       (id, status, document, delivery_channel, web_account_id, expires_at)
                       values (%s, 'completed', %s, 'web', %s, now() + interval '1 day')""",
                    (job_id, Jsonb({"owner_id": "owner-a", "text": job_id}), self.account_a),
                )

        response = self.client_a.get("/api/web/chat/jobs")
        self.assertEqual(response.status_code, 200)
        self.assertEqual(len(response.json()["jobs"]), 101)

    def test_web_chat_migration_is_idempotent_and_preserves_telegram_job(self):
        legacy = {
            "id": "legacy-telegram",
            "delivery_channel": "telegram",
            "chat_id": "private-chat",
            "owner_id": "owner-a",
            "status": "completed",
            "answer": "synthetic",
        }
        with psycopg.connect(self.url) as conn:
            conn.execute(
                """insert into coach_ai_jobs
                   (id, status, document, delivery_channel)
                   values (%s, 'completed', %s, 'telegram')""",
                (legacy["id"], Jsonb(legacy)),
            )
            migration = (self.migrations / "20261209_create_web_chat.sql").read_text()
            conn.execute(migration)
            conn.execute(migration)
            row = conn.execute(
                """select document, delivery_channel, expires_at, web_account_id
                   from coach_ai_jobs where id=%s""",
                (legacy["id"],),
            ).fetchone()
            self.assertEqual(row[0], legacy)
            self.assertEqual(row[1], "telegram")
            self.assertIsNone(row[2])
            self.assertIsNone(row[3])

    def test_pending_limit_is_enforced_per_owner(self):
        first = self.post_job(key="queue-one")
        with psycopg.connect(self.url) as conn:
            conn.execute(
                "update web_accounts set owner_id='owner-a' where id=%s",
                (self.account_b,),
            )
        from app import web_chat

        second, created = web_chat.enqueue_job(
            account_id=self.account_b,
            owner_id="owner-a",
            text="Otra sesión del mismo propietario.",
            idempotency_key="queue-two",
        )
        third = self.post_job(key="queue-three")

        self.assertEqual(first.status_code, 202)
        self.assertTrue(created)
        self.assertEqual(second["status"], "queued")
        self.assertEqual(third.status_code, 429)
        self.assertEqual(
            self.client_a.get(f"/api/web/chat/jobs/{second['id']}").status_code, 404
        )
        self.assertEqual(
            self.client_b.get(f"/api/web/chat/jobs/{second['id']}").status_code, 200
        )

    def test_statuses_move_from_queued_through_processing_to_terminal(self):
        response = self.post_job(key="lifecycle")
        self.assertEqual(response.status_code, 202)
        job_id = response.json()["id"]
        self.assertEqual(response.json()["status"], "queued")
        with psycopg.connect(self.url) as conn:
            row = conn.execute(
                """select delivery_channel, web_account_id, expires_at,
                          document->>'owner_id', document->>'chat_id'
                   from coach_ai_jobs where id=%s""",
                (job_id,),
            ).fetchone()
        self.assertEqual(row[0], "web")
        self.assertEqual(row[1], uuid.UUID(self.account_a))
        self.assertIsNotNone(row[2])
        self.assertEqual(row[3:], ("owner-a", None))

        claimed = store.claim_next_ai_job()
        self.assertEqual(claimed["id"], job_id)
        processing = self.client_a.get(f"/api/web/chat/jobs/{job_id}")
        self.assertEqual(processing.status_code, 200)
        self.assertEqual(processing.json()["status"], "processing")

        completed = store.complete_ai_job(job_id, status="completed", answer="Resumen")
        self.assertEqual(completed["status"], "completed")
        result = self.client_a.get(f"/api/web/chat/jobs/{job_id}")
        self.assertEqual(result.status_code, 200)
        self.assertEqual(result.json()["status"], "completed")
        self.assertEqual(result.json()["answer"], "Resumen")
        updates = self.client_a.get(
            "/api/web/chat/jobs", params={"since": response.json()["updated_at"]}
        )
        self.assertIn(job_id, {job["id"] for job in updates.json()["jobs"]})

        failed_response = self.post_job(key="failure")
        failed_id = failed_response.json()["id"]
        store.complete_ai_job(failed_id, status="failed", error="synthetic failure")
        failed = self.client_a.get(f"/api/web/chat/jobs/{failed_id}")
        self.assertEqual(failed.json()["status"], "failed")

    def test_expired_job_is_not_claimed_or_overwritten_by_late_completion(self):
        response_read = self.post_job(key="expires-read")
        response_complete = self.post_job(key="expires-complete")
        self.assertEqual(response_read.status_code, 202)
        self.assertEqual(response_complete.status_code, 202)
        read_id = response_read.json()["id"]
        complete_id = response_complete.json()["id"]
        with psycopg.connect(self.url) as conn:
            conn.execute(
                "update coach_ai_jobs set expires_at=now()-interval '1 second' "
                "where id = any(%s)",
                ([read_id, complete_id],),
            )

        completed = store.complete_ai_job(
            complete_id, status="completed", answer="too late"
        )
        self.assertEqual(completed["status"], "expired")
        read = self.client_a.get(f"/api/web/chat/jobs/{read_id}")
        self.assertEqual(read.status_code, 200)
        self.assertEqual(read.json()["status"], "expired")
        self.assertIsNone(store.claim_next_ai_job())
        stored = self.client_a.get(f"/api/web/chat/jobs/{complete_id}")
        self.assertEqual(stored.status_code, 200)
        self.assertEqual(stored.json()["status"], "expired")
        self.assertIsNone(stored.json().get("answer"))

    def test_web_job_without_expiry_fails_closed_when_read(self):
        response = self.post_job(key="missing-expiry")
        job_id = response.json()["id"]
        with psycopg.connect(self.url) as conn:
            conn.execute("update coach_ai_jobs set expires_at=null where id=%s", (job_id,))

        stored = self.client_a.get(f"/api/web/chat/jobs/{job_id}")
        self.assertEqual(stored.status_code, 200)
        self.assertEqual(stored.json()["status"], "expired")

    def test_factual_read_is_labelled_after_150_seconds_without_completing_job(self):
        response = self.post_job(key="factual")
        self.assertEqual(response.status_code, 202)
        job_id = response.json()["id"]
        early = self.client_a.get(f"/api/web/chat/jobs/{job_id}/factual")
        self.assertEqual(early.status_code, 425)
        with psycopg.connect(self.url) as conn:
            conn.execute(
                "update coach_ai_jobs set created_at=now()-interval '151 seconds' where id=%s",
                (job_id,),
            )
            conn.execute(
                "update coach_ai_jobs set document=jsonb_set(document, '{created_at}', to_jsonb((now()-interval '151 seconds')::text)) where id=%s",
                (job_id,),
            )

        with patch.object(main, "load_sync", return_value={"received_at": "recent"}):
            factual = self.client_a.get(f"/api/web/chat/jobs/{job_id}/factual")
        self.assertEqual(factual.status_code, 200)
        self.assertEqual(factual.json()["kind"], "factual")
        self.assertTrue(factual.json()["label"])
        current = self.client_a.get(f"/api/web/chat/jobs/{job_id}")
        self.assertEqual(current.json()["status"], "queued")

    def test_other_owner_cannot_read_or_list_job(self):
        self.insert_job("owner-b-job", owner_id="owner-b")

        detail = self.client_a.get("/api/web/chat/jobs/owner-b-job")
        listing = self.client_a.get(
            "/api/web/chat/jobs?since=2000-01-01T00:00:00Z"
        )
        self.assertEqual(detail.status_code, 404)
        self.assertEqual(listing.status_code, 200)
        self.assertNotIn("owner-b-job", {job["id"] for job in listing.json()["jobs"]})

    def test_retention_defaults_to_dry_run_and_deletes_only_old_finished_web_jobs(self):
        old = datetime.now(timezone.utc) - timedelta(days=91)
        self.insert_job("old-web", owner_id="owner-a", status="completed", created_at=old)
        self.insert_job("active-web", owner_id="owner-a", status="pending", created_at=old)
        self.insert_job(
            "old-telegram", owner_id="owner-a", channel="telegram",
            status="completed", created_at=old,
        )
        with psycopg.connect(self.url) as conn:
            conn.execute(
                "update web_sessions set expires_at=now()-interval '1 second' "
                "where account_id=%s",
                (self.account_b,),
            )
            conn.execute(
                """insert into web_login_attempts
                   (account_id, ip_address, attempts, retry_after)
                   values (%s, '192.0.2.10', 1, now()-interval '1 second')""",
                (self.account_b,),
            )
            conn.execute(
                """insert into web_login_ip_attempts
                   (ip_address, attempts, retry_after)
                   values ('192.0.2.10', 1, now()-interval '1 second')"""
            )
        prune = importlib.import_module("scripts.prune_web_chat")

        with patch.object(prune, "DATABASE_URL", self.url):
            dry_run = prune.prune_finished_web_jobs()
            self.assertEqual(dry_run["eligible"], 4)
            self.assertFalse(dry_run["deleted"])
            with psycopg.connect(self.url) as conn:
                self.assertEqual(
                    conn.execute("select count(*) from coach_ai_jobs").fetchone()[0], 3
                )

            applied = prune.prune_finished_web_jobs(apply=True)

        self.assertEqual(applied["deleted"], 4)
        with psycopg.connect(self.url) as conn:
            rows = conn.execute("select id from coach_ai_jobs order by id").fetchall()
            session_count = conn.execute("select count(*) from web_sessions").fetchone()[0]
            account_attempt_count = conn.execute("select count(*) from web_login_attempts").fetchone()[0]
            ip_attempt_count = conn.execute("select count(*) from web_login_ip_attempts").fetchone()[0]
        self.assertEqual({row[0] for row in rows}, {"active-web", "old-telegram"})
        self.assertEqual(session_count, 1)
        self.assertEqual(account_attempt_count, 0)
        self.assertEqual(ip_attempt_count, 0)


if __name__ == "__main__":
    unittest.main()
