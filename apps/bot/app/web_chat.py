"""PostgreSQL-backed web chat queue operations."""
from __future__ import annotations

import hashlib
import json
import uuid
from datetime import datetime, timedelta, timezone
from typing import Any

import psycopg
from psycopg.types.json import Jsonb

from . import store
from .config import settings
from .experience import format_factual_view


ACTIVE_STATUSES = ("pending", "running")
PUBLIC_STATUSES = {
    "pending": "queued",
    "running": "processing",
    "completed": "completed",
    "failed": "failed",
    "expired": "expired",
}
FACTUAL_AFTER_SECONDS = 150
MAX_JOB_TEXT_LENGTH = 4000
MAX_IDEMPOTENCY_KEY_LENGTH = 200


class WebChatError(ValueError):
    pass


class QueueFull(WebChatError):
    pass


class IdempotencyConflict(WebChatError):
    pass


class FactualNotReady(WebChatError):
    pass


class FactualUnavailable(WebChatError):
    pass


def _database_url() -> str:
    if not store.DATABASE_URL:
        raise RuntimeError("PostgreSQL is required for web chat")
    return store.DATABASE_URL


def _queue_limits() -> tuple[int, int]:
    pending_limit = settings.web_chat_pending_limit
    ttl_hours = settings.web_chat_ttl_hours
    if isinstance(pending_limit, bool) or pending_limit not in (1, 2):
        raise RuntimeError("WEB_CHAT_PENDING_LIMIT must be 1 or 2")
    if isinstance(ttl_hours, bool) or not isinstance(ttl_hours, int) or not 1 <= ttl_hours <= 168:
        raise RuntimeError("WEB_CHAT_TTL_HOURS must be between 1 and 168")
    return pending_limit, ttl_hours


def _decode_document(value: Any) -> dict[str, Any]:
    if isinstance(value, str):
        value = json.loads(value)
    return value if isinstance(value, dict) else {}


def _expire_due_jobs(conn: Any, owner_id: str) -> None:
    conn.execute(
        """update coach_ai_jobs
           set status = 'expired',
               document = jsonb_set(
                   jsonb_set(
                       jsonb_set(document, '{status}', '"expired"'::jsonb, true),
                       '{answer}', 'null'::jsonb, true
                   ),
                   '{error}', 'null'::jsonb, true
               ),
               updated_at = now()
           where delivery_channel = 'web'
             and document->>'owner_id' = %s
             and status in ('pending', 'running')
             and (expires_at is null or expires_at <= now())""",
        (owner_id,),
    )


def _public_job(row: tuple[Any, ...]) -> dict[str, Any]:
    job_id, status, raw_document, created_at, updated_at, expires_at = row
    document = _decode_document(raw_document)
    result = {
        "id": job_id,
        "status": PUBLIC_STATUSES.get(status, "failed"),
        "text": document.get("text"),
        "created_at": created_at.isoformat(),
        "updated_at": updated_at.isoformat(),
        "expires_at": expires_at.isoformat() if expires_at else None,
    }
    if status == "completed":
        result["answer"] = document.get("answer")
    if status == "failed":
        result["error"] = "La consulta no se pudo completar."
    return result


def enqueue_job(
    *, account_id: str, owner_id: str, text: str, idempotency_key: str
) -> tuple[dict[str, Any], bool]:
    text = text.strip()
    idempotency_key = idempotency_key.strip()
    if not text or len(text) > MAX_JOB_TEXT_LENGTH:
        raise WebChatError("text must contain between 1 and 4000 characters")
    if not idempotency_key or len(idempotency_key) > MAX_IDEMPOTENCY_KEY_LENGTH:
        raise WebChatError("invalid idempotency key")
    pending_limit, ttl_hours = _queue_limits()
    request_hash = hashlib.sha256(text.encode("utf-8")).hexdigest()

    with psycopg.connect(_database_url()) as conn:
        with conn.transaction():
            account = conn.execute(
                "select owner_id from web_accounts "
                "where id = %s and disabled_at is null for share",
                (account_id,),
            ).fetchone()
            if not account or account[0] != owner_id:
                raise WebChatError("account is unavailable")

            conn.execute(
                "select pg_advisory_xact_lock(hashtextextended(%s, 0))",
                (f"web-chat-owner:{owner_id}",),
            )
            conn.execute(
                "select pg_advisory_xact_lock(hashtextextended(%s, 0))",
                (f"web-chat-idempotency:{account_id}:{idempotency_key}",),
            )
            existing = conn.execute(
                """select i.request_hash, j.id, j.status, j.document,
                          j.created_at, j.updated_at, j.expires_at
                   from web_chat_idempotency i
                   join coach_ai_jobs j on j.id = i.job_id
                   where i.account_id = %s and i.idempotency_key = %s""",
                (account_id, idempotency_key),
            ).fetchone()
            if existing:
                if existing[0] != request_hash:
                    raise IdempotencyConflict("idempotency key was already used")
                if existing[2] not in PUBLIC_STATUSES or existing[3].get("owner_id") != owner_id:
                    raise IdempotencyConflict("idempotency key belongs to a different job")
                return _public_job(existing[1:]), False

            _expire_due_jobs(conn, owner_id)
            active_count = conn.execute(
                """select count(*) from coach_ai_jobs
                   where delivery_channel = 'web' and document->>'owner_id' = %s
                     and status in ('pending', 'running')
                     and expires_at > now()""",
                (owner_id,),
            ).fetchone()[0]
            if active_count >= pending_limit:
                raise QueueFull("web chat queue is full")

            job_id = str(uuid.uuid4())
            created_at = datetime.now(timezone.utc)
            expires_at = created_at + timedelta(hours=ttl_hours)
            document = {
                "id": job_id,
                "delivery_channel": "web",
                "web_account_id": account_id,
                "owner_id": owner_id,
                "chat_id": None,
                "user_id": None,
                "text": text,
                "source_kind": "text",
                "response_mode": "text",
                "status": "pending",
                "created_at": created_at.isoformat(),
                "claimed_at": None,
                "completed_at": None,
                "answer": None,
                "error": None,
                "factual_scope": "latest_available",
                "output_source": None,
            }
            conn.execute(
                """insert into coach_ai_jobs
                   (id, status, document, created_at, delivery_channel,
                    web_account_id, expires_at)
                   values (%s, 'pending', %s, %s, 'web', %s, %s)""",
                (job_id, Jsonb(document), created_at, account_id, expires_at),
            )
            conn.execute(
                """insert into web_chat_idempotency
                   (account_id, idempotency_key, request_hash, job_id)
                   values (%s, %s, %s, %s)""",
                (account_id, idempotency_key, request_hash, job_id),
            )
            row = conn.execute(
                """select id, status, document, created_at, updated_at, expires_at
                   from coach_ai_jobs where id = %s""",
                (job_id,),
            ).fetchone()
            return _public_job(row), True


def parse_since(value: str | None) -> datetime | None:
    if value is None:
        return None
    try:
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError as exc:
        raise WebChatError("invalid since timestamp") from exc
    if parsed.tzinfo is None or parsed.utcoffset() is None:
        raise WebChatError("since timestamp must include a timezone")
    return parsed.astimezone(timezone.utc)


def list_jobs(
    *, account_id: str, owner_id: str, since: datetime | None = None
) -> list[dict[str, Any]]:
    with psycopg.connect(_database_url()) as conn:
        with conn.transaction():
            _expire_due_jobs(conn, owner_id)
            rows = conn.execute(
                """select id, status, document, created_at, updated_at, expires_at
                   from coach_ai_jobs
                   where delivery_channel = 'web' and web_account_id = %s
                     and document->>'owner_id' = %s
                     and (%s::timestamptz is null or updated_at > %s)
                   order by updated_at asc, id asc limit 100""",
                (account_id, owner_id, since, since),
            ).fetchall()
            return [_public_job(row) for row in rows]


def get_job(*, account_id: str, owner_id: str, job_id: str) -> dict[str, Any] | None:
    with psycopg.connect(_database_url()) as conn:
        with conn.transaction():
            _expire_due_jobs(conn, owner_id)
            row = conn.execute(
                """select id, status, document, created_at, updated_at, expires_at
                   from coach_ai_jobs
                   where id = %s and delivery_channel = 'web'
                     and web_account_id = %s and document->>'owner_id' = %s""",
                (job_id, account_id, owner_id),
            ).fetchone()
            return _public_job(row) if row else None


def factual_read(
    *, account_id: str, owner_id: str, job_id: str, sync: dict[str, Any] | None
) -> dict[str, Any] | None:
    with psycopg.connect(_database_url()) as conn:
        with conn.transaction():
            _expire_due_jobs(conn, owner_id)
            row = conn.execute(
                """select id, status, document, created_at, updated_at, expires_at
                   from coach_ai_jobs
                   where id = %s and delivery_channel = 'web'
                     and web_account_id = %s and document->>'owner_id' = %s""",
                (job_id, account_id, owner_id),
            ).fetchone()
            if not row:
                return None
            job = _decode_document(row[2])
            status, created_at = row[1], row[3]

    if status not in ACTIVE_STATUSES:
        raise FactualUnavailable("factual view is available only while the job is active")
    available_at = created_at + timedelta(seconds=FACTUAL_AFTER_SECONDS)
    if datetime.now(timezone.utc) < available_at:
        raise FactualNotReady("factual view is not available yet")
    scope = job.get("factual_scope")
    if scope not in {"latest_available", "today", "latest_activity", "latest_training_day"}:
        scope = "latest_available"
    return {
        "kind": "factual",
        "label": "Datos actuales; no son una respuesta del coach",
        "job_id": job_id,
        "available_at": available_at.isoformat(),
        "content": format_factual_view(
            sync, scope=scope, now=datetime.now(timezone.utc), reference_at=created_at
        ),
    }