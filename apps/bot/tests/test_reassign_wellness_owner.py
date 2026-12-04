"""Isolated PostgreSQL checks for the one-time wellness owner correction."""
import os
import io
import json
import sys
import unittest
import uuid
from contextlib import redirect_stdout
from unittest.mock import patch


@unittest.skipUnless(os.getenv("P03_TEST_DATABASE_URL"), "isolated PostgreSQL required")
class ReassignWellnessOwnerTests(unittest.TestCase):
    def setUp(self):
        import psycopg
        from psycopg import sql

        self.psycopg = psycopg
        self.url = os.environ["P03_TEST_DATABASE_URL"]
        self.schema = "wellness_owner_" + uuid.uuid4().hex
        with psycopg.connect(self.url, autocommit=True) as conn:
            conn.execute(sql.SQL("create schema {}").format(sql.Identifier(self.schema)))
            conn.execute(sql.SQL("set search_path to {}").format(sql.Identifier(self.schema)))
            conn.execute("""create table web_accounts (
                id uuid primary key, owner_id text not null, disabled_at timestamptz)""")
            conn.execute("""create table wellness_daily (
                owner_id text not null, wellness_date date not null, source text not null,
                document jsonb not null, updated_at timestamptz not null default now(),
                primary key (owner_id, wellness_date, source))""")
            conn.execute("insert into web_accounts (id, owner_id) values (%s, 'owner-a')", (str(uuid.uuid4()),))
            conn.execute("""insert into wellness_daily (owner_id, wellness_date, source, document)
                values ('default','2026-12-01','garmin','{"score": 1}'),
                       ('default','2026-12-02','garmin','{"score": 2}')""")
        self.scoped_url = self.url + ("&" if "?" in self.url else "?") + "options=-csearch_path%3D" + self.schema
        self.addCleanup(self.drop_schema)

    def drop_schema(self):
        from psycopg import sql
        with self.psycopg.connect(self.url, autocommit=True) as conn:
            conn.execute(sql.SQL("drop schema if exists {} cascade").format(sql.Identifier(self.schema)))

    def test_dry_run_apply_and_repeat_preserve_documents(self):
        from scripts.reassign_wellness_owner import reassign_wellness_owner

        with self.psycopg.connect(self.scoped_url) as conn:
            before = conn.execute("""select wellness_date, source, document, updated_at
                from wellness_daily where owner_id='default' order by wellness_date, source""").fetchall()
        with self.psycopg.connect(self.scoped_url) as conn:
            result = reassign_wellness_owner(conn, "owner-a", 2, apply=False)
        self.assertEqual(result["source_count"], 2)
        with self.psycopg.connect(self.scoped_url) as conn:
            self.assertEqual(conn.execute("select count(*) from wellness_daily where owner_id='default'").fetchone()[0], 2)
        with self.psycopg.connect(self.scoped_url) as conn:
            result = reassign_wellness_owner(conn, "owner-a", 2, apply=True)
        self.assertEqual(result["moved_count"], 2)
        with self.psycopg.connect(self.scoped_url) as conn:
            after = conn.execute("""select wellness_date, source, document, updated_at
                from wellness_daily where owner_id='owner-a' order by wellness_date, source""").fetchall()
        self.assertEqual(after, before)
        with self.psycopg.connect(self.scoped_url) as conn:
            self.assertEqual(reassign_wellness_owner(conn, "owner-a", 2, apply=True)["moved_count"], 0)

    def test_cli_is_read_only_without_apply(self):
        from scripts.reassign_wellness_owner import main

        output = io.StringIO()
        with patch.dict(os.environ, {"DATABASE_URL": self.scoped_url, "WEB_SYNC_OWNER_ID": "owner-a"}), \
             patch.object(sys, "argv", ["reassign_wellness_owner", "--expected-count", "2"]), \
             redirect_stdout(output):
            main()
        self.assertFalse(json.loads(output.getvalue())["applied"])
        with self.psycopg.connect(self.scoped_url) as conn:
            self.assertEqual(conn.execute("select count(*) from wellness_daily where owner_id='default'").fetchone()[0], 2)

    def test_mismatch_and_collision_leave_rows_untouched(self):
        from scripts.reassign_wellness_owner import reassign_wellness_owner

        with self.psycopg.connect(self.scoped_url) as conn:
            with self.assertRaises(ValueError):
                reassign_wellness_owner(conn, "owner-a", 3, apply=True)
            conn.rollback()
            conn.execute("""insert into wellness_daily (owner_id, wellness_date, source, document)
                values ('owner-a','2026-12-01','garmin','{}')""")
        with self.psycopg.connect(self.scoped_url) as conn:
            with self.assertRaises(ValueError):
                reassign_wellness_owner(conn, "owner-a", 2, apply=True)
        with self.psycopg.connect(self.scoped_url) as conn:
            self.assertEqual(conn.execute("select count(*) from wellness_daily where owner_id='default'").fetchone()[0], 2)

    def test_inactive_account_and_unexpected_owner_abort(self):
        from scripts.reassign_wellness_owner import reassign_wellness_owner

        with self.psycopg.connect(self.scoped_url) as conn:
            conn.execute("update web_accounts set disabled_at=now()")
        with self.psycopg.connect(self.scoped_url) as conn:
            with self.assertRaises(ValueError):
                reassign_wellness_owner(conn, "owner-a", 2, apply=True)
        with self.psycopg.connect(self.scoped_url) as conn:
            conn.execute("update web_accounts set disabled_at=null")
            conn.execute("""insert into wellness_daily (owner_id, wellness_date, source, document)
                values ('other','2026-12-03','garmin','{}')""")
        with self.psycopg.connect(self.scoped_url) as conn:
            with self.assertRaises(ValueError):
                reassign_wellness_owner(conn, "owner-a", 2, apply=True)

    def test_database_error_rolls_back_every_row(self):
        from scripts.reassign_wellness_owner import reassign_wellness_owner

        with self.psycopg.connect(self.scoped_url) as conn:
            conn.execute("""create function reject_wellness_move() returns trigger language plpgsql as $$
                begin
                    if new.wellness_date = date '2026-12-02' then
                        raise exception 'synthetic rollback test';
                    end if;
                    return new;
                end $$""")
            conn.execute("""create trigger reject_wellness_move before update on wellness_daily
                for each row execute function reject_wellness_move()""")
        with self.assertRaises(self.psycopg.Error):
            with self.psycopg.connect(self.scoped_url) as conn:
                reassign_wellness_owner(conn, "owner-a", 2, apply=True)
        with self.psycopg.connect(self.scoped_url) as conn:
            counts = conn.execute("""select owner_id, count(*) from wellness_daily
                group by owner_id order by owner_id""").fetchall()
        self.assertEqual(counts, [("default", 2)])
