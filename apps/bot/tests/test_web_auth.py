"""Cuenta inicial y recuperación; ejecutar con WEB_TEST_DATABASE_URL desechable."""
import os
import unittest
import uuid
from unittest.mock import patch

import psycopg

from app import web_auth


@unittest.skipUnless(os.getenv("WEB_TEST_DATABASE_URL"), "requires disposable WEB_TEST_DATABASE_URL")
class WebAuthTests(unittest.TestCase):
    def setUp(self):
        self.base_url = os.environ["WEB_TEST_DATABASE_URL"]
        self.schema = "web_auth_test_" + uuid.uuid4().hex
        with psycopg.connect(self.base_url) as conn:
            conn.execute(f"create schema {self.schema}")
        self.addCleanup(self.drop_schema)
        self.url = psycopg.conninfo.make_conninfo(self.base_url, options=f"-csearch_path={self.schema}")
        self.email = f"athlete-{uuid.uuid4()}@example.test"
        self.owner = f"telegram-{uuid.uuid4()}"
        self.enterContext(patch.object(web_auth, "DATABASE_URL", self.url))
        web_auth.ensure_web_schema()

    def drop_schema(self):
        with psycopg.connect(self.base_url) as conn:
            conn.execute(f"drop schema {self.schema} cascade")

    def test_initial_account_hashes_password_and_rejects_second_account(self):
        account_id = web_auth.create_initial_account(self.owner, self.email, "strong-passphrase-123")
        with psycopg.connect(self.url) as conn:
            row = conn.execute(
                "select owner_id, password_hash from web_accounts where id=%s", (account_id,)
            ).fetchone()
        self.assertEqual(row[0], self.owner)
        self.assertNotIn("strong-passphrase-123", row[1])
        self.assertTrue(web_auth.verify_password(row[1], "strong-passphrase-123"))
        self.assertFalse(web_auth.verify_password(row[1], "wrong-passphrase"))
        with self.assertRaises(web_auth.AccountAlreadyExists):
            web_auth.create_initial_account("other-owner", "other@example.test", "another-passphrase")

    def test_reset_revokes_sessions_and_clears_login_delays(self):
        account_id = web_auth.create_initial_account(self.owner, self.email, "old-passphrase-123")
        with psycopg.connect(self.url) as conn:
            conn.execute("insert into web_sessions (id, account_id, token_hash, csrf_secret, expires_at) values (%s,%s,%s,%s,now()+interval '1 day')", (str(uuid.uuid4()), account_id, "token-hash", "csrf",))
            conn.execute("insert into web_login_attempts (account_id, ip_address, attempts, retry_after) values (%s,%s,3,now()+interval '1 hour')", (account_id, "127.0.0.1"))
            conn.execute("insert into web_login_ip_attempts (ip_address, attempts, retry_after) values (%s,3,now()+interval '1 hour')", ("127.0.0.1",))
        web_auth.reset_password(account_id, "new-passphrase-456")
        with psycopg.connect(self.url) as conn:
            password_hash = conn.execute("select password_hash from web_accounts where id=%s", (account_id,)).fetchone()[0]
            revoked = conn.execute("select revoked_at is not null from web_sessions where account_id=%s", (account_id,)).fetchone()[0]
            attempts = conn.execute("select count(*) from web_login_attempts where account_id=%s", (account_id,)).fetchone()[0]
            ip_attempts = conn.execute("select count(*) from web_login_ip_attempts where ip_address=%s", ("127.0.0.1",)).fetchone()[0]
        self.assertTrue(web_auth.verify_password(password_hash, "new-passphrase-456"))
        self.assertFalse(web_auth.verify_password(password_hash, "old-passphrase-123"))
        self.assertTrue(revoked)
        self.assertEqual(attempts, 0)
        self.assertEqual(ip_attempts, 0)
