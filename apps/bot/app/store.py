from __future__ import annotations

import json
import logging
import os
import uuid
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from typing import Any, TypedDict
from .file_state import atomic_json, serialized_file_state
from .plan_intent import requests_plan_change
from .pending_changes import create_pending_change, allowed_now
from .proposal_repository import FileProposalRepository, PostgresProposalRepository
from .ai_contracts import validate_deterministic_output
from .queue_status import QueueSnapshot


DATA_DIR = Path("data")
SYNC_FILE = DATA_DIR / "latest_sync.json"
SYNC_HISTORY_FILE = DATA_DIR / "sync_history.jsonl"
CHECKINS_FILE = DATA_DIR / "checkins.jsonl"
PROFILE_FILE = DATA_DIR / "athlete_profile.json"
SYNC_REQUEST_FILE = DATA_DIR / "sync_request.json"
AI_JOBS_FILE = DATA_DIR / "ai_jobs.json"
LAB_TESTS_FILE = DATA_DIR / "lab_tests.json"
WATTWISE_FILE = DATA_DIR / "wattwise_snapshot.json"
WELLNESS_HISTORY_FILE = DATA_DIR / "wellness_history.json"
TRAINING_PLAN_STATE_FILE = DATA_DIR / "training_plan_state.json"

DATABASE_URL = os.getenv("DATABASE_URL")
VALID_SYNC_MODES = {"full", "zepp_activities", "strava_activities"}
DELAY_NOTICE_LEASE_SECONDS = 120
DELAY_NOTICE_MIN_SEND_REMAINING_SECONDS = 15
DELAY_NOTICE_MAX_ATTEMPTS = 3
DELAY_NOTICE_DB_CONNECT_TIMEOUT_SECONDS = 5
DELAY_NOTICE_DB_STATEMENT_TIMEOUT_MS = 10000
DELAY_NOTICE_DB_LOCK_TIMEOUT_MS = 5000
STRENGTH_STATE_KEY = "strength_sessions"
WELLNESS_DAILY_DDL = """
create table if not exists wellness_daily (
    owner_id text not null,
    wellness_date date not null,
    source text not null,
    document jsonb not null,
    updated_at timestamptz not null default now(),
    primary key (owner_id, wellness_date, source)
)
"""


class DelayNoticeClaim(TypedDict):
    job_id: str
    chat_id: str
    source_kind: str
    created_at: datetime
    claimed_at: datetime
    claim_token: str
    factual_scope: str | None
    delivery_channel: str
    owner_id: str | None
    user_id: str | None


def save_sync(payload: dict[str, Any]) -> dict[str, Any]:
    # Carry availability metadata, never re-date historical measurements.
    import copy
    payload = copy.deepcopy(payload)
    previous = (load_sync() or {}).get('payload') or {}
    for new_states, old_states in (
        (payload.get('activity_provider_status') or {}, previous.get('activity_provider_status') or {}),
        ((payload.get('wellness') or {}).get('provider_status') or {},
         (previous.get('wellness') or {}).get('provider_status') or {}),
    ):
        for provider, status in new_states.items():
            if not status.get('last_success_at'):
                prior = (old_states.get(provider) or {}).get('last_success_at')
                if prior:
                    status['last_success_at'] = prior
    document = {
        "received_at": datetime.now(timezone.utc).isoformat(),
        "payload": payload,
    }
    owner_id = os.getenv("WEB_SYNC_OWNER_ID") or os.getenv("TELEGRAM_ALLOWED_USER_ID")
    if owner_id:
        upsert_wellness_days(payload, owner_id=owner_id)
    elif DATABASE_URL:
        logging.getLogger(__name__).error("wellness upsert skipped: owner ID unavailable")
    else:
        upsert_wellness_days(payload)
    if DATABASE_URL:
        save_sync_postgres(document)
        summary = payload.get("summary") if isinstance(payload, dict) else None
        activities = summary.get("activities") if isinstance(summary, dict) else None
        if isinstance(activities, list) and activities:
            if owner_id:
                try:
                    from .activity_repository import upsert_activities
                    upsert_activities(owner_id, activities, document["received_at"])
                except Exception as error:
                    logging.getLogger(__name__).error(
                        "activity upsert failed: %s", type(error).__name__
                    )
            else:
                logging.getLogger(__name__).error("activity upsert skipped: owner ID unavailable")
        return document

    DATA_DIR.mkdir(parents=True, exist_ok=True)
    SYNC_FILE.write_text(json.dumps(document, indent=2, ensure_ascii=True) + "\n")
    with SYNC_HISTORY_FILE.open("a", encoding="utf-8") as file:
        file.write(json.dumps(document, ensure_ascii=True) + "\n")
    return document


def load_sync(*, delay_notice_timeout: bool = False) -> dict[str, Any] | None:
    if DATABASE_URL:
        return load_sync_postgres(delay_notice_timeout=delay_notice_timeout)

    if not SYNC_FILE.exists():
        return None
    return json.loads(SYNC_FILE.read_text())


def load_sync_history(limit: int = 10) -> list[dict[str, Any]]:
    if DATABASE_URL:
        return load_sync_history_postgres(limit)

    if not SYNC_HISTORY_FILE.exists():
        return []
    rows = []
    for line in SYNC_HISTORY_FILE.read_text(encoding="utf-8").splitlines():
        if line.strip():
            rows.append(json.loads(line))
    return rows[-limit:]


def upsert_wellness_days(payload: dict[str, Any], owner_id: str = "default") -> None:
    wellness = payload.get("wellness") if isinstance(payload, dict) else None
    if not isinstance(wellness, dict) or wellness.get("schema_version") != 2:
        return
    if DATABASE_URL:
        upsert_wellness_days_postgres(wellness, owner_id)
        return
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    state = _load_wellness_history_file()
    owner = state.setdefault(owner_id, {})
    garmin = wellness.get("garmin") if isinstance(wellness.get("garmin"), dict) else {}
    zepp = wellness.get("zepp") if isinstance(wellness.get("zepp"), dict) else {}
    history = wellness.get("history") if isinstance(wellness.get("history"), dict) else {}
    for day in sorted(set(garmin) | set(zepp) | set(history)):
        entry = owner.setdefault(day, {"sources": {}})
        sources = entry.setdefault("sources", {})
        for source, days in (("garmin", garmin), ("zepp", zepp)):
            value = days.get(day)
            if isinstance(value, dict):
                sources[source] = value
        resolved = history.get(day)
        if isinstance(resolved, dict) and isinstance(resolved.get("effective"), dict):
            entry["effective"] = resolved["effective"]
    atomic_json(WELLNESS_HISTORY_FILE, state)


def load_wellness_history(limit: int = 10, owner_id: str = "default") -> dict[str, Any]:
    if DATABASE_URL:
        return load_wellness_history_postgres(limit, owner_id)
    owner = _load_wellness_history_file().get(owner_id, {})
    dates = sorted(owner)[-limit:]
    return {day: owner[day] for day in dates}


def load_wellness_day(owner_id: str, wellness_date: str) -> dict[str, Any] | None:
    if DATABASE_URL:
        import psycopg

        with psycopg.connect(DATABASE_URL) as conn:
            conn.execute("SET TRANSACTION READ ONLY")
            row = conn.execute(
                "select document from wellness_daily "
                "where owner_id = %s and wellness_date = %s and source = 'effective'",
                (owner_id, wellness_date),
            ).fetchone()
        document = row[0] if row else None
        if isinstance(document, str):
            document = json.loads(document)
        return document if isinstance(document, dict) else None

    owner = _load_wellness_history_file().get(owner_id, {})
    day = owner.get(wellness_date, {}) if isinstance(owner, dict) else {}
    effective = day.get("effective") if isinstance(day, dict) else None
    return effective if isinstance(effective, dict) else None


def load_wellness_range(owner_id: str, start: str, end: str) -> dict[str, dict[str, Any]]:
    """Effective wellness documents keyed by ISO day, for start <= day <= end."""
    if DATABASE_URL:
        import psycopg

        with psycopg.connect(DATABASE_URL) as conn:
            conn.execute("SET TRANSACTION READ ONLY")
            rows = conn.execute(
                "select wellness_date, document from wellness_daily "
                "where owner_id = %s and source = 'effective' and wellness_date between %s and %s",
                (owner_id, start, end),
            ).fetchall()
        result = {}
        for day, document in rows:
            if isinstance(document, str):
                document = json.loads(document)
            if isinstance(document, dict):
                result[str(day)[:10]] = document
        return result

    owner = _load_wellness_history_file().get(owner_id, {})
    if not isinstance(owner, dict):
        return {}
    return {
        day: entry["effective"] for day, entry in owner.items()
        if start <= day <= end and isinstance(entry, dict) and isinstance(entry.get("effective"), dict)
    }


def _load_wellness_history_file() -> dict[str, Any]:
    if not WELLNESS_HISTORY_FILE.exists():
        return {}
    value = json.loads(WELLNESS_HISTORY_FILE.read_text(encoding="utf-8"))
    return value if isinstance(value, dict) else {}


def save_wattwise(payload: dict[str, Any]) -> dict[str, Any]:
    document = {
        "received_at": datetime.now(timezone.utc).isoformat(),
        "payload": payload,
    }
    if DATABASE_URL:
        save_state_postgres("wattwise_snapshot", document)
        return document

    DATA_DIR.mkdir(parents=True, exist_ok=True)
    WATTWISE_FILE.write_text(json.dumps(document, indent=2, ensure_ascii=True) + "\n", encoding="utf-8")
    return document


def load_wattwise() -> dict[str, Any] | None:
    if DATABASE_URL:
        return load_state_postgres("wattwise_snapshot")
    if not WATTWISE_FILE.exists():
        return None
    document = json.loads(WATTWISE_FILE.read_text(encoding="utf-8"))
    return document if isinstance(document, dict) else None


def save_strength_state(document: dict[str, Any]) -> dict[str, Any]:
    save_state(STRENGTH_STATE_KEY, document)
    return document


def load_strength_state() -> dict[str, Any] | None:
    return load_state(STRENGTH_STATE_KEY)


def save_checkin(checkin: dict[str, Any]) -> dict[str, Any]:
    document = {
        "created_at": datetime.now(timezone.utc).isoformat(),
        "checkin": checkin,
    }
    if DATABASE_URL:
        save_checkin_postgres(document)
        return document

    DATA_DIR.mkdir(parents=True, exist_ok=True)
    with CHECKINS_FILE.open("a", encoding="utf-8") as file:
        file.write(json.dumps(document, ensure_ascii=True) + "\n")
    return document


def load_checkins(limit: int = 5) -> list[dict[str, Any]]:
    if DATABASE_URL:
        return load_checkins_postgres(limit)

    if not CHECKINS_FILE.exists():
        return []
    rows = []
    for line in CHECKINS_FILE.read_text(encoding="utf-8").splitlines():
        if line.strip():
            rows.append(json.loads(line))
    return rows[-limit:]


def save_profile(profile: dict[str, Any]) -> dict[str, Any]:
    document = {
        "updated_at": datetime.now(timezone.utc).isoformat(),
        "profile": profile,
    }
    if DATABASE_URL:
        save_profile_postgres(document)
        return document

    DATA_DIR.mkdir(parents=True, exist_ok=True)
    PROFILE_FILE.write_text(json.dumps(document, indent=2, ensure_ascii=True) + "\n")
    return document


def load_profile() -> dict[str, Any] | None:
    if DATABASE_URL:
        return load_profile_postgres()

    if not PROFILE_FILE.exists():
        return None
    return json.loads(PROFILE_FILE.read_text())


def save_lab_test(result: dict[str, Any]) -> dict[str, Any]:
    document = {
        "id": str(result.get("id") or uuid.uuid4()),
        "created_at": datetime.now(timezone.utc).isoformat(),
        "status": "pending",
        "source": result.get("source") or {},
        "extracted": result.get("extracted") or {},
        "profile_update": result.get("profile_update") or {},
        "notes": result.get("notes") or [],
        "raw_excerpt": str(result.get("raw_excerpt") or "")[:2500],
    }
    tests = load_lab_tests(100)
    tests.append(document)
    save_lab_tests(tests)
    save_state("pending_lab_test", document)
    return document


def load_lab_tests(limit: int = 10) -> list[dict[str, Any]]:
    if DATABASE_URL:
        state = load_state_postgres("lab_tests") or {}
        tests = state.get("tests") or []
        return tests[-limit:] if isinstance(tests, list) else []

    if not LAB_TESTS_FILE.exists():
        return []
    state = json.loads(LAB_TESTS_FILE.read_text(encoding="utf-8"))
    tests = state.get("tests") if isinstance(state, dict) else state
    return tests[-limit:] if isinstance(tests, list) else []


def load_pending_lab_test() -> dict[str, Any] | None:
    document = load_state("pending_lab_test")
    if document:
        return document
    for item in reversed(load_lab_tests(100)):
        if item.get("status") == "pending":
            return item
    return None


def mark_lab_test_applied(test_id: str | None = None) -> dict[str, Any] | None:
    tests = load_lab_tests(100)
    selected = None
    for item in reversed(tests):
        if test_id and item.get("id") != test_id:
            continue
        if not test_id and item.get("status") != "pending":
            continue
        selected = item
        break
    if not selected:
        return None

    selected["status"] = "applied"
    selected["applied_at"] = datetime.now(timezone.utc).isoformat()
    save_lab_tests(tests)
    pending = load_pending_lab_test()
    if pending and pending.get("id") == selected.get("id"):
        save_state("pending_lab_test", {})
    return selected


def update_lab_test(test_id: str | None, extracted_update: dict[str, Any], profile_update: dict[str, Any]) -> dict[str, Any] | None:
    tests = load_lab_tests(100)
    selected = select_lab_test(tests, test_id)
    if not selected:
        return None

    extracted = dict(selected.get("extracted") or {})
    extracted.update({key: value for key, value in extracted_update.items() if value not in (None, "")})
    update = dict(selected.get("profile_update") or {})
    update.update({key: value for key, value in profile_update.items() if value not in (None, "")})
    selected["extracted"] = extracted
    selected["profile_update"] = update
    selected["status"] = "pending"
    selected["corrected_at"] = datetime.now(timezone.utc).isoformat()

    notes = list(selected.get("notes") or [])
    if "Correccion manual aplicada desde Telegram." not in notes:
        notes.append("Correccion manual aplicada desde Telegram.")
    selected["notes"] = notes

    save_lab_tests(tests)
    save_state("pending_lab_test", selected)
    return selected


def discard_lab_test(test_id: str | None = None) -> dict[str, Any] | None:
    tests = load_lab_tests(100)
    selected = select_lab_test(tests, test_id)
    if not selected:
        return None

    selected["status"] = "discarded"
    selected["discarded_at"] = datetime.now(timezone.utc).isoformat()
    save_lab_tests(tests)
    pending = load_pending_lab_test()
    if pending and pending.get("id") == selected.get("id"):
        save_state("pending_lab_test", {})
    return selected


def select_lab_test(tests: list[dict[str, Any]], test_id: str | None = None) -> dict[str, Any] | None:
    for item in reversed(tests):
        full_id = str(item.get("id") or "")
        if test_id and full_id != test_id and not full_id.startswith(test_id):
            continue
        if not test_id and item.get("status") != "pending":
            continue
        return item
    return None


def save_lab_tests(tests: list[dict[str, Any]]) -> None:
    state = {"tests": tests[-100:]}
    if DATABASE_URL:
        save_state_postgres("lab_tests", state)
        return
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    LAB_TESTS_FILE.write_text(json.dumps(state, indent=2, ensure_ascii=True) + "\n", encoding="utf-8")


def save_sync_request(requested_by: str | None = None, mode: str = "full") -> dict[str, Any]:
    if mode not in VALID_SYNC_MODES:
        raise ValueError("invalid sync mode")
    document = {
        "requested_at": datetime.now(timezone.utc).isoformat(),
        "requested_by": requested_by,
        "mode": mode,
        "status": "pending",
        "completed_at": None,
        "last_error": None,
    }
    if DATABASE_URL:
        save_state_postgres("sync_request", document)
        return document

    DATA_DIR.mkdir(parents=True, exist_ok=True)
    SYNC_REQUEST_FILE.write_text(json.dumps(document, indent=2, ensure_ascii=True) + "\n")
    return document


def load_sync_request() -> dict[str, Any] | None:
    if DATABASE_URL:
        return load_state_postgres("sync_request")

    if not SYNC_REQUEST_FILE.exists():
        return None
    return json.loads(SYNC_REQUEST_FILE.read_text())


def complete_sync_request(status: str = "completed", error: str | None = None) -> dict[str, Any] | None:
    document = load_sync_request()
    if not document:
        return None
    document.update(
        {
            "status": status,
            "completed_at": datetime.now(timezone.utc).isoformat(),
            "last_error": error,
        }
    )
    if DATABASE_URL:
        save_state_postgres("sync_request", document)
        return document

    DATA_DIR.mkdir(parents=True, exist_ok=True)
    SYNC_REQUEST_FILE.write_text(json.dumps(document, indent=2, ensure_ascii=True) + "\n")
    return document

@serialized_file_state
def create_ai_job(
    chat_id: str,
    text: str,
    user_id: str | None = None,
    audio_file_id: str | None = None,
    audio_unique_id: str | None = None,
    audio_duration: int | None = None,
    document_file_id: str | None = None,
    document_unique_id: str | None = None,
    document_name: str | None = None,
    document_mime_type: str | None = None,
    document_size: int | None = None,
    source_kind: str = "text",
    response_mode: str = "text",
    required_engine: str | None = None,
    factual_scope: str | None = None,
    owner_id: str | None = None,
) -> dict[str, Any]:
    if required_engine not in (None, "v3"):
        raise ValueError("unsupported required_engine")
    supported_scopes = {None, "latest_available", "today", "latest_activity", "latest_training_day"}
    if factual_scope not in supported_scopes:
        raise ValueError("unsupported factual_scope")
    now = datetime.now(timezone.utc).isoformat()
    document = {
        "id": str(uuid.uuid4()),
        "delivery_channel": "telegram",
        "chat_id": str(chat_id),
        "owner_id": str(owner_id or chat_id),
        "user_id": user_id,
        "text": text.strip(),
        "audio_file_id": audio_file_id,
        "audio_unique_id": audio_unique_id,
        "audio_duration": audio_duration,
        "document_file_id": document_file_id,
        "document_unique_id": document_unique_id,
        "document_name": document_name,
        "document_mime_type": document_mime_type,
        "document_size": document_size,
        "source_kind": source_kind,
        "response_mode": response_mode,
        "transcript": None,
        "status": "pending",
        "created_at": now,
        "claimed_at": None,
        "completed_at": None,
        "answer": None,
        "error": None,
        "structured_output": None,
        "output_source": None,
    }
    if required_engine is not None:
        document["required_engine"] = required_engine
    if factual_scope is not None:
        document["factual_scope"] = factual_scope
    if DATABASE_URL:
        create_ai_job_postgres(document)
        return document

    _bind_job_plan(document, load_active_training_plan(document["owner_id"]))
    jobs = load_ai_jobs_file()
    jobs.append(document)
    save_ai_jobs_file(jobs)
    return document


def _bind_job_plan(job, plan):
    requested = requests_plan_change(job['text']) and not job.get('document_file_id')
    job.update({
        'owner_id': job.get('owner_id') or job['chat_id'],
        'interaction_mode': 'PLAN_CHANGE' if requested else 'ANALYZE',
        'requested_change_proposal': bool(requested and plan),
        'plan_id': plan['id'] if plan else None,
        'plan_revision': plan.get('revision', 1) if plan else None,
    })


@serialized_file_state
def prepare_proposal_context(job, sources):
    """Return one effective permission; persist generation sources for validation."""
    def prepare(current, repo):
        plan = repo.read_plan(current.get('plan_id'))
        effective = current.get('delivery_channel', 'telegram') == 'telegram' and allowed_now(current, plan)
        current['proposal_execution_allowed'] = effective
        current['proposal_evidence_sources'] = sorted(sources)
        return {'training_plan': plan, 'change_proposal_allowed_now': effective}

    if DATABASE_URL:
        import psycopg
        from psycopg.types.json import Jsonb
        with psycopg.connect(DATABASE_URL) as conn:
            row = conn.execute('select document from coach_ai_jobs where id = %s for update', (job['id'],)).fetchone()
            current = row[0]
            context = prepare(current, PostgresProposalRepository(conn))
            conn.execute('update coach_ai_jobs set document = %s where id = %s', (Jsonb(current), job['id']))
            return context
    jobs = load_ai_jobs_file()
    current = next(j for j in jobs if j['id'] == job['id'])
    context = prepare(current, FileProposalRepository(DATA_DIR, TRAINING_PLAN_STATE_FILE))
    save_ai_jobs_file(jobs)
    return context


@serialized_file_state
def complete_ai_job(
    job_id: str,
    status: str = "completed",
    answer: str | None = None,
    error: str | None = None,
    transcript: str | None = None,
    response_mode: str | None = None,
    structured_output: dict[str, Any] | None = None,
    output_source: str | None = None,
) -> dict[str, Any] | None:
    if output_source == 'deterministic':
        validate_deterministic_output(structured_output, answer, status)
    if DATABASE_URL:
        return complete_ai_job_postgres(
            job_id=job_id,
            status=status,
            answer=answer,
            error=error,
            transcript=transcript,
            response_mode=response_mode,
            structured_output=structured_output,
            output_source=output_source,
        )

    jobs = load_ai_jobs_file()
    now = datetime.now(timezone.utc).isoformat()
    completed = None

    for job in jobs:
        if job.get("id") == job_id:
            if output_source == 'ollama':
                proposal = create_pending_change(structured_output, job,
                    FileProposalRepository(DATA_DIR, TRAINING_PLAN_STATE_FILE))
                if proposal:
                    if job.get('status') == 'completed' and job.get('pending_change'):
                        return {**job, '_completion_replayed': True}
                    job['pending_change'] = proposal
            job.update(
                {
                    "status": status,
                    "completed_at": now,
                    "answer": answer,
                    "error": error,
                    "structured_output": structured_output,
                    "output_source": output_source,
                }
            )

            if transcript is not None:
                job["transcript"] = transcript

            if response_mode is not None:
                job["response_mode"] = response_mode

            completed = job
            break

    if completed:
        save_ai_jobs_file(jobs)

    return completed


@serialized_file_state
def claim_next_ai_job() -> dict[str, Any] | None:
    if DATABASE_URL:
        return claim_next_ai_job_postgres()

    jobs = load_ai_jobs_file()
    now = datetime.now(timezone.utc).isoformat()
    claimed = None
    for job in jobs:
        if job.get("status") == "pending" or _stale_running_job(job):
            job["status"] = "running"
            job["claimed_at"] = now
            claimed = job
            break
    if claimed:
        save_ai_jobs_file(jobs)
    return claimed


def load_ai_job(job_id: str) -> dict[str, Any] | None:
    if DATABASE_URL:
        import psycopg

        with psycopg.connect(DATABASE_URL) as conn:
            row = conn.execute(
                "select document, delivery_channel from coach_ai_jobs where id = %s",
                (job_id,),
            ).fetchone()
        if not row:
            return None
        job = row[0]
        if isinstance(job, str):
            job = json.loads(job)
        job["delivery_channel"] = row[1]
        return job
    return next((job for job in load_ai_jobs_file() if job.get("id") == job_id), None)


def load_ai_jobs_file() -> list[dict[str, Any]]:
    if not AI_JOBS_FILE.exists():
        return []
    value = json.loads(AI_JOBS_FILE.read_text())
    return value if isinstance(value, list) else []


def save_ai_jobs_file(jobs: list[dict[str, Any]]) -> None:
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    # Proposal foreign references and retries must survive job retention.
    atomic_json(AI_JOBS_FILE, jobs)


def _stale_running_job(job: dict[str, Any]) -> bool:
    if job.get("status") != "running":
        return False
    claimed_at = job.get("claimed_at")
    if not claimed_at:
        return True
    try:
        claimed = datetime.fromisoformat(str(claimed_at).replace("Z", "+00:00"))
    except ValueError:
        return True
    if claimed.tzinfo is None:
        claimed = claimed.replace(tzinfo=timezone.utc)
    age = datetime.now(timezone.utc) - claimed.astimezone(timezone.utc)
    return age.total_seconds() > 15 * 60


@serialized_file_state
def save_training_plan(
    plan: dict[str, Any],
    owner_id: str,
) -> dict[str, Any]:
    plan_id = str(uuid.uuid4())
    now = datetime.now(timezone.utc).isoformat()

    sessions = []
    for sequence, session in enumerate(plan.get("sessions") or []):
        session_document = dict(session)
        session_document.update(
            {
                "id": str(uuid.uuid4()),
                "training_plan_id": plan_id,
                "owner_id": str(owner_id),
                "sequence": int(session.get("sequence", sequence)),
                "status": str(session.get("status") or "planned"),
                "optional": bool(session.get("optional", False)),
                "created_at": now,
                "updated_at": now,
            }
        )
        sessions.append(session_document)

    plan_document = {
        "id": plan_id,
        "revision": 1,
        "owner_id": str(owner_id),
        "status": "active",
        "start_date": str(plan["start_date"]),
        "end_date": str(plan["end_date"]),
        "objective": plan.get("objective"),
        "mode": plan.get("mode"),
        "source_sync_at": plan.get("source_sync_at"),
        "created_at": now,
        "updated_at": now,
        **{key: plan[key] for key in ("phases", "goal_plan") if key in plan},
    }

    if DATABASE_URL:
        save_training_plan_postgres(plan_document, sessions)
    else:
        from .config import settings
        if settings.training_plan_activity_links_enabled:
            raise RuntimeError("Training plan revision storage is unavailable")
        save_training_plan_file(plan_document, sessions)

    return {
        **plan_document,
        "sessions": sessions,
    }


def _training_plan_metadata(
    plan: dict[str, Any],
) -> dict[str, Any]:
    normalized_fields = {
        "id",
        "revision",
        "owner_id",
        "status",
        "start_date",
        "end_date",
        "objective",
        "mode",
        "source_sync_at",
        "created_at",
        "updated_at",
        "sessions",
    }

    return {
        key: value
        for key, value in plan.items()
        if key not in normalized_fields
    }


def _planned_session_metadata(
    session: dict[str, Any],
) -> dict[str, Any]:
    normalized_fields = {
        "id",
        "training_plan_id",
        "owner_id",
        "date",
        "sequence",
        "sport",
        "session_type",
        "status",
        "optional",
        "completed_activity_id",
        "created_at",
        "updated_at",
    }

    return {
        key: value
        for key, value in session.items()
        if key not in normalized_fields
    }


def save_training_plan_postgres(
    plan: dict[str, Any],
    sessions: list[dict[str, Any]],
) -> None:
    import psycopg
    from psycopg.types.json import Jsonb

    with psycopg.connect(DATABASE_URL) as conn:
        ensure_schema(conn)

        with conn.transaction():
            from .config import settings
            if settings.training_plan_activity_links_enabled:
                from .web_training_plan_editor import snapshot
                conn.execute("SELECT pg_advisory_xact_lock(hashtextextended(%s, 0))", (str(plan["owner_id"]),))
                previous = conn.execute(
                    "SELECT id, revision FROM training_plans WHERE owner_id=%s AND status='active' FOR UPDATE",
                    (plan["owner_id"],),
                ).fetchone()
                if previous:
                    snapshot(conn, plan["owner_id"], previous[0], previous[1], str(plan["owner_id"]), "Plan superseded")
                    conn.execute("UPDATE training_plans SET revision=revision+1 WHERE owner_id=%s AND id=%s", (plan["owner_id"], previous[0]))
            # Solo puede haber un plan activo por usuario.
            conn.execute(
                """
                update training_plans
                set status = 'superseded',
                    updated_at = now()
                where owner_id = %s
                  and status = 'active'
                """,
                (plan["owner_id"],),
            )

            conn.execute(
                """
                insert into training_plans (
                    id,
                    owner_id,
                    status,
                    start_date,
                    end_date,
                    objective,
                    mode,
                    source_sync_at,
                    document,
                    created_at,
                    updated_at
                )
                values (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
                """,
                (
                    plan["id"],
                    plan["owner_id"],
                    plan["status"],
                    plan["start_date"],
                    plan["end_date"],
                    plan.get("objective"),
                    plan.get("mode"),
                    plan.get("source_sync_at"),
                    Jsonb(_training_plan_metadata(plan)),
                    plan["created_at"],
                    plan["updated_at"],
                ),
            )

            for session in sessions:
                conn.execute(
                    """
                    insert into planned_sessions (
                        id,
                        training_plan_id,
                        owner_id,
                        session_date,
                        sequence,
                        sport,
                        session_type,
                        status,
                        optional,
                        completed_activity_id,
                        document,
                        created_at,
                        updated_at
                    )
                    values (
                        %s, %s, %s, %s, %s, %s, %s,
                        %s, %s, %s, %s, %s, %s
                    )
                    """,
                    (
                        session["id"],
                        session["training_plan_id"],
                        session["owner_id"],
                        session["date"],
                        session["sequence"],
                        session["sport"],
                        session["session_type"],
                        session["status"],
                        session["optional"],
                        session.get("completed_activity_id"),
                        Jsonb(_planned_session_metadata(session)),
                        session["created_at"],
                        session["updated_at"],
                    ),
                )
                if conn.execute("SELECT to_regclass('planned_session_components')").fetchone()[0] is not None:
                    conn.execute(
                        "INSERT INTO planned_session_components(owner_id,session_id,position,sport) VALUES (%s,%s,0,%s)",
                        (session["owner_id"], session["id"], session["sport"]),
                    )


def save_training_plan_file(
    plan: dict[str, Any],
    sessions: list[dict[str, Any]],
) -> None:
    state = load_training_plan_state_file()

    plans = state.get("plans") or []
    stored_sessions = state.get("sessions") or []

    for existing in plans:
        if (
            existing.get("owner_id") == plan["owner_id"]
            and existing.get("status") == "active"
        ):
            existing["status"] = "superseded"
            existing["updated_at"] = datetime.now(timezone.utc).isoformat()

    plans.append(plan)
    stored_sessions.extend(sessions)

    # Keep identities referenced by jobs and proposals.

    retained_plan_ids = {
        str(plan.get("id"))
        for plan in plans
        if plan.get("id")
    }

    stored_sessions = [
        session
        for session in stored_sessions
        if str(session.get("training_plan_id"))
        in retained_plan_ids
    ]

    state = {
        "plans": plans,
        "sessions": stored_sessions,
    }

    DATA_DIR.mkdir(parents=True, exist_ok=True)
    atomic_json(TRAINING_PLAN_STATE_FILE, state)


def load_training_plan_state_file() -> dict[str, Any]:
    if not TRAINING_PLAN_STATE_FILE.exists():
        return {
            "plans": [],
            "sessions": [],
        }

    state = json.loads(
        TRAINING_PLAN_STATE_FILE.read_text(encoding="utf-8")
    )

    if not isinstance(state, dict):
        return {
            "plans": [],
            "sessions": [],
        }

    return state


def load_week_plans_for_job(job_id: str, monday: date) -> dict[str, Any] | None:
    """Read plans known when a job was created, including superseded plans."""
    if monday.weekday() != 0:
        raise ValueError("week_start must be a Monday")
    sunday = monday + timedelta(days=6)
    if DATABASE_URL:
        return load_week_plans_for_job_postgres(job_id, monday, sunday)

    job = next((item for item in load_ai_jobs_file() if item.get("id") == job_id), None)
    if job is None:
        return None
    owner_id = str(job.get("owner_id") or job.get("chat_id") or "")
    if not owner_id:
        raise ValueError("job owner is unavailable")
    job_created_at = _aware_timestamp(job.get("created_at"))
    state = load_training_plan_state_file()
    sessions_by_plan: dict[str, list[dict[str, Any]]] = {}
    for session in state.get("sessions") or []:
        if (str(session.get("owner_id")) == owner_id
                and _aware_timestamp(session.get("created_at")) <= job_created_at):
            sessions_by_plan.setdefault(str(session.get("training_plan_id")), []).append(session)

    plans = []
    for plan in state.get("plans") or []:
        if str(plan.get("owner_id")) != owner_id:
            continue
        start_date = date.fromisoformat(str(plan.get("start_date")))
        end_date = date.fromisoformat(str(plan.get("end_date")))
        if not (start_date <= sunday and end_date >= monday):
            continue
        if _aware_timestamp(plan.get("created_at")) > job_created_at:
            continue
        plan_sessions = sorted(
            sessions_by_plan.get(str(plan.get("id")), []),
            key=lambda session: (
                str(session.get("date") or ""),
                int(session.get("sequence", 0)),
                str(session.get("id") or ""),
            ),
        )
        plans.append({**plan, "revision": plan.get("revision", 1), "sessions": plan_sessions})
    plans.sort(key=lambda plan: (_aware_timestamp(plan.get("created_at")), str(plan.get("id"))))
    return {
        "week_start": monday.isoformat(),
        "week_end": sunday.isoformat(),
        "owner_id": owner_id,
        "plans": plans,
    }


def _aware_timestamp(value: Any) -> datetime:
    parsed = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
    if parsed.tzinfo is None:
        raise ValueError("timestamp must include a timezone")
    return parsed.astimezone(timezone.utc)


def _attach_session_activity_ids(conn: Any, owner_id: str, sessions: list[dict[str, Any]], *, as_of: Any = None) -> None:
    from .config import settings
    if not settings.training_plan_activity_links_enabled or not sessions:
        return
    by_id = {session['id']: session for session in sessions}
    for session in sessions:
        session['activity_ids'] = []
        session['activity_sources'] = {}
    rows = conn.execute(
        "SELECT l.session_id, l.activity_id, COALESCE((SELECT jsonb_agg(jsonb_build_object('source', r.source, 'source_activity_id', r.source_activity_id)) "
        "FROM activity_source_records r WHERE r.owner_id=l.owner_id AND r.activity_id=l.activity_id), '[]'::jsonb) "
        'FROM planned_session_activities l WHERE l.owner_id=%s AND l.session_id = ANY(%s) AND (%s::timestamptz IS NULL OR l.created_at <= %s) '
        'ORDER BY l.session_id, l.position',
        (owner_id, list(by_id), as_of, as_of),
    ).fetchall()
    for session_id, activity_id, sources in rows:
        identifier = str(activity_id)
        by_id[session_id]['activity_ids'].append(identifier)
        by_id[session_id]['activity_sources'][identifier] = sources
    if as_of is not None:
        # Links can have been deleted after a job was queued. Reconstruct them
        # from the audit rather than treating the current link table as history.
        events = conn.execute(
            "SELECT a.session_id, a.activity_id, a.action, a.created_at, a.details, "
            "COALESCE((SELECT jsonb_agg(jsonb_build_object('source', r.source, 'source_activity_id', r.source_activity_id)) "
            "FROM activity_source_records r WHERE r.owner_id=a.owner_id AND r.activity_id=a.activity_id), '[]'::jsonb) "
            "FROM training_plan_activity_audit a WHERE a.owner_id=%s AND a.session_id=ANY(%s) "
            "ORDER BY a.session_id, COALESCE((a.details->>'revision')::integer, 0), a.created_at, a.id",
            (owner_id, list(by_id)),
        ).fetchall()
        event_sessions = {row[0] for row in events if row[2] in ('legacy_import', 'linked', 'unlinked')}
        for session_id in event_sessions:
            by_id[session_id]['activity_ids'] = []
            by_id[session_id]['activity_sources'] = {}
        future_result_seen = set()
        for session_id, activity_id, action, created_at, details, sources in events:
            session = by_id[session_id]
            if action == 'result_changed' and created_at > as_of and session_id not in future_result_seen:
                session['status'] = details.get('previous_status', session.get('status'))
                future_result_seen.add(session_id)
            if action not in ('legacy_import', 'linked', 'unlinked') or (action != 'legacy_import' and created_at > as_of):
                continue
            identifier = str(activity_id)
            if action in ('legacy_import', 'linked') and identifier not in session['activity_ids']:
                session['activity_ids'].append(identifier)
                session['activity_sources'][identifier] = sources
            elif action == 'unlinked' and identifier in session['activity_ids']:
                session['activity_ids'].remove(identifier)
                session['activity_sources'].pop(identifier, None)


def load_week_plans_for_job_postgres(
    job_id: str, monday: date, sunday: date,
) -> dict[str, Any] | None:
    import psycopg

    with psycopg.connect(DATABASE_URL) as conn:
        conn.execute("SET TRANSACTION READ ONLY")
        job_row = conn.execute(
            "select document, created_at from coach_ai_jobs where id = %s",
            (job_id,),
        ).fetchone()
        if job_row is None:
            return None
        job_document = job_row[0]
        if isinstance(job_document, str):
            job_document = json.loads(job_document)
        owner_id = str(job_document.get("owner_id") or job_document.get("chat_id") or "")
        if not owner_id:
            raise ValueError("job owner is unavailable")

        version = job_document.get('week_plan_context_version')
        if version is not None and (type(version) is not int or version != 1):
            raise ValueError('unsupported captured plan context')
        captured_context_required = version == 1
        if conn.execute("SELECT to_regclass('training_plan_job_contexts')").fetchone()[0]:
            captured = conn.execute(
                'SELECT owner_id, plans FROM training_plan_job_contexts WHERE job_id=%s', (job_id,),
            ).fetchone()
            if captured is not None:
                if captured[0] != owner_id or not isinstance(captured[1], list):
                    raise ValueError('invalid captured plan context')
                plans = [plan for plan in captured[1]
                         if date.fromisoformat(plan['start_date']) <= sunday
                         and date.fromisoformat(plan['end_date']) >= monday]
                if any(plan.get('owner_id') != owner_id for plan in plans):
                    raise ValueError('invalid captured plan owner')
                return {'week_start': monday.isoformat(), 'week_end': sunday.isoformat(),
                        'owner_id': owner_id, 'plans': plans}
        if captured_context_required:
            raise ValueError('captured plan context is unavailable')

        plan_rows = conn.execute(
            """
            select id, owner_id, status, start_date, end_date, objective, mode,
                   source_sync_at, document, created_at, updated_at, revision
            from training_plans
            where owner_id = %s
              and start_date <= %s
              and end_date >= %s
              and created_at <= %s
            order by created_at, id
            """,
            (owner_id, sunday, monday, job_row[1]),
        ).fetchall()

        plans = []
        by_id = {}
        for row in plan_rows:
            metadata = row[8] or {}
            if isinstance(metadata, str):
                metadata = json.loads(metadata)
            plan = {
                **metadata,
                "id": row[0],
                "owner_id": row[1],
                "status": row[2],
                "start_date": row[3].isoformat(),
                "end_date": row[4].isoformat(),
                "objective": row[5],
                "mode": row[6],
                "source_sync_at": row[7].isoformat() if row[7] else None,
                "created_at": row[9].isoformat(),
                "updated_at": row[10].isoformat(),
                "revision": row[11],
                "sessions": [],
            }
            plans.append(plan)
            by_id[row[0]] = plan

        if by_id:
            session_rows = conn.execute(
                """
                select id, training_plan_id, owner_id, session_date, sequence,
                       sport, session_type, status, optional, completed_activity_id,
                       document, created_at, updated_at
                from planned_sessions
                where owner_id = %s
                  and training_plan_id = any(%s)
                  and created_at <= %s
                order by session_date, sequence, id
                """,
                (owner_id, list(by_id), job_row[1]),
            ).fetchall()
            for row in session_rows:
                metadata = row[10] or {}
                if isinstance(metadata, str):
                    metadata = json.loads(metadata)
                by_id[row[1]]["sessions"].append({
                    **metadata,
                    "id": row[0],
                    "training_plan_id": row[1],
                    "owner_id": row[2],
                    "date": row[3].isoformat(),
                    "sequence": row[4],
                    "sport": row[5],
                    "session_type": row[6],
                    "status": row[7],
                    "optional": row[8],
                    "completed_activity_id": row[9],
                    "created_at": row[11].isoformat(),
                    "updated_at": row[12].isoformat(),
                })
            _attach_session_activity_ids(conn, owner_id, [session for plan in plans for session in plan['sessions']], as_of=job_row[1])

    return {
        "week_start": monday.isoformat(),
        "week_end": sunday.isoformat(),
        "owner_id": owner_id,
        "plans": plans,
    }


def load_active_training_plan(
    owner_id: str,
) -> dict[str, Any] | None:
    if DATABASE_URL:
        return load_active_training_plan_postgres(owner_id)

    state = load_training_plan_state_file()

    plans = [
        plan
        for plan in state.get("plans") or []
        if plan.get("owner_id") == str(owner_id)
        and plan.get("status") == "active"
    ]

    if not plans:
        return None

    plan = dict(plans[-1])
    plan.setdefault('revision', 1)

    sessions = [
        session
        for session in state.get("sessions") or []
        if session.get("training_plan_id") == plan["id"]
    ]

    sessions.sort(
        key=lambda session: (
            str(session.get("date") or ""),
            int(session.get("sequence", 0)),
        )
    )

    plan["sessions"] = sessions
    return plan


def load_active_training_plan_postgres(
    owner_id: str,
    *,
    read_only: bool = False,
) -> dict[str, Any] | None:
    import psycopg

    with psycopg.connect(DATABASE_URL) as conn:
        if read_only:
            conn.execute("SET TRANSACTION READ ONLY")
        else:
            ensure_schema(conn)

        row = conn.execute(
            """
            select
                id,
                owner_id,
                status,
                start_date,
                end_date,
                objective,
                mode,
                source_sync_at,
                document,
                created_at,
                updated_at,
                revision
            from training_plans
            where owner_id = %s
              and status = 'active'
            order by created_at desc
            limit 1
            """,
            (str(owner_id),),
        ).fetchone()

        if not row:
            return None

        metadata = row[8] or {}

        if isinstance(metadata, str):
            metadata = json.loads(metadata)

        session_rows = conn.execute(
            """
            select
                id,
                training_plan_id,
                owner_id,
                session_date,
                sequence,
                sport,
                session_type,
                status,
                optional,
                completed_activity_id,
                document,
                created_at,
                updated_at
            from planned_sessions
            where training_plan_id = %s
              and owner_id = %s
            order by session_date asc, sequence asc
            """,
            (row[0], str(owner_id)),
        ).fetchall()

        link_context = [{'id': session_row[0]} for session_row in session_rows]
        _attach_session_activity_ids(conn, str(owner_id), link_context)
        activity_links_by_session = {item['id']: item for item in link_context if 'activity_ids' in item}
        components_by_session = {}
        if session_rows and conn.execute("SELECT to_regclass('planned_session_components')").fetchone()[0] is not None:
            for session_id, component_id, position, sport in conn.execute(
                'SELECT session_id, id, position, sport FROM planned_session_components WHERE owner_id=%s AND session_id = ANY(%s) ORDER BY session_id, position',
                (str(owner_id), [r[0] for r in session_rows]),
            ).fetchall():
                components_by_session.setdefault(session_id, []).append({'id': str(component_id), 'position': position, 'sport': sport})

    result = dict(metadata)

    result.update(
        {
            "id": row[0],
            "revision": row[11],
            "owner_id": row[1],
            "status": row[2],
            "start_date": row[3].isoformat(),
            "end_date": row[4].isoformat(),
            "objective": row[5],
            "mode": row[6],
            "source_sync_at": (
                row[7].isoformat()
                if row[7] is not None
                else None
            ),
            "created_at": row[9].isoformat(),
            "updated_at": row[10].isoformat(),
        }
    )

    sessions: list[dict[str, Any]] = []

    for session_row in session_rows:
        session_metadata = session_row[10] or {}

        if isinstance(session_metadata, str):
            session_metadata = json.loads(session_metadata)

        session = dict(session_metadata)

        session.update(
            {
                "id": session_row[0],
                "training_plan_id": session_row[1],
                "owner_id": session_row[2],
                "date": session_row[3].isoformat(),
                "sequence": session_row[4],
                "sport": session_row[5],
                "session_type": session_row[6],
                "status": session_row[7],
                "optional": session_row[8],
                "completed_activity_id": session_row[9],
                "created_at": session_row[11].isoformat(),
                "updated_at": session_row[12].isoformat(),
            }
        )

        if session_row[0] in components_by_session:
            session['components'] = components_by_session[session_row[0]]
        sessions.append(session)

        if session_row[0] in activity_links_by_session:
            links = activity_links_by_session[session_row[0]]
            session.update(activity_ids=links['activity_ids'], activity_sources=links['activity_sources'])

    result["sessions"] = sessions

    return result


def save_sync_postgres(document: dict[str, Any]) -> None:
    import psycopg
    from psycopg.types.json import Jsonb

    with psycopg.connect(DATABASE_URL) as conn:
        ensure_schema(conn)
        conn.execute(
            """
            insert into sync_state (key, document, updated_at)
            values (%s, %s, now())
            on conflict (key)
            do update set document = excluded.document, updated_at = excluded.updated_at
            """,
            ("latest", Jsonb(document)),
        )
        conn.execute(
            "insert into sync_history (document, received_at) values (%s, %s)",
            (Jsonb(document), document["received_at"]),
        )


def _connect_delay_notice_postgres():
    """Open a delay-notice DB connection with finite connect/query/lock waits."""
    import psycopg

    conn = psycopg.connect(
        DATABASE_URL,
        connect_timeout=DELAY_NOTICE_DB_CONNECT_TIMEOUT_SECONDS,
    )
    conn.execute(f"SET statement_timeout = '{DELAY_NOTICE_DB_STATEMENT_TIMEOUT_MS}ms'")
    conn.execute(f"SET lock_timeout = '{DELAY_NOTICE_DB_LOCK_TIMEOUT_MS}ms'")
    return conn


def load_sync_postgres(*, delay_notice_timeout: bool = False) -> dict[str, Any] | None:
    import psycopg

    if delay_notice_timeout:
        conn = _connect_delay_notice_postgres()
    else:
        conn = psycopg.connect(DATABASE_URL)
    with conn:
        ensure_schema(conn)
        row = conn.execute(
            "select document from sync_state where key = %s",
            ("latest",),
        ).fetchone()

    if not row:
        return None
    document = row[0]
    if isinstance(document, str):
        return json.loads(document)
    return document


def load_sync_history_postgres(limit: int) -> list[dict[str, Any]]:
    import psycopg

    with psycopg.connect(DATABASE_URL) as conn:
        ensure_schema(conn)
        rows = conn.execute(
            """
            select document
            from sync_history
            order by received_at desc
            limit %s
            """,
            (limit,),
        ).fetchall()

    history = []
    for row in rows:
        document = row[0]
        if isinstance(document, str):
            document = json.loads(document)
        history.append(document)
    return list(reversed(history))


def upsert_wellness_days_postgres(wellness: dict[str, Any], owner_id: str) -> None:
    import psycopg
    from psycopg.types.json import Jsonb

    with psycopg.connect(DATABASE_URL) as conn:
        conn.execute(WELLNESS_DAILY_DDL)
        garmin = wellness.get("garmin") if isinstance(wellness.get("garmin"), dict) else {}
        zepp = wellness.get("zepp") if isinstance(wellness.get("zepp"), dict) else {}
        history = wellness.get("history") if isinstance(wellness.get("history"), dict) else {}
        for day in sorted(set(garmin) | set(zepp) | set(history)):
            records: list[tuple[str, dict[str, Any]]] = []
            for source, days in (("garmin", garmin), ("zepp", zepp)):
                value = days.get(day)
                if isinstance(value, dict):
                    records.append((source, value))
            resolved = history.get(day)
            if isinstance(resolved, dict) and isinstance(resolved.get("effective"), dict):
                records.append(("effective", resolved["effective"]))
            for source, document in records:
                conn.execute(
                    """
                    insert into wellness_daily (owner_id, wellness_date, source, document, updated_at)
                    values (%s, %s, %s, %s, now())
                    on conflict (owner_id, wellness_date, source)
                    do update set document = excluded.document, updated_at = excluded.updated_at
                    """,
                    (owner_id, day, source, Jsonb(document)),
                )


def load_wellness_history_postgres(limit: int, owner_id: str) -> dict[str, Any]:
    import psycopg

    with psycopg.connect(DATABASE_URL) as conn:
        conn.execute(WELLNESS_DAILY_DDL)
        rows = conn.execute(
            """
            select wellness_date::text, source, document
            from wellness_daily
            where owner_id = %s
            order by wellness_date asc, source asc
            """,
            (owner_id,),
        ).fetchall()
    result: dict[str, Any] = {}
    for day, source, document in rows:
        if isinstance(document, str):
            document = json.loads(document)
        entry = result.setdefault(day, {"sources": {}})
        if source == "effective":
            entry["effective"] = document
        else:
            entry["sources"][source] = document
    dates = sorted(result)[-limit:]
    return {day: result[day] for day in dates}


def save_checkin_postgres(document: dict[str, Any]) -> None:
    import psycopg
    from psycopg.types.json import Jsonb

    with psycopg.connect(DATABASE_URL) as conn:
        ensure_schema(conn)
        conn.execute(
            "insert into coach_checkins (document, created_at) values (%s, %s)",
            (Jsonb(document), document["created_at"]),
        )


def load_checkins_postgres(limit: int) -> list[dict[str, Any]]:
    import psycopg

    with psycopg.connect(DATABASE_URL) as conn:
        ensure_schema(conn)
        rows = conn.execute(
            """
            select document
            from coach_checkins
            order by created_at desc
            limit %s
            """,
            (limit,),
        ).fetchall()

    checkins = []
    for row in rows:
        document = row[0]
        if isinstance(document, str):
            document = json.loads(document)
        checkins.append(document)
    return list(reversed(checkins))


def create_ai_job_postgres(document: dict[str, Any]) -> None:
    import psycopg
    from psycopg.types.json import Jsonb

    document["delivery_channel"] = "telegram"
    with psycopg.connect(DATABASE_URL) as conn:
        ensure_schema(conn)
        from .config import settings
        capture_context = settings.training_plan_activity_links_enabled and document.get('factual_scope') is None
        if not capture_context:
            row = conn.execute("select id from training_plans where owner_id = %s and status = 'active' for share",
                               (document['owner_id'],)).fetchone()
            plan = PostgresProposalRepository(conn).read_plan(row[0]) if row else None
            _bind_job_plan(document, plan)
        conn.execute(
            """
            insert into coach_ai_jobs (id, status, document, created_at, delivery_channel)
            values (%s, %s, %s, %s, 'telegram')
            """,
            (document["id"], document["status"], Jsonb(document), document["created_at"]),
        )
        if capture_context:
            from .training_plan_job_context import capture
            captured_at, plans = capture(conn, document['id'], document['owner_id'])
            active = next((plan for plan in plans if plan.get('status') == 'active'), None)
            _bind_job_plan(document, active)
            document['created_at'] = captured_at.isoformat()
            document['week_plan_context_version'] = 1
            conn.execute('UPDATE coach_ai_jobs SET document=%s, created_at=%s WHERE id=%s',
                         (Jsonb(document), captured_at, document['id']))


def claim_next_ai_job_postgres() -> dict[str, Any] | None:
    import psycopg
    from psycopg.types.json import Jsonb

    now = datetime.now(timezone.utc).isoformat()
    with psycopg.connect(DATABASE_URL) as conn:
        ensure_schema(conn)
        with conn.transaction():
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
                     and status in ('pending', 'running')
                     and expires_at <= now()"""
            )
            row = conn.execute(
                """
                select id, document, delivery_channel
                from coach_ai_jobs
                where (status = 'pending'
                   or (status = 'running' and updated_at < now() - interval '15 minutes'))
                  and (delivery_channel <> 'web' or expires_at > now())
                order by created_at asc
                limit 1
                for update skip locked
                """
            ).fetchone()
            if not row:
                return None
            job = row[1]
            if isinstance(job, str):
                job = json.loads(job)
            job["delivery_channel"] = row[2]
            job["status"] = "running"
            job["claimed_at"] = now
            conn.execute(
                """
                update coach_ai_jobs
                set status = %s, document = %s, updated_at = now()
                where id = %s
                """,
                ("running", Jsonb(job), row[0]),
            )
            return job


def claim_next_delay_notice_job(*, threshold_seconds: int) -> DelayNoticeClaim | None:
    """Atomically lease the oldest overdue, open PostgreSQL job for one notice attempt."""
    if isinstance(threshold_seconds, bool) or not isinstance(threshold_seconds, int) or threshold_seconds <= 0:
        raise ValueError("threshold_seconds must be a positive integer")
    if not DATABASE_URL:
        raise RuntimeError("delay notices require the PostgreSQL backend")

    claim_token = uuid.uuid4().hex
    with _connect_delay_notice_postgres() as conn:
        with conn.transaction():
            row = conn.execute(
                """
                with candidate as (
                    select id
                    from coach_ai_jobs
                    where status in ('pending', 'running')
                      and delivery_channel = 'telegram'
                      and created_at <= now() - (%s * interval '1 second')
                      and delay_notified_at is null
                      and coalesce(delay_notice_attempts, 0) < %s
                      and (
                          delay_notice_claimed_at is null
                          or delay_notice_claimed_at <= now() - (%s * interval '1 second')
                      )
                      and coalesce(document->>'source_kind', '') <> 'lab_test'
                      and nullif(btrim(document->>'chat_id'), '') is not null
                    order by created_at asc, id asc
                    for update skip locked
                    limit 1
                )
                update coach_ai_jobs as job
                set delay_notice_claimed_at = now(),
                    delay_notice_claim_token = %s,
                    delay_notice_attempts = coalesce(job.delay_notice_attempts, 0) + 1
                from candidate
                where job.id = candidate.id
                returning job.id,
                          job.document->>'chat_id',
                          coalesce(job.document->>'source_kind', 'text'),
                          job.created_at,
                          job.delay_notice_claimed_at,
                          job.delay_notice_claim_token,
                          job.document->>'factual_scope',
                          job.delivery_channel,
                          job.document->>'owner_id',
                          job.document->>'user_id'
                """,
                (
                    threshold_seconds,
                    DELAY_NOTICE_MAX_ATTEMPTS,
                    DELAY_NOTICE_LEASE_SECONDS,
                    claim_token,
                ),
            ).fetchone()

    if row is None:
        return None
    return {
        "job_id": row[0],
        "chat_id": row[1],
        "source_kind": row[2],
        "created_at": row[3],
        "claimed_at": row[4],
        "claim_token": row[5],
        "factual_scope": row[6],
        "delivery_channel": row[7],
        "owner_id": row[8],
        "user_id": row[9],
    }


def prepare_delay_notice_send(job_id: str, claim_token: str) -> DelayNoticeClaim | None:
    """Recheck ownership and job state immediately before sending to Telegram."""
    if not DATABASE_URL:
        raise RuntimeError("delay notices require the PostgreSQL backend")

    with _connect_delay_notice_postgres() as conn:
        row = conn.execute(
            """
            select id,
                   document->>'chat_id',
                   coalesce(document->>'source_kind', 'text'),
                   created_at,
                   delay_notice_claimed_at,
                   delay_notice_claim_token,
                   document->>'factual_scope',
                   delivery_channel,
                   document->>'owner_id',
                   document->>'user_id'
            from coach_ai_jobs
            where id = %s
              and delay_notice_claim_token = %s
              and status in ('pending', 'running')
              and delivery_channel = 'telegram'
              and delay_notified_at is null
              and coalesce(delay_notice_attempts, 0) between 1 and %s
              and delay_notice_claimed_at >= now() - ((%s - %s) * interval '1 second')
              and coalesce(document->>'source_kind', '') <> 'lab_test'
              and nullif(btrim(document->>'chat_id'), '') is not null
            """,
            (
                job_id,
                claim_token,
                DELAY_NOTICE_MAX_ATTEMPTS,
                DELAY_NOTICE_LEASE_SECONDS,
                DELAY_NOTICE_MIN_SEND_REMAINING_SECONDS,
            ),
        ).fetchone()

    if row is None:
        return None
    return {
        "job_id": row[0],
        "chat_id": row[1],
        "source_kind": row[2],
        "created_at": row[3],
        "claimed_at": row[4],
        "claim_token": row[5],
        "factual_scope": row[6],
        "delivery_channel": row[7],
        "owner_id": row[8],
        "user_id": row[9],
    }


def mark_delay_notice_sent(job_id: str, claim_token: str) -> bool:
    """Persist successful delivery only while this sender still owns an open job."""
    if not DATABASE_URL:
        raise RuntimeError("delay notices require the PostgreSQL backend")

    with _connect_delay_notice_postgres() as conn:
        row = conn.execute(
            """
            update coach_ai_jobs
            set delay_notified_at = now(),
                delay_notice_claimed_at = null,
                delay_notice_claim_token = null
            where id = %s
              and delay_notice_claim_token = %s
              and status in ('pending', 'running')
              and delay_notified_at is null
            returning id
            """,
            (job_id, claim_token),
        ).fetchone()
    return row is not None


def complete_ai_job_postgres(
    job_id: str,
    status: str,
    answer: str | None,
    error: str | None,
    transcript: str | None = None,
    response_mode: str | None = None,
    structured_output: dict[str, Any] | None = None,
    output_source: str | None = None,
) -> dict[str, Any] | None:
    if output_source == 'deterministic':
        validate_deterministic_output(structured_output, answer, status)
    import psycopg
    from psycopg.types.json import Jsonb

    now = datetime.now(timezone.utc).isoformat()

    with psycopg.connect(DATABASE_URL) as conn:
        ensure_schema(conn)

        row = conn.execute(
            """select document, delivery_channel, expires_at,
                      (delivery_channel = 'web' and
                       (expires_at is null or expires_at <= now())), status
               from coach_ai_jobs where id = %s for update""",
            (job_id,),
        ).fetchone()

        if not row:
            return None

        job = row[0]

        if isinstance(job, str):
            job = json.loads(job)
        job["delivery_channel"] = row[1]
        job["status"] = row[4]

        if row[1] == "web":
            if row[4] in {"completed", "failed", "expired"}:
                return job
            if row[3]:
                job.update(
                    {
                        "status": "expired",
                        "answer": None,
                        "error": None,
                        "structured_output": None,
                        "output_source": None,
                        "completed_at": None,
                    }
                )
                conn.execute(
                    """update coach_ai_jobs
                       set status = 'expired', document = %s, updated_at = now()
                       where id = %s""",
                    (Jsonb(job), job_id),
                )
                return job

        if output_source == 'ollama' and row[1] == "telegram":
            proposal = create_pending_change(structured_output, job, PostgresProposalRepository(conn))
            if proposal:
                if job.get('status') == 'completed' and job.get('pending_change'):
                    return {**job, '_completion_replayed': True}
                job['pending_change'] = proposal

        job.update(
            {
                "status": status,
                "completed_at": now,
                "answer": answer,
                "error": error,
                "structured_output": structured_output,
                "output_source": output_source,
            }
        )

        if transcript is not None:
            job["transcript"] = transcript

        if response_mode is not None:
            job["response_mode"] = response_mode

        conn.execute(
            """
            update coach_ai_jobs
            set status = %s,
                document = %s,
                updated_at = now()
            where id = %s
            """,
            (
                status,
                Jsonb(job),
                job_id,
            ),
        )

        return job


def save_profile_postgres(document: dict[str, Any]) -> None:
    save_state_postgres("athlete_profile", document)


def load_profile_postgres() -> dict[str, Any] | None:
    return load_state_postgres("athlete_profile")


def save_state_postgres(key: str, document: dict[str, Any]) -> None:
    import psycopg
    from psycopg.types.json import Jsonb

    with psycopg.connect(DATABASE_URL) as conn:
        ensure_schema(conn)
        conn.execute(
            """
            insert into sync_state (key, document, updated_at)
            values (%s, %s, now())
            on conflict (key)
            do update set document = excluded.document, updated_at = excluded.updated_at
            """,
            (key, Jsonb(document)),
        )


def load_state_postgres(key: str) -> dict[str, Any] | None:
    import psycopg

    with psycopg.connect(DATABASE_URL) as conn:
        ensure_schema(conn)
        row = conn.execute(
            "select document from sync_state where key = %s",
            (key,),
        ).fetchone()

    if not row:
        return None
    document = row[0]
    if isinstance(document, str):
        return json.loads(document)
    return document


def save_state(key: str, document: dict[str, Any]) -> None:
    if DATABASE_URL:
        save_state_postgres(key, document)
        return
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    path = DATA_DIR / f"{key}.json"
    path.write_text(json.dumps(document, indent=2, ensure_ascii=True) + "\n", encoding="utf-8")


def load_state(key: str) -> dict[str, Any] | None:
    if DATABASE_URL:
        return load_state_postgres(key)
    path = DATA_DIR / f"{key}.json"
    if not path.exists():
        return None
    document = json.loads(path.read_text(encoding="utf-8"))
    return document if isinstance(document, dict) and document else None


def ensure_schema(conn: Any) -> None:
    # The schema is installed atomically. Once P0.3 exists, avoid DDL altogether:
    # even CREATE INDEX IF NOT EXISTS takes locks that conflict with job updates.
    migrated = conn.execute("""select 1 from pg_attribute
        where attrelid = to_regclass('training_plans') and attname = 'revision'
        and not attisdropped and to_regclass('pending_changes') is not null""").fetchone()
    if migrated:
        return
    conn.execute('select pg_advisory_xact_lock(703003)')
    conn.execute(
        """
        create table if not exists sync_state (
            key text primary key,
            document jsonb not null,
            updated_at timestamptz not null default now()
        )
        """
    )
    conn.execute(
        """
        create table if not exists sync_history (
            id bigserial primary key,
            document jsonb not null,
            received_at timestamptz not null default now()
        )
        """
    )
    conn.execute(
        """
        create table if not exists coach_checkins (
            id bigserial primary key,
            document jsonb not null,
            created_at timestamptz not null default now()
        )
        """
    )
    conn.execute(
        """
        create table if not exists coach_ai_jobs (
            id text primary key,
            status text not null,
            document jsonb not null,
            created_at timestamptz not null default now(),
            updated_at timestamptz not null default now()
        )
        """
    )
    conn.execute(
        """
        create index if not exists coach_ai_jobs_status_created_idx
        on coach_ai_jobs (status, created_at)
        """
    )
    conn.execute(
        """
        create table if not exists training_plans (
            id text primary key,
            owner_id text not null,
            status text not null,
            start_date date not null,
            end_date date not null,
            objective text,
            mode text,
            source_sync_at timestamptz,
            document jsonb not null,
            created_at timestamptz not null default now(),
            updated_at timestamptz not null default now()
        )
        """
    )
    conn.execute(
        """
        create table if not exists planned_sessions (
            id text primary key,
            training_plan_id text not null
                references training_plans(id)
                on delete cascade,
            owner_id text not null,
            session_date date not null,
            sequence integer not null default 0,
            sport text not null,
            session_type text not null,
            status text not null default 'planned',
            optional boolean not null default false,
            completed_activity_id text,
            document jsonb not null,
            created_at timestamptz not null default now(),
            updated_at timestamptz not null default now()
        )
        """
    )
    conn.execute(
        """
        create index if not exists training_plans_owner_status_idx
        on training_plans (owner_id, status)
        """
    )
    conn.execute(
        """
        create index if not exists planned_sessions_owner_date_idx
        on planned_sessions (owner_id, session_date)
        """
    )
    conn.execute(
        """
        create index if not exists planned_sessions_plan_date_idx
        on planned_sessions (training_plan_id, session_date)
        """
    )
    conn.execute(
        """
        create unique index if not exists training_plans_one_active_per_owner_idx
        on training_plans (owner_id)
        where status = 'active'
        """
    )
    conn.execute(
        """
        create unique index if not exists planned_sessions_plan_date_sequence_idx
        on planned_sessions (training_plan_id, session_date, sequence)
        """
    )
    # Avoid upgrading concurrent read locks to ACCESS EXCLUSIVE on every request.
    # Only an actual migration needs DDL; advisory lock serializes that first run.
    has_revision = conn.execute("""select 1 from pg_attribute
        where attrelid = 'training_plans'::regclass and attname = 'revision' and not attisdropped""").fetchone()
    if not has_revision:
        conn.execute('alter table training_plans add column if not exists revision integer not null default 1 check (revision > 0)')
    conn.execute('''create table if not exists pending_changes (
        id text primary key,
        owner_id text not null,
        training_plan_id text not null references training_plans(id),
        base_plan_revision integer not null check (base_plan_revision > 0),
        source_job_id text not null unique references coach_ai_jobs(id),
        status text not null check (status in ('PENDING','INVALID','APPROVED','REJECTED','APPLIED','EXPIRED','SUPERSEDED')),
        document jsonb not null,
        created_at timestamptz not null default now()
    )''')



def load_queue_snapshot(chat_id: str, *, now: datetime) -> QueueSnapshot:
    from .queue_status import read_snapshot
    return read_snapshot(chat_id, now=now, database_url=DATABASE_URL, path=AI_JOBS_FILE)


def load_operational_documents() -> tuple[dict | None, dict | None]:
    """Operational view must never initialize schema through legacy loaders."""
    if DATABASE_URL:
        import psycopg
        try:
            with psycopg.connect(DATABASE_URL) as conn:
                conn.execute('SET TRANSACTION READ ONLY')
                rows = conn.execute('SELECT key, document FROM sync_state WHERE key IN (%s,%s)',
                                    ('latest', 'sync_request')).fetchall()
            values = dict(rows)
            return values.get('latest'), values.get('sync_request')
        except (psycopg.OperationalError, psycopg.errors.UndefinedTable, psycopg.errors.InsufficientPrivilege):
            return None, None
    def read(path):
        try:
            value = json.loads(path.read_text())
            return value if isinstance(value, dict) else None
        except (OSError, ValueError):
            return None
    return read(SYNC_FILE), read(SYNC_REQUEST_FILE)
