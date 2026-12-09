"""Owner context and delivery lifecycle against disposable PostgreSQL."""
import asyncio
import os
import unittest
import uuid
from dataclasses import replace
from datetime import datetime, timedelta, timezone
from contextlib import ExitStack
from pathlib import Path
from unittest.mock import AsyncMock, patch

from fastapi import HTTPException

from app import main, store


@unittest.skipUnless(os.getenv("P03_TEST_DATABASE_URL"), "isolated PostgreSQL required")
class AiJobOwnerContextPostgresTests(unittest.TestCase):
    def setUp(self):
        import psycopg
        from psycopg import sql

        self.psycopg = psycopg
        self.sql = sql
        self.url = os.environ["P03_TEST_DATABASE_URL"]
        self.schema = "ai_owner_context_" + uuid.uuid4().hex
        with psycopg.connect(self.url, autocommit=True) as conn:
            conn.execute(sql.SQL("create schema {}").format(sql.Identifier(self.schema)))
            conn.execute(sql.SQL("set search_path to {}").format(sql.Identifier(self.schema)))
            store.ensure_schema(conn)
            migrations = Path(__file__).resolve().parents[1] / "migrations"
            for name in (
                "20261129_create_web_accounts.sql",
                "20261204_create_telegram_account_links.sql",
                "20261204_add_ai_job_delivery_channel.sql",
                "20261209_create_web_chat.sql",
            ):
                conn.execute((migrations / name).read_text(encoding="utf-8"))
            self.account_a, self.account_b = str(uuid.uuid4()), str(uuid.uuid4())
            conn.execute(
                """insert into web_accounts (id, owner_id, email, password_hash) values
                   (%s, 'owner-a', 'a@example.test', 'unused'),
                   (%s, 'owner-b', 'b@example.test', 'unused')""",
                (self.account_a, self.account_b),
            )
            conn.execute(
                """insert into telegram_account_links (id, telegram_user_id, account_id)
                   values (%s, 'telegram-user', %s), (%s, 'telegram-other', %s)""",
                (str(uuid.uuid4()), self.account_a, str(uuid.uuid4()), self.account_b),
            )

        self.addCleanup(self.drop_schema)
        self.scoped_url = self.url + ("&" if "?" in self.url else "?") + (
            "options=-csearch_path%3D" + self.schema
        )
        database = patch.object(store, "DATABASE_URL", self.scoped_url)
        database.start()
        self.addCleanup(database.stop)
        links_database = patch.object(main.telegram_links, "DATABASE_URL", self.scoped_url)
        links_database.start()
        self.addCleanup(links_database.stop)
        settings = patch.object(
            main,
            "settings",
            replace(
                main.settings,
                web_sync_owner_id="owner-a",
                telegram_allowed_user_id="telegram-user",
            ),
        )
        settings.start()
        self.addCleanup(settings.stop)
        secret = patch.object(main, "require_sync_secret")
        secret.start()
        self.addCleanup(secret.stop)

    def drop_schema(self):
        with self.psycopg.connect(self.url, autocommit=True) as conn:
            conn.execute(
                self.sql.SQL("drop schema if exists {} cascade").format(
                    self.sql.Identifier(self.schema)
                )
            )

    def insert_job(self, job_id, channel, owner_id, chat_id, created_at=None):
        from psycopg.types.json import Jsonb

        created_at = created_at or datetime.now(timezone.utc)
        document = {
            "id": job_id,
            "delivery_channel": channel,
            "owner_id": owner_id,
            "chat_id": chat_id,
            "user_id": "telegram-user" if channel == "telegram" else None,
            "text": "Analiza mi última carrera.",
            "status": "pending",
            "created_at": created_at.isoformat(),
            "plan_id": "plan-owner-a" if owner_id == "owner-a" else "plan-owner-b",
        }
        web_account_id = (
            self.account_a if owner_id == "owner-a" else self.account_b
        ) if channel == "web" else None
        expires_at = created_at + timedelta(hours=24) if channel == "web" else None
        with self.psycopg.connect(self.scoped_url) as conn:
            conn.execute(
                """insert into coach_ai_jobs
                   (id, status, document, created_at, delivery_channel,
                    web_account_id, expires_at)
                   values (%s, 'pending', %s, %s, %s, %s, %s)""",
                (job_id, Jsonb(document), created_at, channel, web_account_id, expires_at),
            )
        return document

    def stub_context_reads(self):
        stack = ExitStack()
        for name, value in (
            ("load_sync", None),
            ("load_profile", None),
            ("load_checkins", []),
            ("load_sync_history", []),
            ("load_wattwise", None),
            ("load_strength_state", None),
            ("load_lab_tests", []),
            ("prepare_proposal_context", {
                "training_plan": None, "change_proposal_allowed_now": False,
            }),
            ("build_ai_brief", "synthetic brief"),
        ):
            stack.enter_context(patch.object(main, name, return_value=value))
        return stack

    def insert_state(self, key, document):
        from psycopg.types.json import Jsonb

        with self.psycopg.connect(self.scoped_url) as conn:
            conn.execute(
                """insert into sync_state (key, document)
                   values (%s, %s) on conflict (key)
                   do update set document = excluded.document""",
                (key, Jsonb(document)),
            )

    def test_same_owner_gets_identical_factual_context_in_telegram_and_web(self):
        from psycopg.types.json import Jsonb

        now = datetime.now(timezone.utc)
        sync = {
            "received_at": now.isoformat(),
            "payload": {
                "summary": {
                    "activities": [
                        {
                            "date": "2026-12-07",
                            "sport": "running",
                            "km": 6.25,
                            "source": "garmin",
                            "synthetic_fact": "owner-a-run",
                        }
                    ]
                },
                "wellness": {
                    "schema_version": 2,
                    "effective": {
                        "sleep_score": {"value": 88, "source": "garmin"}
                    },
                },
            },
        }
        self.insert_state("latest", sync)
        self.insert_state("athlete_profile", {"profile": {"ftp": 245}})
        self.insert_state("lab_tests", {"tests": [
            {"id": "synthetic-test-a", "created_at": now.isoformat(),
             "status": "applied", "extracted": {"vo2max": 51}}
        ]})
        with self.psycopg.connect(self.scoped_url) as conn:
            conn.execute(
                """insert into sync_history (document, received_at)
                   values (%s, %s)""",
                (Jsonb({"synthetic_history_fact": "owner-a-history"}), now),
            )
            for plan_id, owner_id, objective in (
                ("plan-owner-a", "owner-a", "owner-a objective"),
                ("plan-owner-b", "owner-b", "owner-b must stay private"),
            ):
                conn.execute(
                    """insert into training_plans
                       (id, owner_id, status, start_date, end_date, objective, document)
                       values (%s, %s, 'active', '2026-12-07', '2026-12-13', %s, %s)""",
                    (plan_id, owner_id, objective, Jsonb({"synthetic_plan_fact": objective})),
                )
        telegram_created = now - timedelta(minutes=2)
        web_created = now - timedelta(minutes=1)
        self.insert_job("telegram-context", "telegram", "owner-a", "telegram-user", telegram_created)
        self.insert_job("web-context", "web", "owner-a", None, web_created)

        telegram_result = main.next_ai_job()
        web_result = main.next_ai_job()

        self.assertEqual(telegram_result["job"]["delivery_channel"], "telegram")
        self.assertEqual(telegram_result["job"]["chat_id"], "telegram-user")
        self.assertEqual(telegram_result["job"]["owner_id"], "owner-a")
        self.assertEqual(web_result["job"]["delivery_channel"], "web")
        self.assertIsNone(web_result["job"]["chat_id"])
        self.assertEqual(web_result["job"]["owner_id"], "owner-a")
        self.assertEqual(telegram_result["context"], web_result["context"])

        context = web_result["context"]
        self.assertFalse(context["change_proposal_allowed_now"])
        self.assertEqual(context["sync"], sync)
        self.assertEqual(context["training_plan"]["objective"], "owner-a objective")
        self.assertNotIn("owner-b", str(context["training_plan"]))
        self.assertEqual(context["lab_tests"][0]["id"], "synthetic-test-a")
        self.assertEqual(context["strength_owner_id"], "owner-a")

    def test_other_owner_is_rejected_before_context_is_returned(self):
        self.insert_job("web-owner-b", "web", "owner-b", None)

        with self.assertRaises(HTTPException) as raised:
            main.next_ai_job()

        self.assertEqual(raised.exception.status_code, 403)

    def test_missing_or_contradictory_telegram_owner_is_rejected_before_context(self):
        for job in (
            {"id": "missing-owner", "delivery_channel": "telegram", "chat_id": "owner-a",
             "user_id": "telegram-user", "text": "PRIVATE", "status": "pending"},
            {"id": "unlinked-user", "delivery_channel": "telegram", "chat_id": "owner-a",
             "user_id": "telegram-unlinked", "owner_id": "owner-a", "text": "PRIVATE",
             "status": "pending"},
            {"id": "wrong-owner", "delivery_channel": "telegram", "chat_id": "owner-a",
             "user_id": "telegram-other", "owner_id": "owner-a", "text": "PRIVATE",
             "status": "pending"},
        ):
            with self.subTest(job=job["id"]), self.stub_context_reads(), patch.object(
                main, "claim_next_ai_job", return_value=job
            ):
                with self.assertRaises(HTTPException) as raised:
                    main.next_ai_job()
                self.assertEqual(raised.exception.status_code, 403)

    def test_telegram_user_linked_to_another_owner_is_rejected(self):
        job = {
            "id": "other-telegram-owner", "delivery_channel": "telegram",
            "chat_id": "other-chat", "user_id": "telegram-other", "owner_id": "owner-b",
            "text": "PRIVATE", "status": "pending",
        }
        with self.stub_context_reads(), patch.object(main, "claim_next_ai_job", return_value=job):
            with self.assertRaises(HTTPException) as raised:
                main.next_ai_job()
        self.assertEqual(raised.exception.status_code, 403)

    def test_disabled_account_blocks_telegram_job_before_context(self):
        with self.psycopg.connect(self.scoped_url) as conn:
            conn.execute(
                "update web_accounts set disabled_at=now() where id=%s",
                (self.account_a,),
            )
        job = {
            "id": "disabled-account", "delivery_channel": "telegram",
            "chat_id": "telegram-user", "user_id": "telegram-user",
            "owner_id": "owner-a", "text": "PRIVATE", "status": "running",
        }
        with self.stub_context_reads(), patch.object(main, "claim_next_ai_job", return_value=job):
            with self.assertRaises(HTTPException) as raised:
                main.next_ai_job()
        self.assertEqual(raised.exception.status_code, 403)

    def test_web_job_with_accidental_chat_id_is_rejected(self):
        job = {
            "id": "malformed-web", "delivery_channel": "web", "chat_id": "telegram-chat",
            "owner_id": "owner-a", "text": "PRIVATE", "status": "pending",
        }
        with self.stub_context_reads(), patch.object(main, "claim_next_ai_job", return_value=job):
            with self.assertRaises(HTTPException) as raised:
                main.next_ai_job()
        self.assertEqual(raised.exception.status_code, 403)

    def test_revoked_link_blocks_pending_job_and_completion_notification(self):
        job_id = "revoked-before-completion"
        self.insert_job(job_id, "telegram", "owner-a", "telegram-user")
        with self.psycopg.connect(self.scoped_url) as conn:
            conn.execute(
                "update telegram_account_links set revoked_at=now() where telegram_user_id='telegram-user'"
            )

        with self.stub_context_reads(), patch.object(main, "claim_next_ai_job", return_value={
            "id": job_id, "delivery_channel": "telegram", "chat_id": "telegram-user",
            "user_id": "telegram-user", "owner_id": "owner-a", "text": "PRIVATE",
            "status": "running",
        }):
            with self.assertRaises(HTTPException) as raised:
                main.next_ai_job()
        self.assertEqual(raised.exception.status_code, 403)

        with patch.object(main, "send_telegram_message", new_callable=AsyncMock) as send:
            asyncio.run(main.complete_ai_job_endpoint(
                job_id, {"status": "completed", "answer": "PRIVATE answer"}
            ))
        send.assert_not_awaited()

    def test_status_counts_only_telegram_for_this_chat_including_legacy_document(self):
        from psycopg.types.json import Jsonb

        self.insert_job("status-telegram", "telegram", "owner-a", "telegram-user")
        self.insert_job("status-web", "web", "owner-a", "telegram-user")
        self.insert_job("status-other-chat", "telegram", "owner-a", "other-user")
        with self.psycopg.connect(self.scoped_url) as conn:
            conn.execute(
                """insert into coach_ai_jobs (id, status, document, delivery_channel)
                   values ('status-legacy', 'pending', %s, 'telegram')""",
                (Jsonb({"id": "status-legacy", "chat_id": "telegram-user", "status": "pending"}),),
            )
        snapshot = store.load_queue_snapshot("telegram-user", now=datetime.now(timezone.utc))
        self.assertEqual(snapshot["counts"]["pending"], 2)

    def test_claim_retry_and_completion_keep_channel_and_owner_in_postgres(self):
        for index, (channel, chat_id) in enumerate(
            (("telegram", "telegram-user"), ("web", None))
        ):
            with self.subTest(channel=channel):
                job_id = "lifecycle-" + channel
                self.insert_job(
                    job_id,
                    channel,
                    "owner-a",
                    chat_id,
                    datetime.now(timezone.utc) + timedelta(seconds=index),
                )

                first_claim = store.claim_next_ai_job()
                self.assertEqual(first_claim["id"], job_id)
                self.assertEqual(first_claim["owner_id"], "owner-a")
                self.assertEqual(first_claim["delivery_channel"], channel)
                first_claimed_at = datetime.fromisoformat(first_claim["claimed_at"])

                with self.psycopg.connect(self.scoped_url) as conn:
                    conn.execute(
                        """update coach_ai_jobs
                           set updated_at = now() - interval '16 minutes'
                           where id = %s""",
                        (job_id,),
                    )

                retried_claim = store.claim_next_ai_job()
                self.assertEqual(retried_claim["id"], job_id)
                self.assertEqual(retried_claim["owner_id"], "owner-a")
                self.assertEqual(retried_claim["delivery_channel"], channel)
                self.assertGreater(
                    datetime.fromisoformat(retried_claim["claimed_at"]),
                    first_claimed_at,
                )

                with patch.object(main, "send_telegram_message", new_callable=AsyncMock) as send:
                    completed = asyncio.run(
                        main.complete_ai_job_endpoint(
                            job_id,
                            {"status": "completed", "answer": "Synthetic completion."},
                        )
                    )

                self.assertEqual(completed["job"]["owner_id"], "owner-a")
                self.assertEqual(completed["job"]["delivery_channel"], channel)
                if channel == "telegram":
                    send.assert_awaited_once_with("telegram-user", "Synthetic completion.")
                else:
                    send.assert_not_awaited()

                with self.psycopg.connect(self.scoped_url) as conn:
                    row = conn.execute(
                        """select status, delivery_channel,
                                  document->>'status', document->>'delivery_channel',
                                  document->>'owner_id', document->>'chat_id',
                                  document->>'answer'
                           from coach_ai_jobs where id = %s""",
                        (job_id,),
                    ).fetchone()
                self.assertEqual(
                    row,
                    (
                        "completed",
                        channel,
                        "completed",
                        channel,
                        "owner-a",
                        chat_id,
                        "Synthetic completion.",
                    ),
                )
