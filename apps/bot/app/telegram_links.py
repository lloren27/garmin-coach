"""Explicit Telegram identity to web-account association."""
from __future__ import annotations

import os
import uuid

import psycopg

DATABASE_URL = os.getenv("DATABASE_URL")


def _url() -> str:
    if not DATABASE_URL:
        raise RuntimeError("DATABASE_URL is required for Telegram links")
    return DATABASE_URL


def link_telegram_user(account_id: str, telegram_user_id: str, expected_owner_id: str) -> None:
    if not account_id or not telegram_user_id.strip() or not expected_owner_id.strip():
        raise ValueError("account, Telegram user and expected owner are required")
    with psycopg.connect(_url()) as conn:
        row = conn.execute(
            "select owner_id from web_accounts where id=%s and disabled_at is null for share",
            (account_id,),
        ).fetchone()
        if not row or row[0] != expected_owner_id:
            raise ValueError("active account owner does not match expected owner")
        created = conn.execute(
            """insert into telegram_account_links (id,telegram_user_id,account_id)
               values (%s,%s,%s) on conflict do nothing returning id""",
            (str(uuid.uuid4()), telegram_user_id.strip(), account_id),
        ).fetchone()
        if not created:
            raise ValueError("Telegram user or account already linked")


def resolve_telegram_owner(telegram_user_id: str) -> str | None:
    if not telegram_user_id:
        return None
    with psycopg.connect(_url()) as conn:
        row = conn.execute(
            """select account.owner_id from telegram_account_links link
               join web_accounts account on account.id=link.account_id
               where link.telegram_user_id=%s and link.revoked_at is null
                 and account.disabled_at is null""",
            (telegram_user_id,),
        ).fetchone()
    return str(row[0]) if row else None


def is_authorized_telegram_job(job: dict, expected_owner_id: str | None) -> bool:
    """Require a current active link and an explicit, matching job owner."""
    expected_owner = str(expected_owner_id or "").strip()
    owner_id = str(job.get("owner_id") or "").strip()
    telegram_user_id = str(job.get("user_id") or "").strip()
    if (
        job.get("delivery_channel", "telegram") != "telegram"
        or not job.get("chat_id")
        or not expected_owner
        or not telegram_user_id
        or str(job.get("chat_id")) != telegram_user_id
    ):
        return False
    if owner_id:
        if owner_id != expected_owner:
            return False
    elif telegram_user_id != expected_owner:
        # Historical Telegram jobs predate owner_id. Only the initial private
        # chat may inherit that owner, and it still needs an active link.
        return False
    try:
        return resolve_telegram_owner(telegram_user_id) == expected_owner
    except Exception:
        return False


def revoke_telegram_link(telegram_user_id: str, account_id: str) -> bool:
    with psycopg.connect(_url()) as conn:
        row = conn.execute(
            """update telegram_account_links set revoked_at=now()
               where telegram_user_id=%s and account_id=%s and revoked_at is null
               returning id""",
            (telegram_user_id, account_id),
        ).fetchone()
    return row is not None


def telegram_link_status(account_id: str, telegram_user_id: str, expected_owner_id: str) -> str:
    with psycopg.connect(_url()) as conn:
        row = conn.execute(
            """select account.owner_id, account.disabled_at, link.revoked_at
               from telegram_account_links link
               join web_accounts account on account.id=link.account_id
               where link.telegram_user_id=%s and link.account_id=%s
               order by (link.revoked_at is null) desc, link.linked_at desc limit 1""",
            (telegram_user_id, account_id),
        ).fetchone()
    if not row or row[0] != expected_owner_id:
        return "unlinked"
    return "active" if row[1] is None and row[2] is None else "inactive"
