"""Delivery-channel migration against an explicitly disposable PostgreSQL database."""
import os
import unittest
import uuid
from pathlib import Path
from unittest.mock import patch


@unittest.skipUnless(os.getenv("P03_TEST_DATABASE_URL"), "isolated PostgreSQL required")
class DeliveryChannelMigrationTests(unittest.TestCase):
    def test_existing_job_is_telegram_and_constraints_are_idempotent(self):
        import psycopg
        from psycopg import sql
        from psycopg.types.json import Jsonb

        url = os.environ["P03_TEST_DATABASE_URL"]
        schema = "delivery_channel_" + uuid.uuid4().hex
        migration = (Path(__file__).resolve().parents[1] / "migrations"
                     / "20261204_add_ai_job_delivery_channel.sql")
        migrations = Path(__file__).resolve().parents[1] / "migrations"
        with psycopg.connect(url, autocommit=True) as conn:
            conn.execute(sql.SQL("create schema {}").format(sql.Identifier(schema)))
            try:
                conn.execute(sql.SQL("set search_path to {}").format(sql.Identifier(schema)))
                conn.execute("""create table coach_ai_jobs (
                    id text primary key, status text not null, document jsonb not null,
                    created_at timestamptz not null default now(),
                    updated_at timestamptz not null default now(),
                    delay_notified_at timestamptz, delay_notice_claimed_at timestamptz,
                    delay_notice_claim_token text, delay_notice_attempts integer)""")
                original = {"id": "legacy", "chat_id": "chat", "status": "pending"}
                conn.execute("insert into coach_ai_jobs (id,status,document) values (%s,%s,%s)",
                             ("legacy", "pending", Jsonb(original)))
                before_count = conn.execute("select count(*) from coach_ai_jobs").fetchone()[0]
                for _ in range(2):
                    conn.execute(migration.read_text(encoding="utf-8"))
                conn.execute((migrations / "20261129_create_web_accounts.sql").read_text())
                conn.execute((migrations / "20261209_create_web_chat.sql").read_text())
                self.assertEqual(conn.execute("select count(*) from coach_ai_jobs").fetchone()[0], before_count)
                row = conn.execute("select delivery_channel,status,document from coach_ai_jobs where id='legacy'").fetchone()
                self.assertEqual(row, ("telegram", "pending", original))
                default = conn.execute("""select column_default, is_nullable from information_schema.columns
                    where table_schema=current_schema() and table_name='coach_ai_jobs'
                    and column_name='delivery_channel'""").fetchone()
                self.assertIn("telegram", default[0])
                self.assertEqual(default[1], "NO")
                for value in ("email", None):
                    with self.assertRaises(psycopg.Error):
                        conn.execute("insert into coach_ai_jobs (id,status,document,delivery_channel) values (%s,'pending','{}',%s)",
                                     (str(uuid.uuid4()), value))
                conn.execute("update coach_ai_jobs set status='completed' where id='legacy'")
                account_id = str(uuid.uuid4())
                conn.execute(
                    "insert into web_accounts (id, owner_id, email, password_hash) "
                    "values (%s, 'owner-a', 'owner@example.test', 'unused')",
                    (account_id,),
                )
                conn.execute("""insert into coach_ai_jobs (id,status,document,delivery_channel)
                    values ('web-job','pending',%s,'web')""",
                    (Jsonb({"id": "web-job", "owner_id": "owner-a", "web_account_id": account_id,
                            "chat_id": None, "delivery_channel": "web", "status": "pending"}),))
                conn.execute(
                    """update coach_ai_jobs
                       set web_account_id=%s, expires_at=now()+interval '1 day'
                       where id='web-job'""",
                    (account_id,),
                )
                from app import store
                scoped_url = url + ("&" if "?" in url else "?") + "options=-csearch_path%3D" + schema
                with patch.object(store, "DATABASE_URL", scoped_url):
                    claimed = store.claim_next_ai_job_postgres()
                    self.assertEqual(claimed["delivery_channel"], "web")
                    completed = store.complete_ai_job_postgres("web-job", "completed", "privado", None)
                    self.assertEqual(completed["delivery_channel"], "web")
                    from datetime import datetime, timezone
                    new_job = {"id": "new-telegram", "owner_id": "owner-a", "chat_id": "chat", "text": "hola",
                               "status": "pending", "created_at": datetime.now(timezone.utc).isoformat(),
                               "delivery_channel": "web"}
                    store.create_ai_job_postgres(new_job)
                    self.assertEqual(new_job["delivery_channel"], "telegram")
                saved = conn.execute("select delivery_channel,document->>'delivery_channel' from coach_ai_jobs where id='web-job'").fetchone()
                self.assertEqual(saved, ("web", "web"))
                created = conn.execute("select delivery_channel,document->>'delivery_channel' from coach_ai_jobs where id='new-telegram'").fetchone()
                self.assertEqual(created, ("telegram", "telegram"))
            finally:
                conn.execute(sql.SQL("drop schema {} cascade").format(sql.Identifier(schema)))
