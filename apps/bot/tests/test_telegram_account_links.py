"""Telegram account-link integration tests in an isolated PostgreSQL schema."""
import os
import io
import sys
import unittest
import uuid
from contextlib import redirect_stdout
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from unittest.mock import patch


@unittest.skipUnless(os.getenv("P03_TEST_DATABASE_URL"), "isolated PostgreSQL required")
class TelegramAccountLinkTests(unittest.TestCase):
    def setUp(self):
        import psycopg
        from psycopg import sql
        from app import telegram_links

        self.psycopg = psycopg
        self.url = os.environ["P03_TEST_DATABASE_URL"]
        self.schema = "telegram_links_" + uuid.uuid4().hex
        with psycopg.connect(self.url, autocommit=True) as conn:
            conn.execute(sql.SQL("create schema {}").format(sql.Identifier(self.schema)))
            conn.execute(sql.SQL("set search_path to {}").format(sql.Identifier(self.schema)))
            conn.execute("""create table web_accounts (
                id uuid primary key, owner_id text not null, email text not null unique,
                disabled_at timestamptz)""")
            conn.execute("""create table coach_ai_jobs (
                id text primary key, status text not null, document jsonb not null)""")
            conn.execute("insert into coach_ai_jobs values ('legacy','pending','{}')")
            self.account_a, self.account_b = str(uuid.uuid4()), str(uuid.uuid4())
            conn.execute("""insert into web_accounts (id,owner_id,email) values
                (%s,'owner-a','a@example.test'),(%s,'owner-b','b@example.test')""",
                (self.account_a, self.account_b))
        self.scoped_url = self.url + ("&" if "?" in self.url else "?") + "options=-csearch_path%3D" + self.schema
        self.enterContext(patch.object(telegram_links, "DATABASE_URL", self.scoped_url))
        self.addCleanup(self.drop_schema)

    def drop_schema(self):
        from psycopg import sql
        with self.psycopg.connect(self.url, autocommit=True) as conn:
            conn.execute(sql.SQL("drop schema if exists {} cascade").format(sql.Identifier(self.schema)))

    def migrate(self):
        sql_path = Path(__file__).resolve().parents[1] / "migrations" / "20261204_create_telegram_account_links.sql"
        with self.psycopg.connect(self.scoped_url) as conn:
            conn.execute(sql_path.read_text(encoding="utf-8"))

    def test_migration_is_repeatable_and_keeps_existing_rows(self):
        self.migrate()
        self.migrate()
        with self.psycopg.connect(self.scoped_url) as conn:
            self.assertEqual(conn.execute("select count(*) from web_accounts").fetchone()[0], 2)
            self.assertEqual(conn.execute("select status,document from coach_ai_jobs where id='legacy'").fetchone(),
                             ("pending", {}))
            self.assertEqual(conn.execute("select count(*) from telegram_account_links").fetchone()[0], 0)

    def test_link_resolve_revoke_and_prevent_reassignment(self):
        from app import telegram_links
        self.migrate()
        telegram_links.link_telegram_user(self.account_a, "telegram-a", "owner-a")
        self.assertEqual(telegram_links.resolve_telegram_owner("telegram-a"), "owner-a")
        with self.assertRaises(ValueError):
            telegram_links.link_telegram_user(self.account_b, "telegram-a", "owner-b")
        with self.assertRaises(ValueError):
            telegram_links.link_telegram_user(self.account_a, "telegram-b", "owner-a")
        with self.assertRaises(ValueError):
            telegram_links.link_telegram_user(self.account_b, "telegram-b", "owner-a")
        self.assertTrue(telegram_links.revoke_telegram_link("telegram-a", self.account_a))
        self.assertIsNone(telegram_links.resolve_telegram_owner("telegram-a"))
        telegram_links.link_telegram_user(self.account_b, "telegram-a", "owner-b")
        self.assertEqual(telegram_links.resolve_telegram_owner("telegram-a"), "owner-b")

    def test_disabled_account_never_resolves_and_cannot_link(self):
        from app import telegram_links
        self.migrate()
        telegram_links.link_telegram_user(self.account_a, "telegram-a", "owner-a")
        with self.psycopg.connect(self.scoped_url) as conn:
            conn.execute("update web_accounts set disabled_at=now() where id=%s", (self.account_a,))
        self.assertIsNone(telegram_links.resolve_telegram_owner("telegram-a"))
        with self.assertRaises(ValueError):
            telegram_links.link_telegram_user(self.account_a, "telegram-b", "owner-a")

    def test_concurrent_accounts_cannot_claim_same_telegram_user(self):
        from app import telegram_links
        self.migrate()
        candidates = ((self.account_a, "owner-a"), (self.account_b, "owner-b"))

        def claim(candidate):
            try:
                telegram_links.link_telegram_user(candidate[0], "telegram-a", candidate[1])
                return "linked"
            except ValueError:
                return "rejected"

        with ThreadPoolExecutor(max_workers=2) as pool:
            results = list(pool.map(claim, candidates))
        self.assertCountEqual(results, ["linked", "rejected"])
        self.assertIn(telegram_links.resolve_telegram_owner("telegram-a"), {"owner-a", "owner-b"})

    def test_admin_cli_uses_explicit_ids_without_echoing_them(self):
        from scripts import manage_telegram_link
        self.migrate()
        output = io.StringIO()
        args = ["manage_telegram_link", "create", "--account-id", self.account_a,
                "--telegram-user-id", "telegram-a", "--owner-id", "owner-a"]
        with patch.object(sys, "argv", args), redirect_stdout(output):
            manage_telegram_link.main()
        self.assertNotIn("telegram-a", output.getvalue())
        self.assertNotIn(self.account_a, output.getvalue())
        output = io.StringIO()
        args[1] = "status"
        with patch.object(sys, "argv", args), redirect_stdout(output):
            manage_telegram_link.main()
        self.assertIn("active", output.getvalue())
