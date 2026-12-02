"""Provision and recover web accounts; no browser authentication routes yet."""
from __future__ import annotations

import os
import uuid
from pathlib import Path

import psycopg
from argon2 import PasswordHasher
from argon2.exceptions import VerifyMismatchError, VerificationError

DATABASE_URL = os.getenv("DATABASE_URL")
MIGRATION = Path(__file__).resolve().parents[1] / "migrations" / "20261129_create_web_accounts.sql"
PASSWORD_HASHER = PasswordHasher(time_cost=3, memory_cost=65536, parallelism=4)


class AccountAlreadyExists(ValueError):
    pass


def _database_url() -> str:
    if not DATABASE_URL:
        raise RuntimeError("DATABASE_URL is required for web accounts")
    return DATABASE_URL


def ensure_web_schema() -> None:
    """Run the additive account migration in a database transaction."""
    with psycopg.connect(_database_url()) as conn:
        conn.execute(MIGRATION.read_text(encoding="utf-8"))


def hash_password(password: str) -> str:
    if len(password) < 12:
        raise ValueError("password must have at least 12 characters")
    return PASSWORD_HASHER.hash(password)


def verify_password(password_hash: str, password: str) -> bool:
    try:
        return PASSWORD_HASHER.verify(password_hash, password)
    except (VerifyMismatchError, VerificationError):
        return False


def create_initial_account(owner_id: str, email: str, password: str) -> str:
    owner_id = owner_id.strip()
    email = email.strip().lower()
    if not owner_id or not email or "@" not in email:
        raise ValueError("owner_id and a valid email are required")
    password_hash = hash_password(password)
    account_id = str(uuid.uuid4())
    with psycopg.connect(_database_url()) as conn:
        with conn.transaction():
            conn.execute("select pg_advisory_xact_lock(703029)")
            if conn.execute("select 1 from web_accounts limit 1").fetchone():
                raise AccountAlreadyExists("initial web account already exists")
            conn.execute(
                "insert into web_accounts (id, owner_id, email, password_hash) values (%s,%s,%s,%s)",
                (account_id, owner_id, email, password_hash),
            )
    return account_id


def reset_password(account_id: str, password: str) -> None:
    password_hash = hash_password(password)
    with psycopg.connect(_database_url()) as conn:
        with conn.transaction():
            updated = conn.execute(
                "update web_accounts set password_hash=%s where id=%s returning id",
                (password_hash, account_id),
            ).fetchone()
            if not updated:
                raise ValueError("account not found")
            conn.execute(
                "update web_sessions set revoked_at=now() where account_id=%s and revoked_at is null",
                (account_id,),
            )
            conn.execute(
                "delete from web_login_ip_attempts where ip_address in "
                "(select ip_address from web_login_attempts where account_id=%s)",
                (account_id,),
            )
            conn.execute("delete from web_login_attempts where account_id=%s", (account_id,))


def find_account_id(email: str) -> str | None:
    with psycopg.connect(_database_url()) as conn:
        row = conn.execute(
            "select id from web_accounts where email=%s", (email.strip().lower(),)
        ).fetchone()
    return str(row[0]) if row else None


class LoginDelayed(ValueError):
    pass


class InvalidCredentials(ValueError):
    pass


def _token_hash(token: str) -> str:
    import hashlib

    return hashlib.sha256(token.encode("utf-8")).hexdigest()


def _retry_seconds(attempts: int) -> int:
    return min(2 ** min(attempts - 1, 6), 60)


def authenticate_web_account(email: str, password: str, ip_address: str) -> dict:
    """Check credentials, throttle failed attempts, and rotate the session."""
    import secrets

    email = email.strip().lower()
    with psycopg.connect(_database_url()) as conn:
        row = conn.execute(
            "select id, owner_id, email, password_hash, disabled_at from web_accounts where email=%s",
            (email,),
        ).fetchone()
        account_id = str(row[0]) if row else None
        ip_attempt = conn.execute(
            "select retry_after > now() from web_login_ip_attempts where ip_address=%s",
            (ip_address,),
        ).fetchone()
        account_attempt = conn.execute(
            "select retry_after > now() from web_login_attempts where account_id=%s and ip_address=%s",
            (account_id, ip_address),
        ).fetchone() if account_id else None
        if (ip_attempt and ip_attempt[0]) or (account_attempt and account_attempt[0]):
            raise LoginDelayed("try again shortly")

    valid = bool(row and row[4] is None and verify_password(row[3], password))
    if not valid:
        with psycopg.connect(_database_url()) as conn:
            with conn.transaction():
                attempt = conn.execute(
                    "insert into web_login_ip_attempts(ip_address, attempts) values (%s,1) "
                    "on conflict(ip_address) do update set attempts=web_login_ip_attempts.attempts+1 "
                    "returning attempts", (ip_address,),
                ).fetchone()[0]
                conn.execute(
                    "update web_login_ip_attempts set retry_after=now()+(%s * interval '1 second') "
                    "where ip_address=%s", (_retry_seconds(attempt), ip_address),
                )
                if account_id:
                    attempt = conn.execute(
                        "insert into web_login_attempts(account_id, ip_address, attempts) values (%s,%s,1) "
                        "on conflict(account_id,ip_address) do update set attempts=web_login_attempts.attempts+1 "
                        "returning attempts", (account_id, ip_address),
                    ).fetchone()[0]
                    conn.execute(
                        "update web_login_attempts set retry_after=now()+(%s * interval '1 second') "
                        "where account_id=%s and ip_address=%s",
                        (_retry_seconds(attempt), account_id, ip_address),
                    )
        raise InvalidCredentials("invalid credentials")

    token = secrets.token_urlsafe(32)
    csrf_token = secrets.token_urlsafe(32)
    with psycopg.connect(_database_url()) as conn:
        with conn.transaction():
            account = conn.execute(
                "select owner_id, email from web_accounts where id=%s and disabled_at is null for update",
                (account_id,),
            ).fetchone()
            if account is None:
                raise InvalidCredentials("invalid credentials")
            conn.execute("update web_sessions set revoked_at=now() where account_id=%s and revoked_at is null", (account_id,))
            conn.execute(
                "insert into web_sessions(id, account_id, token_hash, csrf_secret, expires_at) "
                "values (%s,%s,%s,%s,now()+interval '30 days')",
                (str(uuid.uuid4()), account_id, _token_hash(token), csrf_token),
            )
            conn.execute("delete from web_login_attempts where account_id=%s", (account_id,))
            conn.execute("delete from web_login_ip_attempts where ip_address=%s", (ip_address,))
    return {"token": token, "csrf_token": csrf_token, "account_id": account_id,
            "owner_id": account[0], "email": account[1]}


def read_web_session(token: str | None) -> dict | None:
    if not token:
        return None
    with psycopg.connect(_database_url()) as conn:
        row = conn.execute(
            "select a.id, a.owner_id, a.email, s.csrf_secret from web_sessions s "
            "join web_accounts a on a.id=s.account_id "
            "where s.token_hash=%s and s.expires_at>now() and s.revoked_at is null "
            "and a.disabled_at is null",
            (_token_hash(token),),
        ).fetchone()
    if row is None:
        return None
    return {"account_id": str(row[0]), "owner_id": row[1], "email": row[2], "csrf_token": row[3]}


def revoke_web_session(token: str) -> None:
    with psycopg.connect(_database_url()) as conn:
        conn.execute(
            "update web_sessions set revoked_at=now() where token_hash=%s and revoked_at is null",
            (_token_hash(token),),
        )
