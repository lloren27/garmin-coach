from __future__ import annotations

import asyncio
import logging
import httpx
import os
import re
import threading
import hmac
import ipaddress
from pathlib import Path
from urllib.parse import unquote
from contextlib import asynccontextmanager
from .pending_changes import ProposalError, ProposalConflict
from .store import VALID_SYNC_MODES, prepare_proposal_context
from .ai_contracts import validate_deterministic_output
from fastapi import FastAPI, Header, HTTPException, Request, Depends, Response, Query
from fastapi.responses import FileResponse

from .coach import (
    build_ai_brief,
    build_week_plan,
    format_ai_help,
    format_ai_queued,
    format_adjust,
    format_bike,
    format_checkin_help,
    format_checkin_saved,
    format_fatigue,
    format_feedback,
    format_help,
    format_health,
    format_lab_test,
    format_lab_test_applied,
    format_lab_test_corrected,
    format_lab_test_correction_help,
    format_lab_test_discarded,
    format_lab_test_help,
    format_lab_test_queued,
    format_lab_tests,
    format_profile,
    format_profile_help,
    format_profile_saved,
    format_latest,
    format_load,
    format_malaga,
    format_next,
    format_running,
    format_sync_requested,
    format_syncinfo,
    format_status,
    format_today,
    format_trend,
    format_voice_queued,
    format_power,
    format_week,
    format_training_plan,
    format_zones,
    merge_profile,
    parse_lab_test_correction,
    parse_checkin,
    parse_profile,
)
from .coach_alias_adapter import adapt_coach_alias, parse_alias_routing_enabled
from .experience import (
    format_help as experience_help,
    format_registration_help,
    format_operational_status,
    format_factual_view,
)
from .delay_notices import (
    is_delay_notice_disabled,
    is_postgres_backend,
    missing_delay_notice_columns,
    parse_delay_notice_seconds,
    run_delay_notice_loop,
)
from .response_timing import format_late_delivery
from .store import load_queue_snapshot, load_operational_documents
from .queue_status import empty_snapshot
from datetime import date, datetime, timedelta, timezone
from zoneinfo import ZoneInfo
from .config import settings
from . import (
    activity_repository,
    telegram_links,
    web_chat,
    web_training_plans,
    web_training_plan_editor,
)
from .store import (
    claim_next_ai_job,
    complete_ai_job,
    complete_sync_request,
    create_ai_job,
    discard_lab_test,
    load_ai_job,
    load_checkins,
    load_lab_tests,
    load_pending_lab_test,
    load_profile,
    load_sync,
    load_sync_history,
    load_sync_request,
    load_strength_state,
    load_active_training_plan,
    load_week_plans_for_job,
    save_checkin,
    save_lab_test,
    save_profile,
    save_sync_request,
    save_sync,
    save_strength_state,
    save_training_plan,
    mark_lab_test_applied,
    update_lab_test,
)
from . import store
from . import web_auth
from . import activity_repository
from . import events_catalog
from . import goal_planner
from .planning import running as running_rules
from . import lab_tests as web_lab_tests
from . import web_profile
from .web_dashboard import MADRID, build_dashboard, week_bounds
from .web_activities import get_activity_detail, get_activity_month
from .strength import StrengthInputError, handle_strength_command
from .strength import owner_sessions as strength_owner_sessions
from .strength import record_web_session as record_web_strength_session
from .strength import set_session_feedback as set_strength_feedback


logger = logging.getLogger(__name__)


@asynccontextmanager
async def lifespan(_app: FastAPI):
    stop_event = threading.Event()
    wake_event = asyncio.Event()
    sweep_task = None
    raw_threshold = getattr(settings, "coach_delay_notice_seconds", None)
    raw_alias_switch = getattr(settings, "coach_alias_routing_enabled", None)
    if parse_alias_routing_enabled(raw_alias_switch) is None:
        logger.error("Invalid COACH_ALIAS_ROUTING_ENABLED; alias routing disabled")

    if is_delay_notice_disabled(raw_threshold):
        pass
    else:
        threshold = parse_delay_notice_seconds(raw_threshold)
        if threshold is None:
            logger.error("Invalid COACH_DELAY_NOTICE_SECONDS; delayed-notice sweep disabled")
        elif not getattr(settings, "telegram_bot_token", None):
            logger.error("Delayed-notice sweep disabled because Telegram token is unavailable")
        elif not is_postgres_backend(store.DATABASE_URL):
            logger.info("Delayed-notice sweep requires PostgreSQL; sweep disabled")
        else:
            try:
                missing = await asyncio.to_thread(missing_delay_notice_columns)
            except Exception:
                logger.exception("Could not verify delayed-notice schema; sweep disabled")
            else:
                if missing:
                    logger.error(
                        "Delayed-notice sweep disabled; missing PostgreSQL columns: %s",
                        ", ".join(missing),
                    )
                else:
                    sweep_task = asyncio.create_task(
                        run_delay_notice_loop(stop_event, wake_event),
                        name="delay-notice-sweep",
                    )

    try:
        yield
    finally:
        stop_event.set()
        wake_event.set()
        if sweep_task is not None:
            await sweep_task


app = FastAPI(title="Garmin Coach", lifespan=lifespan)

WEB_SESSION_COOKIE = "__Host-coach_session"
WEB_DIST = Path(os.getenv("WEB_DIST_DIR", str(Path(__file__).resolve().parents[2] / "web" / "dist")))
# Root-level files copied by Vite from apps/web/public (web app manifest and icons).
WEB_ROOT_FILES = {
    "manifest.webmanifest": ("application/manifest+json", "no-cache"),
    "favicon.svg": ("image/svg+xml", "public, max-age=86400"),
    "icon-192.png": ("image/png", "public, max-age=86400"),
    "icon-512.png": ("image/png", "public, max-age=86400"),
    "icon-maskable-512.png": ("image/png", "public, max-age=86400"),
    "apple-touch-icon.png": ("image/png", "public, max-age=86400"),
}


@app.middleware("http")
async def web_security_headers(request: Request, call_next):
    response = await call_next(request)
    if request.url.path.startswith("/api/web/"):
        response.headers["Content-Security-Policy"] = (
            "default-src 'none'; frame-ancestors 'none'; base-uri 'none'; form-action 'self'"
        )
        response.headers["X-Content-Type-Options"] = "nosniff"
        response.headers["Cache-Control"] = "no-store"
    return response


def _web_available() -> None:
    if not getattr(settings, "web_enabled", False):
        raise HTTPException(status_code=404, detail="Not found")
    if not web_auth.DATABASE_URL or not getattr(settings, "web_public_origin", None):
        raise HTTPException(status_code=503, detail="Web is not configured")


def _require_web_origin(request: Request) -> None:
    if request.headers.get("origin") != settings.web_public_origin:
        raise HTTPException(status_code=403, detail="Invalid origin")


def _web_client_ip(request: Request) -> str:
    peer = request.client.host if request.client else "unknown"
    trusted = {value.strip() for value in getattr(settings, "web_trusted_proxy_ips", "").split(",") if value.strip()}
    forwarded = request.headers.get("x-forwarded-for")
    if peer in trusted and forwarded:
        # The proxy appends the nearest client address at the right-hand end.
        candidate = forwarded.split(",")[-1].strip()
        try:
            return str(ipaddress.ip_address(candidate))
        except ValueError:
            pass
    return peer


async def require_web_account(request: Request) -> dict:
    _web_available()
    token = request.cookies.get(WEB_SESSION_COOKIE)
    account = await asyncio.to_thread(web_auth.read_web_session, token)
    if account is None:
        raise HTTPException(status_code=401, detail="Authentication required")
    if request.method not in {"GET", "HEAD", "OPTIONS"}:
        _require_web_origin(request)
        csrf = request.headers.get("x-csrf-token", "")
        if not hmac.compare_digest(csrf, account["csrf_token"]):
            raise HTTPException(status_code=403, detail="Invalid CSRF token")
    return account


@app.post("/api/web/session")
async def create_web_session(request: Request, response: Response, payload: dict) -> dict:
    _web_available()
    _require_web_origin(request)
    email, password = payload.get("email"), payload.get("password")
    if not isinstance(email, str) or not isinstance(password, str) or len(email) > 254 or len(password) > 1024:
        raise HTTPException(status_code=400, detail="Invalid login request")
    try:
        account = await asyncio.to_thread(
            web_auth.authenticate_web_account, email, password, _web_client_ip(request)
        )
    except web_auth.LoginDelayed:
        raise HTTPException(status_code=429, detail="Try again shortly", headers={"Retry-After": "1"})
    except web_auth.InvalidCredentials:
        raise HTTPException(status_code=401, detail="Invalid credentials")
    response.set_cookie(
        WEB_SESSION_COOKIE, account["token"], max_age=30 * 24 * 3600,
        secure=True, httponly=True, samesite="lax", path="/",
    )
    return {**{key: account[key] for key in ("account_id", "owner_id", "email", "csrf_token")},
            "wellness_enabled": getattr(settings, "web_wellness_enabled", False),
            "goals_enabled": getattr(settings, "goals_enabled", False)}


@app.get("/api/web/me")
async def web_me(account: dict = Depends(require_web_account)) -> dict:
    return {**account, "wellness_enabled": getattr(settings, "web_wellness_enabled", False),
            "goals_enabled": getattr(settings, "goals_enabled", False)}


@app.delete("/api/web/session", status_code=204)
async def delete_web_session(request: Request, response: Response, account: dict = Depends(require_web_account)) -> None:
    await asyncio.to_thread(web_auth.revoke_web_session, request.cookies[WEB_SESSION_COOKIE])
    response.delete_cookie(WEB_SESSION_COOKIE, path="/", secure=True, httponly=True, samesite="lax")


@app.get("/api/web/dashboard")
async def web_dashboard(week: str | None = None, account: dict = Depends(require_web_account)) -> dict:
    if not settings.web_sync_owner_id:
        raise HTTPException(status_code=503, detail="Dashboard owner is not configured")
    if account["owner_id"] != settings.web_sync_owner_id:
        raise HTTPException(status_code=404, detail="Not found")
    now = datetime.now(MADRID)
    try:
        start, end_exclusive = week_bounds(week, now)
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    try:
        # Four extra weeks feed the "load vs your recent weeks" comparison.
        activities = await asyncio.to_thread(
            activity_repository.read_activity_range, account["owner_id"],
            start - timedelta(days=28), end_exclusive,
        )
        sync_metadata = await asyncio.to_thread(load_sync)
    except Exception:
        logger.exception("Could not load persisted dashboard data")
        raise HTTPException(status_code=503, detail="Dashboard data is unavailable")
    reference = min(end_exclusive - timedelta(days=1), now.date())
    try:
        wellness_days = await asyncio.to_thread(
            store.load_wellness_range, account["owner_id"],
            (reference - timedelta(days=17)).isoformat(), reference.isoformat(),
        )
    except Exception:
        # Form is optional on the dashboard; never fail the week because of it.
        logger.exception("Could not load wellness for the dashboard form card")
        wellness_days = {}
    return await asyncio.to_thread(build_dashboard, activities, sync_metadata, week, now, wellness_days)


WELLNESS_METRICS = (
    "sleep", "resting_hr", "steps", "stress", "atl", "ctl", "tsb",
    "trimp", "sport_load", "recovery_factor", "vo2max",
)


def _wellness_for_date(effective: dict | None, requested_date: str) -> dict:
    if not isinstance(effective, dict) or effective.get("date") != requested_date:
        return {"date": requested_date}
    return {
        "date": requested_date,
        **{
            key: effective[key]
            for key in WELLNESS_METRICS
            if isinstance(effective.get(key), dict)
            and effective[key].get("source") in {"zepp", "garmin"}
        },
    }


def _load_web_wellness(owner_id: str, requested_date: str) -> dict:
    return _wellness_for_date(store.load_wellness_day(owner_id, requested_date), requested_date)


@app.get("/api/web/wellness")
async def web_wellness(
    request: Request,
    wellness_date: date | None = Query(default=None, alias="date"),
    account: dict = Depends(require_web_account),
) -> dict:
    if not getattr(settings, "web_wellness_enabled", False):
        raise HTTPException(status_code=404, detail="Not found")
    if set(request.query_params) - {"date"}:
        raise HTTPException(status_code=422, detail="Invalid wellness query")
    owner_id = getattr(settings, "web_sync_owner_id", None)
    if not owner_id:
        raise HTTPException(status_code=503, detail="Wellness owner is not configured")
    if account.get("owner_id") != owner_id:
        raise HTTPException(status_code=404, detail="Not found")

    today = datetime.now(MADRID).date()
    selected_date = wellness_date or today
    if selected_date > today:
        raise HTTPException(status_code=422, detail="Wellness date cannot be in the future")
    try:
        return await asyncio.to_thread(_load_web_wellness, owner_id, selected_date.isoformat())
    except Exception:
        logger.exception("Could not load persisted wellness data")
        raise HTTPException(status_code=503, detail="Wellness data is unavailable")


def _profile_owner(account: dict) -> str:
    # The athlete profile is still a single document (shared with Telegram /perfil and the coach),
    # so only the account that owns the synced data may read or change it.
    owner_id = getattr(settings, "web_sync_owner_id", None)
    if not owner_id:
        raise HTTPException(status_code=503, detail="Profile owner is not configured")
    if account.get("owner_id") != owner_id:
        raise HTTPException(status_code=404, detail="Not found")
    return owner_id


def _profile_view(account: dict) -> dict:
    return web_profile.build_view(load_profile(), load_sync(), load_lab_tests(100), account)


@app.get("/api/web/profile")
async def web_get_profile(account: dict = Depends(require_web_account)) -> dict:
    _profile_owner(account)
    try:
        return await asyncio.to_thread(_profile_view, account)
    except Exception:
        logger.exception("Could not load the athlete profile")
        raise HTTPException(status_code=503, detail="Profile is unavailable")


@app.patch("/api/web/profile")
async def web_update_profile(payload: dict, account: dict = Depends(require_web_account)) -> dict:
    owner_id = _profile_owner(account)
    try:
        update = web_profile.validate_update(payload)
    except web_profile.ProfileInputError as exc:
        raise HTTPException(status_code=422, detail=str(exc))

    def save() -> dict:
        save_profile(web_profile.apply_update(load_profile(), update, owner_id))
        return _profile_view(account)

    return await asyncio.to_thread(save)


@app.post("/api/web/profile/lab-tests")
async def web_upload_lab_test(request: Request, account: dict = Depends(require_web_account)) -> dict:
    """Upload an effort test (PDF or DOCX) as the raw request body; it is parsed and then dropped."""
    _profile_owner(account)
    declared = request.headers.get("content-length")
    if declared and declared.isdigit() and int(declared) > web_lab_tests.MAX_UPLOAD_BYTES:
        raise HTTPException(status_code=413, detail="File is too large")
    data = bytearray()
    async for chunk in request.stream():
        data.extend(chunk)
        if len(data) > web_lab_tests.MAX_UPLOAD_BYTES:
            raise HTTPException(status_code=413, detail="File is too large")
    if not data:
        raise HTTPException(status_code=422, detail="Empty file")
    filename = unquote(request.headers.get("x-file-name", ""))[:160] or "prueba_esfuerzo"
    if not filename.lower().endswith((".pdf", ".docx")):
        raise HTTPException(status_code=422, detail="Only PDF or DOCX files are supported")

    def parse_and_save() -> dict:
        try:
            result = web_lab_tests.parse_lab_test_bytes(bytes(data), filename)
        except ValueError as exc:
            raise HTTPException(status_code=422, detail=str(exc))
        except Exception:
            logger.exception("Could not read uploaded effort test")
            raise HTTPException(status_code=422, detail="Could not read the document")
        result["source"] = {"name": filename, "mime_type": request.headers.get("content-type"),
                            "origin": "web", "size": len(data)}
        return {"lab_test": web_profile.lab_test_view(save_lab_test(result))}

    return await asyncio.to_thread(parse_and_save)


def _find_lab_test(test_id: str) -> dict:
    for item in load_lab_tests(100):
        if str(item.get("id")) == test_id:
            return item
    raise HTTPException(status_code=404, detail="Not found")


@app.post("/api/web/profile/lab-tests/{test_id}/apply")
async def web_apply_lab_test(test_id: str, payload: dict | None = None,
                             account: dict = Depends(require_web_account)) -> dict:
    """Copy the test's values (optionally corrected by the user) into the profile."""
    owner_id = _profile_owner(account)

    def apply() -> dict:
        lab_test = _find_lab_test(test_id)
        if lab_test.get("status") == "discarded":
            raise HTTPException(status_code=409, detail="The test was discarded")
        try:
            update = web_profile.lab_test_update(lab_test, (payload or {}).get("values"))
        except web_profile.ProfileInputError as exc:
            raise HTTPException(status_code=422, detail=str(exc))
        profile = web_profile.apply_update(load_profile(), update, owner_id)
        profile["lab_test_id"] = lab_test.get("id")
        save_profile(profile)
        mark_lab_test_applied(str(lab_test.get("id")))
        return _profile_view(account)

    return await asyncio.to_thread(apply)


@app.post("/api/web/profile/lab-tests/{test_id}/discard")
async def web_discard_lab_test(test_id: str, account: dict = Depends(require_web_account)) -> dict:
    _profile_owner(account)

    def discard() -> dict:
        _find_lab_test(test_id)
        discard_lab_test(test_id)
        return _profile_view(account)

    return await asyncio.to_thread(discard)


@app.get("/api/web/training-plan")
async def web_training_plan(
    request: Request,
    account: dict = Depends(require_web_account),
) -> dict:
    if "owner_id" in request.query_params:
        raise HTTPException(status_code=422, detail="Invalid training plan query")
    initial_owner = getattr(settings, "web_sync_owner_id", None)
    if not initial_owner:
        raise HTTPException(status_code=503, detail="Training plan owner is not configured")
    if account.get("owner_id") != initial_owner:
        raise HTTPException(status_code=404, detail="Not found")
    try:
        result = await asyncio.to_thread(web_training_plans.get_web_training_plan, account["owner_id"])
        enabled = settings.training_plan_activity_links_enabled
        if enabled and result["plan"] is not None:
            result = await asyncio.to_thread(web_training_plan_editor.detail, account["owner_id"], result["plan"]["id"])
        return {**result, "capabilities": _training_plan_capabilities()}
    except Exception:
        logger.exception("Could not load persisted training plan")
        raise HTTPException(status_code=503, detail="Training plan is unavailable")


def _training_plan_owner(request: Request, account: dict) -> str:
    if "owner_id" in request.query_params:
        raise HTTPException(status_code=422, detail="Invalid training plan query")
    if not settings.web_sync_owner_id:
        raise HTTPException(status_code=503, detail="Training plan owner is not configured")
    if account.get("owner_id") != settings.web_sync_owner_id:
        raise HTTPException(status_code=404, detail="Not found")
    if not settings.training_plan_activity_links_enabled:
        raise HTTPException(status_code=404, detail="Not found")
    return account["owner_id"]


def _training_plan_capabilities() -> dict[str, bool]:
    reads_enabled = settings.training_plan_activity_links_enabled
    capabilities = {
        "activity_links": reads_enabled,
        "activity_writes": reads_enabled and settings.training_plan_activity_writes_enabled,
    }
    if reads_enabled and settings.training_plan_components_enabled:
        capabilities["components"] = True
    return capabilities


def _training_plan_write_owner(request: Request, account: dict) -> str:
    owner = _training_plan_owner(request, account)
    if not settings.training_plan_activity_writes_enabled:
        raise HTTPException(status_code=403, detail="Training plan activity writes are disabled")
    return owner


async def _training_plan_call(fn, *args):
    try:
        return await asyncio.to_thread(fn, *args)
    except web_training_plan_editor.NotFound:
        raise HTTPException(status_code=404, detail="Not found")
    except web_training_plan_editor.MultiComponentDisabled:
        raise HTTPException(status_code=409, detail="Multiple components require Stage 2b")
    except web_training_plan_editor.Conflict:
        raise HTTPException(status_code=409, detail="Training plan conflict")
    except web_training_plan_editor.Invalid:
        raise HTTPException(status_code=422, detail="Invalid training plan operation")
    except web_training_plan_editor.WritesDisabled:
        raise HTTPException(status_code=403, detail="Training plan activity writes are disabled")
    except Exception:
        logger.exception("Training plan operation failed")
        raise HTTPException(status_code=503, detail="Training plan is unavailable")


@app.get("/api/web/training-plan/history")
async def web_plan_history(request: Request, account: dict = Depends(require_web_account)):
    owner = _training_plan_owner(request, account)
    return await _training_plan_call(web_training_plan_editor.history, owner)


@app.get("/api/web/training-plan/{plan_id}")
async def web_plan_detail(plan_id: str, request: Request, account: dict = Depends(require_web_account)):
    owner = _training_plan_owner(request, account)
    result = await _training_plan_call(web_training_plan_editor.detail, owner, plan_id)
    return {**result, "capabilities": _training_plan_capabilities()}


@app.get("/api/web/training-plan/{plan_id}/sessions/{session_id}/activity-suggestions")
async def web_plan_suggestions(plan_id: str, session_id: str, request: Request, component_id: str | None = None, include_other_sports: bool = False, account: dict = Depends(require_web_account)):
    owner = _training_plan_owner(request, account)
    return await _training_plan_call(web_training_plan_editor.suggestions, owner, plan_id, session_id, component_id, include_other_sports)


async def _web_plan_mutate(request, account, plan_id, session_id, payload, action, field):
    owner = _training_plan_write_owner(request, account)
    expected_keys = {"expected_revision"} | ({field} if field else set())
    optional = {"component_id", "confirm_substitution"} if action == "linked" else set()
    if not isinstance(payload, dict) or not expected_keys.issubset(payload) or set(payload) - expected_keys - optional:
        raise HTTPException(status_code=422, detail="Invalid training plan operation")
    value = payload[field] if field else request.path_params["activity_id"]
    args = (owner, account["account_id"], plan_id, session_id, payload["expected_revision"], action, value)
    if optional and set(payload) & optional:
        args += (payload.get("component_id"), payload.get("confirm_substitution", False))
    return await _training_plan_call(web_training_plan_editor.mutate, *args)


@app.post("/api/web/training-plan/{plan_id}/sessions/{session_id}/components")
async def web_plan_component_add(plan_id: str, session_id: str, request: Request, payload: dict, account: dict = Depends(require_web_account)):
    owner = _training_plan_write_owner(request, account)
    if not isinstance(payload, dict) or not {"expected_revision", "sport"}.issubset(payload) or set(payload) - {"expected_revision", "sport", "before_component_id"}:
        raise HTTPException(status_code=422, detail="Invalid training plan operation")
    return await _training_plan_call(web_training_plan_editor.mutate_component, owner, account["account_id"], plan_id, session_id, payload["expected_revision"], "add", payload["sport"], None, payload.get("before_component_id"))


@app.delete("/api/web/training-plan/{plan_id}/sessions/{session_id}/components/{component_id}")
async def web_plan_component_remove(plan_id: str, session_id: str, component_id: str, request: Request, payload: dict, account: dict = Depends(require_web_account)):
    owner = _training_plan_write_owner(request, account)
    if not isinstance(payload, dict) or set(payload) != {"expected_revision"}:
        raise HTTPException(status_code=422, detail="Invalid training plan operation")
    return await _training_plan_call(web_training_plan_editor.mutate_component, owner, account["account_id"], plan_id, session_id, payload["expected_revision"], "remove", None, component_id)


@app.patch("/api/web/training-plan/{plan_id}/sessions/{session_id}/environment")
async def web_plan_environment(plan_id: str, session_id: str, request: Request, payload: dict, account: dict = Depends(require_web_account)):
    """Indoor (rodillo) or outdoor (exterior) version of a cycling session; both are valid for the plan."""
    owner = _training_plan_owner(request, account)
    if not isinstance(payload, dict) or set(payload) != {"expected_revision", "environment"}:
        raise HTTPException(status_code=422, detail="Invalid training plan operation")
    return await _training_plan_call(web_training_plan_editor.set_environment, owner, account["account_id"], plan_id,
                                     session_id, payload["expected_revision"], payload["environment"])


@app.get("/api/web/training-plan/{plan_id}/sessions/{session_id}/workout.{fmt}")
async def web_plan_workout_file(plan_id: str, session_id: str, fmt: str, request: Request, environment: str | None = None,
                                account: dict = Depends(require_web_account)):
    """Structured workout file (ZWO, FIT or MRC) for Zwift, MyWhoosh, Garmin, intervals.icu and similar."""
    owner = _training_plan_owner(request, account)
    content, name, media_type = await _training_plan_call(web_training_plan_editor.workout_file, owner, plan_id,
                                                          session_id, fmt, environment)
    return Response(content=content, media_type=media_type,
                    headers={"Content-Disposition": f'attachment; filename="{name}"', "Cache-Control": "no-store"})


@app.post("/api/web/training-plan/{plan_id}/sessions/{session_id}/activities")
async def web_plan_link(plan_id: str, session_id: str, request: Request, payload: dict, account: dict = Depends(require_web_account)):
    return await _web_plan_mutate(request, account, plan_id, session_id, payload, "linked", "activity_id")


@app.delete("/api/web/training-plan/{plan_id}/sessions/{session_id}/activities/{activity_id}")
async def web_plan_unlink(plan_id: str, session_id: str, activity_id: str, request: Request, payload: dict, account: dict = Depends(require_web_account)):
    return await _web_plan_mutate(request, account, plan_id, session_id, payload, "unlinked", None)


@app.patch("/api/web/training-plan/{plan_id}/sessions/{session_id}/result")
async def web_plan_result(plan_id: str, session_id: str, request: Request, payload: dict, account: dict = Depends(require_web_account)):
    return await _web_plan_mutate(request, account, plan_id, session_id, payload, "result_changed", "status")


@app.get("/api/web/activities")
async def web_activities(
    request: Request, month: str, sport: str | None = None,
    limit: int = Query(default=50, ge=1, le=100), offset: int = Query(default=0, ge=0),
    account: dict = Depends(require_web_account),
) -> dict:
    if "owner_id" in request.query_params:
        raise HTTPException(status_code=422, detail="Invalid activity query")
    try:
        return await asyncio.to_thread(
            get_activity_month, account["owner_id"], month, sport, limit, offset,
        )
    except ValueError as exc:
        raise HTTPException(status_code=422, detail="Invalid activity query") from exc
    except Exception:
        logger.exception("Could not load persisted activity month")
        raise HTTPException(status_code=503, detail="Activity data is unavailable")


@app.get("/api/web/activities/{activity_id}")
async def web_activity_detail(
    activity_id: str, request: Request, account: dict = Depends(require_web_account),
) -> dict:
    if "owner_id" in request.query_params:
        raise HTTPException(status_code=422, detail="Invalid activity query")
    try:
        activity = await asyncio.to_thread(get_activity_detail, account["owner_id"], activity_id)
    except ValueError as exc:
        raise HTTPException(status_code=422, detail="Invalid activity id") from exc
    except Exception:
        logger.exception("Could not load persisted activity detail")
        raise HTTPException(status_code=503, detail="Activity data is unavailable")
    if activity is None:
        raise HTTPException(status_code=404, detail="Not found")
    return activity


def _web_chat_owner(account: dict) -> str:
    owner_id = account.get("owner_id")
    initial_owner = getattr(settings, "web_sync_owner_id", None)
    if not owner_id or not initial_owner or owner_id != initial_owner:
        raise HTTPException(status_code=404, detail="Not found")
    return owner_id


@app.post("/api/web/chat/jobs")
async def create_web_chat_job(
    payload: dict,
    response: Response,
    idempotency_key: str | None = Header(default=None, alias="Idempotency-Key"),
    account: dict = Depends(require_web_account),
) -> dict:
    owner_id = _web_chat_owner(account)
    if "owner_id" in payload or not isinstance(payload.get("text"), str):
        raise HTTPException(status_code=422, detail="Invalid chat request")
    if not idempotency_key:
        raise HTTPException(status_code=400, detail="Idempotency-Key is required")
    try:
        job, created = await asyncio.to_thread(
            web_chat.enqueue_job,
            account_id=account["account_id"],
            owner_id=owner_id,
            text=payload["text"],
            idempotency_key=idempotency_key,
        )
    except web_chat.QueueFull as exc:
        raise HTTPException(status_code=429, detail="Chat queue is full") from exc
    except web_chat.IdempotencyConflict as exc:
        raise HTTPException(status_code=409, detail="Idempotency key conflict") from exc
    except web_chat.WebChatError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    except Exception:
        logger.exception("Could not enqueue web chat job")
        raise HTTPException(status_code=503, detail="Chat queue is unavailable")
    response.status_code = 202 if created else 200
    return job


@app.get("/api/web/chat/jobs")
async def list_web_chat_jobs(
    request: Request,
    since: str | None = None,
    account: dict = Depends(require_web_account),
) -> dict:
    if "owner_id" in request.query_params:
        raise HTTPException(status_code=422, detail="Invalid chat query")
    owner_id = _web_chat_owner(account)
    try:
        since_at = web_chat.parse_since(since)
        jobs = await asyncio.to_thread(
            web_chat.list_jobs,
            account_id=account["account_id"],
            owner_id=owner_id,
            since=since_at,
        )
    except web_chat.WebChatError as exc:
        raise HTTPException(status_code=422, detail="Invalid chat query") from exc
    except Exception:
        logger.exception("Could not list web chat jobs")
        raise HTTPException(status_code=503, detail="Chat history is unavailable")
    next_since = max((job["updated_at"] for job in jobs), default=since)
    return {"jobs": jobs, "since": next_since}


@app.get("/api/web/chat/jobs/{job_id}/factual")
async def web_chat_factual_read(
    job_id: str, account: dict = Depends(require_web_account)
) -> dict:
    owner_id = _web_chat_owner(account)
    try:
        sync = await asyncio.to_thread(load_sync)
        factual = await asyncio.to_thread(
            web_chat.factual_read,
            account_id=account["account_id"],
            owner_id=owner_id,
            job_id=job_id,
            sync=sync,
        )
    except web_chat.FactualNotReady as exc:
        raise HTTPException(status_code=425, detail="Factual view is not available yet") from exc
    except web_chat.FactualUnavailable as exc:
        raise HTTPException(status_code=409, detail="Factual view is unavailable") from exc
    except Exception:
        logger.exception("Could not load web chat factual view")
        raise HTTPException(status_code=503, detail="Factual view is unavailable")
    if factual is None:
        raise HTTPException(status_code=404, detail="Not found")
    return factual


@app.get("/api/web/chat/jobs/{job_id}")
async def get_web_chat_job(
    job_id: str, account: dict = Depends(require_web_account)
) -> dict:
    owner_id = _web_chat_owner(account)
    try:
        job = await asyncio.to_thread(
            web_chat.get_job,
            account_id=account["account_id"],
            owner_id=owner_id,
            job_id=job_id,
        )
    except Exception:
        logger.exception("Could not load web chat job")
        raise HTTPException(status_code=503, detail="Chat job is unavailable")
    if job is None:
        raise HTTPException(status_code=404, detail="Not found")
    return job


@app.get("/health")
def health() -> dict[str, str]:
    return {"status": "ok"}


@app.get('/version')
def version() -> dict:
    commit = os.getenv('RAILWAY_GIT_COMMIT_SHA', '')
    return {'commit': commit.lower() if re.fullmatch(r'[0-9a-fA-F]{40}', commit) else None}


@app.post("/sync")
async def sync(payload: dict, x_sync_secret: str | None = Header(default=None)) -> dict:
    require_sync_secret(x_sync_secret)
    document = save_sync(payload)
    request_state = load_sync_request()
    if request_state and request_state.get("status") == "pending":
        complete_sync_request(status="completed")
    return {"ok": True, "received_at": document["received_at"]}


@app.post("/sync/request")
async def request_sync(payload: dict | None = None, x_sync_secret: str | None = Header(default=None)) -> dict:
    require_sync_secret(x_sync_secret)
    payload = payload or {}
    mode = payload.get("mode", "full")
    if not isinstance(mode, str) or mode not in VALID_SYNC_MODES:
        raise HTTPException(status_code=400, detail="Invalid sync mode")
    document = save_sync_request(str(payload.get("requested_by")) if payload.get("requested_by") else None, mode=mode)
    return {"ok": True, "request": document}


@app.get("/sync/request")
def sync_request(x_sync_secret: str | None = Header(default=None)) -> dict:
    require_sync_secret(x_sync_secret)
    document = load_sync_request()
    return {"request": document, "pending": bool(document and document.get("status") == "pending")}


@app.post("/sync/request/complete")
async def sync_request_complete(payload: dict | None = None, x_sync_secret: str | None = Header(default=None)) -> dict:
    require_sync_secret(x_sync_secret)
    payload = payload or {}
    status = str(payload.get("status") or "completed")
    if status not in {"completed", "failed"}:
        raise HTTPException(status_code=400, detail="Invalid status")
    error = str(payload.get("error"))[:500] if payload.get("error") else None
    document = complete_sync_request(status=status, error=error)
    return {"ok": True, "request": document}


@app.get("/status")
def status(x_sync_secret: str | None = Header(default=None)) -> dict:
    require_sync_secret(x_sync_secret)
    return {"sync": load_sync()}


@app.get("/history")
def history(x_sync_secret: str | None = Header(default=None), limit: int = 10) -> dict:
    require_sync_secret(x_sync_secret)
    return {"history": load_sync_history(min(max(limit, 1), 50))}


@app.get("/checkins")
def checkins(x_sync_secret: str | None = Header(default=None), limit: int = 10) -> dict:
    require_sync_secret(x_sync_secret)
    return {"checkins": load_checkins(min(max(limit, 1), 50))}


@app.get("/profile")
def profile(x_sync_secret: str | None = Header(default=None)) -> dict:
    require_sync_secret(x_sync_secret)
    return {"profile": load_profile()}


@app.post("/lab-tests")
async def lab_tests_endpoint(payload: dict | None = None, x_sync_secret: str | None = Header(default=None)) -> dict:
    require_sync_secret(x_sync_secret)
    document = save_lab_test(payload or {})
    return {"ok": True, "lab_test": document, "message": format_lab_test(document)}


COACH_WELLNESS_DAYS = 60


def _effective_wellness_days(owner_id: str | None, limit: int = COACH_WELLNESS_DAYS) -> dict[str, dict]:
    """Persisted daily wellness (effective view only) for personal baselines."""
    if not owner_id:
        return {}
    try:
        days = store.load_wellness_history(limit, owner_id)
    except Exception:
        logger.exception("Could not load persisted wellness history")
        return {}
    return {
        day: entry["effective"] for day, entry in (days or {}).items()
        if isinstance(entry, dict) and isinstance(entry.get("effective"), dict)
    }


@app.get("/wellness/history")
def wellness_history(x_sync_secret: str | None = Header(default=None), limit: int = COACH_WELLNESS_DAYS) -> dict:
    require_sync_secret(x_sync_secret)
    owner_id = getattr(settings, "web_sync_owner_id", None) or settings.telegram_allowed_user_id
    return {"wellness_days": _effective_wellness_days(owner_id, min(max(limit, 1), 120))}


def _goals_available() -> None:
    if not getattr(settings, "goals_enabled", False):
        raise HTTPException(status_code=404, detail="Not found")


def _goal_call(func, *args, **kwargs):
    try:
        return func(*args, **kwargs)
    except events_catalog.EventValidationError as exc:
        raise HTTPException(status_code=422, detail=str(exc))
    except events_catalog.GoalNotFound:
        raise HTTPException(status_code=404, detail="Not found")
    except events_catalog.psycopg.errors.InvalidTextRepresentation:
        raise HTTPException(status_code=404, detail="Not found")


def _optional_date(value: str | None, field: str) -> date | None:
    if not value:
        return None
    try:
        return date.fromisoformat(value)
    except ValueError:
        raise HTTPException(status_code=422, detail=f"{field} must be YYYY-MM-DD")


@app.get("/api/web/events")
async def web_search_events(
    q: str = Query(default="", max_length=120), sport: str | None = None,
    date_from: str | None = Query(default=None, alias="from"), date_to: str | None = Query(default=None, alias="to"),
    country: str | None = Query(default=None, max_length=2), account: dict = Depends(require_web_account),
) -> dict:
    _goals_available()
    events = await asyncio.to_thread(
        _goal_call, events_catalog.search_events, account["owner_id"], q=q, sport=sport,
        date_from=_optional_date(date_from, "from"), date_to=_optional_date(date_to, "to"), country=country,
    )
    return {"events": events}


@app.post("/api/web/events")
async def web_create_event(payload: dict, force: bool = False, account: dict = Depends(require_web_account)) -> dict:
    _goals_available()
    return await asyncio.to_thread(_goal_call, events_catalog.create_event, account["owner_id"], payload, force=force)


@app.patch("/api/web/events/{event_id}")
async def web_update_event(event_id: str, payload: dict, account: dict = Depends(require_web_account)) -> dict:
    _goals_available()
    return await asyncio.to_thread(_goal_call, events_catalog.update_event, account["owner_id"], event_id, payload)


@app.get("/api/web/goals")
async def web_list_goals(include_past: bool = False, account: dict = Depends(require_web_account)) -> dict:
    _goals_available()
    goals = await asyncio.to_thread(_goal_call, events_catalog.list_goals, account["owner_id"], include_past=include_past)
    return {"goals": goals}


@app.post("/api/web/goals")
async def web_create_goal(payload: dict, account: dict = Depends(require_web_account)) -> dict:
    _goals_available()
    return await asyncio.to_thread(_goal_call, events_catalog.create_goal, account["owner_id"], payload)


@app.patch("/api/web/goals/{goal_id}")
async def web_update_goal(goal_id: str, payload: dict, account: dict = Depends(require_web_account)) -> dict:
    _goals_available()
    return await asyncio.to_thread(_goal_call, events_catalog.update_goal, account["owner_id"], goal_id, payload)


HISTORY_FIELDS = ("duration_s", "avg_power", "normalized_power", "best_20min_power", "rolling_ftp",
                  "elevation_gain_m", "training_load", "km", "avg_hr", "pace", "name", "is_race", "race", "laps")


def _recent_activities(owner_id: str, today: date, days: int = 90) -> list[dict] | None:
    """The last ``days`` of activities (90 days, the FTP evidence window), with the fields the goal planner needs; None if unreadable."""
    try:
        rows = activity_repository.read_activity_range(owner_id, today - timedelta(days=days), today + timedelta(days=1))
    except Exception:
        logger.exception("Could not read recent activities for the goal planner")
        return None
    out = []
    for row in rows:
        document = row.get("document") if isinstance(row.get("document"), dict) else {}
        out.append({"date": str(row.get("activity_date"))[:10], "sport": row.get("sport"),
                    **{key: document.get(key) for key in HISTORY_FIELDS}})
    return out


def _done_this_week(activities: list[dict] | None, today: date) -> list[dict]:
    """Completed activities of the current week, with their training load, for the planner."""
    monday = (today - timedelta(days=today.weekday())).isoformat()
    return [a for a in activities or [] if monday <= a["date"] <= today.isoformat()]


def _goal_plan_for(owner_id: str, payload: dict) -> dict:
    if not isinstance(payload, dict):
        raise HTTPException(status_code=422, detail="Invalid plan request")
    today = datetime.now(MADRID).date()
    try:
        availability = goal_planner.Availability.from_payload(payload.get("availability"))
        # An FTP typed when creating the plan wins; otherwise the planner checks the profile
        # against recent evidence (cycling rules, Stage 6).
        ftp = payload.get("ftp")
        ftp = goal_planner.number(float(ftp) if isinstance(ftp, str) and ftp.strip() else ftp)
        if ftp is not None and not 50 <= ftp <= 600:
            raise goal_planner.PlanInputError("ftp must be between 50 and 600 W")
        profile = load_profile() or {}
        profile = profile.get("profile", profile) if isinstance(profile, dict) else {}
        history = _recent_activities(owner_id, today)
        return goal_planner.build_goal_plan(
            events_catalog.list_goals(owner_id), today=today,
            wellness_days=_effective_wellness_days(owner_id, 35), availability=availability, ftp=ftp,
            fatigue_reported=payload.get("fatigue_reported") is True, owner_id=owner_id,
            done_activities=_done_this_week(history, today),
            profile=profile if isinstance(profile, dict) else {}, history=history,
            intensity_mode=payload.get("intensity_mode") or None,
            # Running (Stage 5): Garmin lactate threshold and race predictions from the latest sync.
            physiology=_sync_physiology(), threshold_pace=payload.get("threshold_pace") or None,
            run_limits=payload.get("run_limits") or None, pain_reported=payload.get("pain_reported") is True,
            calibration=payload.get("calibration") or None, calibration_test=payload.get("calibration_test") or None,
            # Strength (Stage 7): this athlete's confirmed strength log and whether they kept training unlogged.
            strength_log=_strength_log(owner_id),
            strength_kept_training=payload.get("strength_kept_training")
            if isinstance(payload.get("strength_kept_training"), bool) else None,
        )
    except (goal_planner.PlanInputError, ValueError, TypeError) as exc:
        raise HTTPException(status_code=422, detail=str(exc))


def _today_strength_session(owner_id: str) -> dict | None:
    """Today's strength session of the active plan (Stage 7), for /fuerza hoy and the web log."""
    try:
        plan = load_active_training_plan(owner_id) or {}
    except Exception:
        logger.exception("Could not read the active plan for /fuerza")
        return None
    today = datetime.now(MADRID).date().isoformat()
    return next((s for s in plan.get("sessions") or [] if s.get("sport") == "strength" and s.get("date") == today
                 and s.get("strength")), None)


def _plan_strength_session(owner_id: str, session_id: str) -> dict | None:
    plan = load_active_training_plan(owner_id) or {}
    return next((s for s in plan.get("sessions") or [] if str(s.get("id")) == session_id and s.get("sport") == "strength"),
                None)


@app.get("/api/web/strength/sessions")
async def web_strength_sessions(account: dict = Depends(require_web_account)) -> dict:
    """This person's latest strength sessions (confirmed sets) from the shared log."""
    state = await asyncio.to_thread(load_strength_state)
    return {"sessions": strength_owner_sessions(state, account["owner_id"])}


@app.post("/api/web/strength/sessions")
async def web_strength_record(payload: dict, account: dict = Depends(require_web_account)) -> dict:
    """Log a strength session from the web (Stage 7). Only the sets the person confirms are saved."""
    owner_id = account["owner_id"]

    def record() -> dict:
        plan_session = None
        if payload.get("plan_session_id"):
            plan_session = _plan_strength_session(owner_id, str(payload["plan_session_id"]))
            if plan_session is None:
                raise HTTPException(status_code=404, detail="Plan session not found")
        try:
            state, session = record_web_strength_session(load_strength_state(), owner_id, payload, plan_session)
        except StrengthInputError as exc:
            raise HTTPException(status_code=422, detail=str(exc))
        save_strength_state(state)
        return {"session": session}

    return await asyncio.to_thread(record)


@app.patch("/api/web/strength/sessions/{session_id}/feedback")
async def web_strength_feedback(session_id: str, payload: dict, account: dict = Depends(require_web_account)) -> dict:
    """«¿Agujetas que limiten el movimiento?» and «¿Piernas cargadas en tu sesión clave?» (spec 8)."""
    def update() -> dict:
        try:
            state, session = set_strength_feedback(load_strength_state(), account["owner_id"], session_id, payload)
        except StrengthInputError as exc:
            raise HTTPException(status_code=422, detail=str(exc))
        save_strength_state(state)
        return {"session": session}

    return await asyncio.to_thread(update)


def _strength_log(owner_id: str) -> list[dict]:
    """Completed strength sessions of this owner from the shared /fuerza log (empty when unreadable)."""
    try:
        state = load_strength_state() or {}
    except Exception:
        logger.exception("Could not read the strength log for the goal planner")
        return []
    return [s for s in state.get("sessions") or [] if isinstance(s, dict) and str(s.get("owner_id")) == str(owner_id)]


def _sync_physiology() -> dict:
    try:
        document = load_sync() or {}
    except Exception:
        logger.exception("Could not read the sync document for the goal planner")
        return {}
    payload = document.get("payload") if isinstance(document.get("payload"), dict) else {}
    physiology = payload.get("physiology")
    return physiology if isinstance(physiology, dict) else {}


@app.post("/api/web/goals/plan/preview")
async def web_goal_plan_preview(payload: dict, account: dict = Depends(require_web_account)) -> dict:
    """Compute the goal-based plan without saving anything."""
    _goals_available()
    return {"plan": await asyncio.to_thread(_goal_plan_for, account["owner_id"], payload)}


@app.post("/api/web/goals/plan")
async def web_goal_plan_save(payload: dict, account: dict = Depends(require_web_account)) -> dict:
    """Save the goal-based plan as the active training plan (the previous one stays as history)."""
    _goals_available()
    if payload.get("confirm") is not True:
        raise HTTPException(status_code=422, detail="confirm must be true to replace the active plan")

    def build_and_save() -> dict:
        plan = _goal_plan_for(account["owner_id"], payload)
        saved = save_training_plan(plan, account["owner_id"])
        return {"plan_id": saved["id"], "start_date": saved["start_date"], "end_date": saved["end_date"]}

    return await asyncio.to_thread(build_and_save)


def _calibration_status(owner_id: str) -> dict:
    """The latest calibration test of the active plan and, once its run is synced, the result (nothing saved)."""
    today = datetime.now(MADRID).date()
    active = load_active_training_plan(owner_id) or {}
    tests = sorted((s for s in active.get("sessions") or []
                    if s.get("session_type") == "run_test" and str(s.get("date") or "") <= today.isoformat()),
                   key=lambda s: str(s.get("date")))
    upcoming = next((s for s in sorted(active.get("sessions") or [], key=lambda s: str(s.get("date")))
                     if s.get("session_type") == "run_test" and str(s.get("date") or "") > today.isoformat()), None)
    if not tests:
        return {"status": "scheduled" if upcoming else "none",
                **({"date": upcoming.get("date"), "title": upcoming.get("title")} if upcoming else {})}
    test = tests[-1]
    kind = "talk" if "conversación" in str(test.get("title")) else "5k" if "5 km" in str(test.get("title")) else "30min"
    activities = _recent_activities(owner_id, today, days=14) or []
    runs = [a for a in activities if a["date"] == str(test.get("date"))[:10]
            and str(a.get("sport") or "").lower() in running_rules.RUN_SPORTS
            and (goal_planner.number(a.get("duration_s")) or 0) >= 20 * 60]
    if not runs:
        return {"status": "waiting", "date": test.get("date"), "title": test.get("title"), "test": kind}
    profile = load_profile() or {}
    profile = profile.get("profile", profile) if isinstance(profile, dict) else {}
    result = running_rules.calibration_result(
        max(runs, key=lambda a: goal_planner.number(a.get("duration_s")) or 0), kind,
        previous_pace=running_rules.parse_pace(profile.get("running_threshold_pace")),
        previous_hr=goal_planner.number(profile.get("lactate_hr")))
    return {"status": "ready" if result["valid"] else "invalid", "date": test.get("date"), "title": test.get("title"),
            "test": kind, "result": result}


@app.get("/api/web/goals/calibration")
async def web_goal_calibration(account: dict = Depends(require_web_account)) -> dict:
    """Calibration test state. Applying the result is a profile update the athlete confirms in the web."""
    _goals_available()
    return await asyncio.to_thread(_calibration_status, account["owner_id"])


@app.post("/api/web/goals/plan/adjust")
async def web_goal_plan_adjust(payload: dict, account: dict = Depends(require_web_account)) -> dict:
    """Propose an adjustment of the coming days; with confirm=true it is saved as the active plan."""
    _goals_available()
    reason = payload.get("reason") if isinstance(payload, dict) else None
    if reason not in goal_planner.ADJUST_REASONS:
        raise HTTPException(status_code=422, detail="reason must be fatigue, missed_session, availability, poor_sleep or pain")
    owner_id = account["owner_id"]

    def propose() -> dict:
        request = {**payload, "fatigue_reported": reason in {"fatigue", "poor_sleep"} or payload.get("fatigue_reported") is True,
                   "pain_reported": reason == "pain" or payload.get("pain_reported") is True}
        new_plan = _goal_plan_for(owner_id, request)
        today = datetime.now(MADRID).date()
        proposal = goal_planner.adjustment_proposal(load_active_training_plan(owner_id), new_plan, reason=reason, today=today)
        if payload.get("confirm") is True:
            new_plan["goal_plan"]["adjustment"] = {k: proposal[k] for k in ("reason", "summary")}
            saved = save_training_plan(new_plan, owner_id)
            return {"proposal": proposal, "saved": True, "plan_id": saved["id"]}
        return {"proposal": proposal, "saved": False}

    return await asyncio.to_thread(propose)


def _sync_goal_owner() -> str:
    owner_id = getattr(settings, "web_sync_owner_id", None) or settings.telegram_allowed_user_id
    if not owner_id:
        raise HTTPException(status_code=503, detail="Goal owner is not configured")
    return owner_id


@app.get("/goals")
def sync_goals(x_sync_secret: str | None = Header(default=None)) -> dict:
    """Active goals for the local coach worker."""
    require_sync_secret(x_sync_secret)
    _goals_available()
    return {"goals": _goal_call(events_catalog.list_goals, _sync_goal_owner())}


@app.get("/goals/intervals-exports")
def sync_pending_goal_exports(x_sync_secret: str | None = Header(default=None)) -> dict:
    require_sync_secret(x_sync_secret)
    _goals_available()
    return {"goals": _goal_call(events_catalog.pending_intervals_exports, _sync_goal_owner())}


@app.post("/goals/{goal_id}/intervals-export")
def sync_record_goal_export(goal_id: str, payload: dict, x_sync_secret: str | None = Header(default=None)) -> dict:
    require_sync_secret(x_sync_secret)
    _goals_available()
    return _goal_call(
        events_catalog.record_intervals_export, _sync_goal_owner(), goal_id,
        ok=payload.get("ok") is True, intervals_event_id=payload.get("intervals_event_id"),
    )


@app.get("/training-plan/intervals-workouts")
def sync_intervals_workouts(x_sync_secret: str | None = Header(default=None)) -> dict:
    """Cycling workouts the Mac sync should write to (or remove from) the intervals.icu calendar."""
    require_sync_secret(x_sync_secret)
    from . import intervals_workouts
    today = datetime.now(ZoneInfo("Europe/Madrid")).date()
    return intervals_workouts.pending(_sync_goal_owner(), today)


@app.post("/training-plan/intervals-workouts")
def sync_record_intervals_workouts(payload: dict, x_sync_secret: str | None = Header(default=None)) -> dict:
    require_sync_secret(x_sync_secret)
    from . import intervals_workouts
    pushed, deleted = payload.get("pushed", []), payload.get("deleted", [])
    if not isinstance(pushed, list) or not isinstance(deleted, list) or len(pushed) > 200 or len(deleted) > 200 \
            or not all(isinstance(item, dict) for item in pushed):
        raise HTTPException(status_code=422, detail="pushed and deleted must be lists of at most 200")
    return intervals_workouts.record(_sync_goal_owner(), pushed, deleted)


@app.post("/goals/import-intervals")
def sync_import_intervals_races(payload: dict, x_sync_secret: str | None = Header(default=None)) -> dict:
    require_sync_secret(x_sync_secret)
    _goals_available()
    races = payload.get("races")
    if not isinstance(races, list) or len(races) > 50:
        raise HTTPException(status_code=422, detail="races must be a list of at most 50")
    owner_id = _sync_goal_owner()
    imported, errors = [], []
    for race in races:
        try:
            imported.append(events_catalog.import_intervals_race(owner_id, race))
        except events_catalog.EventValidationError as exc:
            errors.append({"id": str((race or {}).get("id")), "error": str(exc)})
    return {"imported": imported, "errors": errors}


@app.get("/ai/jobs/next")
def next_ai_job(x_sync_secret: str | None = Header(default=None)) -> dict:
    require_sync_secret(x_sync_secret)
    job = claim_next_ai_job()
    if not job:
        return {"job": None}
    initial_owner = getattr(settings, "web_sync_owner_id", None) or settings.telegram_allowed_user_id
    channel = job.get("delivery_channel", "telegram")
    if channel == "telegram":
        if not telegram_links.is_authorized_telegram_job(job, initial_owner):
            raise HTTPException(status_code=403, detail="Telegram job link is not active for its owner")
        owner_id = str(job.get("owner_id") or initial_owner)
    elif channel == "web":
        owner_id = str(job.get("owner_id") or "").strip()
        if (
            not initial_owner
            or owner_id != initial_owner
            or job.get("chat_id") is not None
        ):
            raise HTTPException(status_code=403, detail="Web job owner or delivery target is invalid")
    else:
        raise HTTPException(status_code=403, detail="Job owner cannot access global coach sources")
    sync = load_sync()
    profile = load_profile()
    checkins = load_checkins(5)
    history = load_sync_history(28)
    wellness_days = _effective_wellness_days(owner_id)
    strength_state = load_strength_state()
    sources = {'backend'}
    for name, value in [('garmin', sync), ('profile', profile), ('checkin', checkins),
                        ('strength', strength_state)]:
        if value:
            sources.add(name)
    if job.get('plan_id'):
        sources.add('training_plan')
    payload = (sync or {}).get('payload') or {}
    for activity in (payload.get('summary') or {}).get('activities') or []:
        origin = activity.get('source') or 'unknown'
        if origin in {'garmin', 'zepp', 'strava', 'intervals', 'unknown'}:
            sources.add(origin)
    wellness = payload.get('wellness') or {}
    # 'trainer' (own CTL/ATL/TSB) is derived from the activities above, not a separate source.
    for metric in (wellness.get('effective') or {}).values():
        if isinstance(metric, dict) and metric.get('source') in {'garmin', 'zepp', 'intervals'}:
            sources.add(metric['source'])
    lab_tests = [
        {key: item.get(key) for key in ('id', 'created_at', 'status', 'extracted')}
        for item in load_lab_tests(100) if item.get('status') == 'applied'
    ][-5:]
    if lab_tests:
        sources.add('lab_test')
    proposal_context = prepare_proposal_context(job, sources)
    training_plan = proposal_context['training_plan']
    if training_plan is None and not job.get('plan_id'):
        # Web chat jobs are not bound to a plan when queued: read the active plan (read-only context).
        try:
            training_plan = load_active_training_plan(owner_id)
        except Exception:
            logger.exception("Could not load the active training plan for the coach context")
            training_plan = None

    return {
        "job": {key: value for key, value in job.items() if key not in {
            'requested_change_proposal', 'interaction_mode', 'proposal_evidence_sources',
            'proposal_execution_allowed'}},
        "context": {
            'change_proposal_allowed_now': proposal_context['change_proposal_allowed_now'],
            'proposal_evidence_sources': sorted(sources),
            "coach_brief": build_ai_brief(
                str(job.get("text") or ""),
                sync,
                profile,
                checkins,
                history,
                strength_state,
                owner_id,
                training_plan=training_plan,
            ),
            "sync": sync,
            "profile": profile,
            "checkins": checkins,
            "history": history,
            "wellness_days": wellness_days,
            "lab_tests": lab_tests,
            "strength_state": strength_state,
            "strength_owner_id": owner_id,
            "training_plan": training_plan,
        },
    }


@app.get("/ai/jobs/{job_id}/delivery-authorized")
def ai_job_delivery_authorized(
    job_id: str,
    x_sync_secret: str | None = Header(default=None),
) -> dict[str, bool]:
    require_sync_secret(x_sync_secret)
    job = load_ai_job(job_id)
    if not job:
        raise HTTPException(status_code=404, detail={"code": "job_not_found"})
    initial_owner = getattr(settings, "web_sync_owner_id", None) or settings.telegram_allowed_user_id
    return {
        "authorized": telegram_links.is_authorized_telegram_job(job, initial_owner)
    }


@app.get("/ai/jobs/{job_id}/week-plans")
def week_plans_for_job(
    job_id: str,
    week_start: date,
    request: Request,
    x_sync_secret: str | None = Header(default=None),
) -> dict:
    require_sync_secret(x_sync_secret)
    if "owner_id" in request.query_params or week_start.weekday() != 0:
        raise HTTPException(status_code=422, detail="Invalid week plan query")
    try:
        result = load_week_plans_for_job(job_id, week_start)
    except ValueError as exc:
        raise HTTPException(
            status_code=409,
            detail={"code": "week_plan_context_invalid"},
        ) from exc
    if result is None:
        raise HTTPException(status_code=404, detail={"code": "job_not_found"})
    return result


@app.get("/ai/jobs/{job_id}/activities")
def activities_for_job(
    job_id: str,
    start_date: date,
    end_date_exclusive: date,
    sport: str,
    request: Request,
    x_sync_secret: str | None = Header(default=None),
) -> dict:
    if not settings.sync_secret:
        raise HTTPException(status_code=503, detail="Internal job authentication is unavailable")
    require_sync_secret(x_sync_secret)
    if (len(request.query_params) != 3
            or set(request.query_params) != {"start_date", "end_date_exclusive", "sport"}
            or sport not in {"running", "cycling"} or start_date >= end_date_exclusive
            or (end_date_exclusive - start_date).days > 31):
        raise HTTPException(status_code=422, detail="Invalid activity query")
    job = load_ai_job(job_id)
    if not job:
        raise HTTPException(status_code=404, detail={"code": "job_not_found"})

    delivery_channel = job.get("delivery_channel", "telegram")
    initial_owner = getattr(settings, "web_sync_owner_id", None) or settings.telegram_allowed_user_id
    if delivery_channel == "telegram":
        owner_id = str(job.get("owner_id") or initial_owner or "").strip()
        if not owner_id or not telegram_links.is_authorized_telegram_job(job, initial_owner):
            raise HTTPException(status_code=404, detail={"code": "job_not_found"})
    elif delivery_channel == "web":
        owner_id = str(job.get("owner_id") or "").strip()
        if (not initial_owner or owner_id != initial_owner
                or job.get("chat_id") is not None):
            raise HTTPException(status_code=404, detail={"code": "job_not_found"})
    else:
        raise HTTPException(status_code=404, detail={"code": "job_not_found"})

    try:
        lookup = activity_repository.read_activity_identity_candidates(
            owner_id, start_date, end_date_exclusive, sport,
        )
    except Exception as exc:
        logger.error("Job activity lookup unavailable: %s", type(exc).__name__)
        raise HTTPException(status_code=503, detail={"code": "activity_lookup_unavailable"}) from exc
    return {
        "start_date": start_date.isoformat(),
        "end_date_exclusive": end_date_exclusive.isoformat(),
        "sport": sport,
        **lookup,
    }


@app.post("/ai/jobs/{job_id}/complete")
async def complete_ai_job_endpoint(
    job_id: str,
    payload: dict | None = None,
    x_sync_secret: str | None = Header(default=None),
) -> dict:
    require_sync_secret(x_sync_secret)

    payload = payload or {}

    status = str(payload.get("status") or "completed")

    if status not in {"completed", "failed"}:
        raise HTTPException(
            status_code=400,
            detail="Invalid status",
        )

    answer = (
        str(payload.get("answer"))[:3500]
        if payload.get("answer")
        else None
    )

    error = (
        str(payload.get("error"))[:500]
        if payload.get("error")
        else None
    )

    transcript = (
        str(payload.get("transcript"))[:3500]
        if payload.get("transcript")
        else None
    )

    response_mode = (
        str(payload.get("response_mode"))[:40]
        if payload.get("response_mode")
        else None
    )

    structured_output = payload.get("structured_output")

    if (
        structured_output is not None
        and not isinstance(structured_output, dict)
    ):
        raise HTTPException(
            status_code=400,
            detail="Invalid structured_output",
        )

    output_source = (
        str(payload.get("output_source"))[:40]
        if payload.get("output_source")
        else None
    )

    if output_source not in {
        None,
        "ollama",
        "v4",
        "v5",
        "deterministic",
        "deterministic_fallback",
    }:
        raise HTTPException(
            status_code=400,
            detail="Invalid output_source",
        )

    if output_source == 'deterministic':
        try:
            validate_deterministic_output(structured_output, answer, status)
        except ValueError:
            raise HTTPException(status_code=400, detail='Invalid deterministic output') from None

    if output_source == "ollama" and structured_output is None:
        raise HTTPException(
            status_code=400,
            detail="Ollama output requires structured_output",
        )

    if structured_output is not None and output_source not in {"ollama", "deterministic", "v4", "v5"}:
        raise HTTPException(
            status_code=400,
            detail="structured_output requires a supported structured source",
        )

    notify_telegram = bool(
        payload.get("notify_telegram", True)
    )

    if output_source in {'ollama', 'v4', 'v5'} and status != 'completed':
        raise HTTPException(status_code=400, detail='Model output requires completed status')
    try:
        document = complete_ai_job(
            job_id=job_id, status=status, answer=answer, error=error,
            transcript=transcript, response_mode=response_mode,
            structured_output=structured_output, output_source=output_source,
        )
    except ProposalConflict as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    except ProposalError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc

    if not document:
        raise HTTPException(
            status_code=404,
            detail="Job not found",
        )

    chat_id = document.get("chat_id")

    initial_owner = getattr(settings, "web_sync_owner_id", None) or settings.telegram_allowed_user_id
    delivery_authorized = telegram_links.is_authorized_telegram_job(document, initial_owner)
    if (document.get("delivery_channel", "telegram") == "telegram"
            and delivery_authorized
            and chat_id and notify_telegram and not document.get('_completion_replayed')):
        if status == "completed" and answer:
            delivery_answer = format_late_delivery(
                answer,
                document.get("created_at"),
                now=datetime.now(timezone.utc),
            )
            await send_telegram_message(
                chat_id,
                delivery_answer,
            )

        elif status == "failed":
            if document.get("required_engine") == "v3" and error in {
                "COACH_ENGINE_REQUIREMENT_UNAVAILABLE",
                "COACH_ENGINE_REQUIREMENT_UNSUPPORTED",
            }:
                scope = document.get("factual_scope")
                if scope not in {"latest_available", "today", "latest_activity", "latest_training_day"}:
                    scope = "latest_available"
                answer = (
                    "No pude procesar esta consulta con el motor requerido. "
                    "No se usó la ruta antigua; te dejo los datos disponibles, que pueden no responder a la pregunta.\n"
                    + format_factual_view(
                        load_sync(),
                        scope=scope,
                        now=datetime.now(timezone.utc),
                        reference_at=document.get("created_at"),
                    )
                )
            else:
                answer = (
                    "No he podido procesarlo con el coach local. "
                    "Revisa que el Mac y Ollama esten activos."
                )
            await send_telegram_message(chat_id, answer)

    return {
        "ok": True,
        "job": document,
    }

def require_sync_secret(x_sync_secret: str | None) -> None:
    if settings.sync_secret and x_sync_secret != settings.sync_secret:
        raise HTTPException(status_code=401, detail="Invalid sync secret")


@app.post("/telegram/webhook")
async def telegram_webhook(request: Request) -> dict[str, bool]:
    update = await request.json()
    message = update.get("message") or update.get("edited_message") or {}
    chat = message.get("chat") or {}
    user = message.get("from") or {}
    text = (message.get("text") or "").strip()
    caption = (message.get("caption") or "").strip()
    voice = message.get("voice") or message.get("audio")
    telegram_document = message.get("document")

    if chat.get("type") != "private":
        return {"ok": True}

    if settings.telegram_allowed_user_id:
        if str(user.get("id")) != settings.telegram_allowed_user_id:
            return {"ok": True}

    chat_id = chat.get("id")
    if not chat_id:
        return {"ok": True}

    user_id = str(user.get("id")) if user.get("id") else None
    owner_id = telegram_links.resolve_telegram_owner(user_id) if user_id else None
    if not owner_id:
        await send_telegram_message(chat_id, "Tu cuenta de Telegram no está vinculada a una cuenta activa.")
        return {"ok": True}
    initial_owner = getattr(settings, "web_sync_owner_id", None) or settings.telegram_allowed_user_id
    if (initial_owner and owner_id != initial_owner) or (not initial_owner and store.DATABASE_URL):
        await send_telegram_message(chat_id, "El contexto del coach aún no está disponible para esta cuenta.")
        return {"ok": True}
    if telegram_document and telegram_document.get("file_id"):
        if not is_supported_lab_test_document(telegram_document):
            response = "Documento no soportado. Para pruebas de esfuerzo usa PDF o DOCX con /prueba_esfuerzo."
        else:
            document = create_ai_job(
                chat_id=str(chat_id),
                user_id=user_id,
                owner_id=owner_id,
                text=caption,
                document_file_id=str(telegram_document.get("file_id")),
                document_unique_id=str(telegram_document.get("file_unique_id")) if telegram_document.get("file_unique_id") else None,
                document_name=str(telegram_document.get("file_name")) if telegram_document.get("file_name") else None,
                document_mime_type=str(telegram_document.get("mime_type")) if telegram_document.get("mime_type") else None,
                document_size=int(telegram_document.get("file_size")) if telegram_document.get("file_size") else None,
                source_kind="lab_test",
                response_mode="text",
            )
            response = format_lab_test_queued(document)
    elif voice and voice.get("file_id"):
        document = create_ai_job(
            chat_id=str(chat_id),
            user_id=user_id,
            owner_id=owner_id,
            text=(message.get("caption") or "").strip(),
            audio_file_id=str(voice.get("file_id")),
            audio_unique_id=str(voice.get("file_unique_id")) if voice.get("file_unique_id") else None,
            audio_duration=int(voice.get("duration")) if voice.get("duration") else None,
            source_kind="voice" if message.get("voice") else "audio",
            response_mode="voice",
        )
        response = format_voice_queued(document)
    else:
        response = route_message(text, user_id, str(chat_id), owner_id=owner_id)
    await send_telegram_message(chat_id, response)
    return {"ok": True}


def route_message(text: str, user_id: str | None = None, chat_id: str | None = None, owner_id: str | None = None) -> str:
    command = text.split(maxsplit=1)[0].lower().split("@", 1)[0] if text else ""
    args = text.split(maxsplit=1)[1].strip() if text and len(text.split(maxsplit=1)) > 1 else ""
    ai_chat_id = chat_id or user_id or "telegram"
    owner_id = owner_id or chat_id or user_id or "telegram"
    alias_routing_enabled = parse_alias_routing_enabled(
        getattr(settings, "coach_alias_routing_enabled", None)
    ) is True
    if command == "/start":
        return experience_help(alias_routing_enabled=alias_routing_enabled)
    if command == "/help":
        return experience_help(detailed=args.lower() == 'comandos', alias_routing_enabled=alias_routing_enabled) if args.lower() in ('', 'comandos') else "Uso: /help o /help comandos"
    if command == "/registro":
        return format_registration_help(args)
    if command == "/estado":
        if args:
            return "Uso: /estado"
        now = datetime.now(timezone.utc)
        sync, request = load_operational_documents()
        return format_operational_status(
            sync, request, load_queue_snapshot(str(chat_id), now=now) if chat_id else empty_snapshot(), now=now)
    if alias_routing_enabled:
        adapted = adapt_coach_alias(text, now=datetime.now(ZoneInfo("Europe/Madrid")))
        if adapted is not None:
            document = create_ai_job(
                chat_id=ai_chat_id,
                user_id=user_id,
                owner_id=owner_id,
                text=adapted["question"],
                required_engine="v3",
                factual_scope=adapted["scope"],
            )
            return format_ai_queued(document)
    sync = load_sync()
    profile = load_profile()
    if command in {"/plan_semana", "/plan"}:
        if not args:
            plan = load_active_training_plan(owner_id)
            if not plan:
                return "No hay un plan vigente. Usa /plan nuevo para crearlo."
            try:
                end_date = date.fromisoformat(str(plan.get("end_date") or "")[:10])
            except ValueError:
                return "No puedo comprobar la fecha final del plan guardado. Usa /plan nuevo para crear uno actual."
            if end_date < datetime.now(ZoneInfo("Europe/Madrid")).date():
                return (
                    f"El plan guardado terminó el {end_date.strftime('%d/%m/%Y')}. "
                    "No hay un plan vigente para hoy. Usa /plan nuevo para crear uno actual."
                )
            return format_training_plan(plan)
        if args.lower() != 'nuevo':
            return "Usa /plan para consultar o /plan nuevo para crear un plan."
        if not sync:
            return (
                "Necesito una sincronizacion Garmin antes de crear "
                "un plan semanal. Ejecuta /sync."
            )

        checkins = load_checkins(5)

        plan = build_week_plan(
            sync=sync,
            profile=profile,
            checkins=checkins,
            owner_id=owner_id,
        )

        save_training_plan(
            plan,
            owner_id,
        )

        return format_training_plan(plan)

    if command == "/hoy":
        return format_today(sync)
    if command == "/semana":
        return format_week(sync, profile, load_checkins(5))
    if command == "/ultima":
        return format_latest(sync)
    if command == "/proximo":
        return format_next(sync, load_checkins(5))
    if command == "/fatiga":
        return format_fatigue(sync)
    if command == "/salud":
        return format_health(sync)
    if command == "/carga":
        return format_load(sync, profile)
    if command in {"/running", "/correr", "/carga_running"}:
        return format_running(sync)
    if command == "/tendencia":
        return format_trend(sync, load_sync_history(28))
    if command == "/feedback":
        return format_feedback(sync, load_checkins(5), profile)
    if command == "/ajustar":
        document = create_ai_job(chat_id=ai_chat_id, user_id=user_id, owner_id=owner_id, text=text)
        return format_ai_queued(document)
    if command == "/bici":
        return format_bike(sync, profile)
    if command == "/potencia":
        return format_power(sync, profile)
    if command == "/malaga":
        return format_malaga(sync, profile)
    if command == "/coach":
        if not args:
            return format_ai_help()
        document = create_ai_job(chat_id=ai_chat_id, user_id=user_id, owner_id=owner_id, text=args)
        return format_ai_queued(document)
    if command == "/sync":
        if not args:
            mode = "full"
        elif args.lower() == "zepp":
            mode = "zepp_activities"
        elif args.lower() == "cmf":
            mode = "strava_activities"
        else:
            return "Uso: /sync, /sync zepp o /sync cmf"
        document = save_sync_request(user_id, mode=mode)
        return format_sync_requested(document, sync)
    if command == "/perfil":
        if not args:
            return format_profile(profile)
        update = parse_profile(args, user_id)
        recognized = any(key not in {"user_id", "raw"} for key in update)
        if not recognized:
            return format_profile_help()
        document = save_profile(merge_profile(profile, update, user_id))
        return format_profile_saved(document)
    if command == "/prueba_esfuerzo":
        return format_lab_test_help()
    if command == "/pruebas":
        return format_lab_tests(load_lab_tests())
    if command == "/ver_prueba":
        return format_lab_test(load_pending_lab_test() or (load_lab_tests(1)[-1] if load_lab_tests(1) else None))
    if command == "/zonas":
        return format_zones(profile, load_pending_lab_test() or (load_lab_tests(1)[-1] if load_lab_tests(1) else None))
    if command == "/aplicar_prueba":
        lab_test = find_lab_test_for_apply(args.split()[0] if args else None)
        if not lab_test:
            return format_lab_test_applied(None, profile)
        update = lab_test.get("profile_update") or {}
        if not update:
            return "La prueba no tiene una propuesta aplicable al perfil."
        profile_update = dict(update)
        profile_update["lab_test_id"] = lab_test.get("id")
        document = save_profile(merge_profile(profile, profile_update, user_id))
        applied = mark_lab_test_applied(str(lab_test.get("id")) if lab_test.get("id") else None)
        return format_lab_test_applied(applied or lab_test, document)
    if command == "/corregir_prueba":
        if not args:
            return format_lab_test_correction_help()
        test_id, correction_text = split_optional_lab_test_id(args)
        correction = parse_lab_test_correction(correction_text)
        if not correction.get("extracted") and not correction.get("profile_update"):
            return format_lab_test_correction_help()
        document = update_lab_test(test_id, correction.get("extracted") or {}, correction.get("profile_update") or {})
        return format_lab_test_corrected(document)
    if command == "/descartar_prueba":
        test_id = args.split()[0] if args else None
        document = discard_lab_test(test_id)
        return format_lab_test_discarded(document)
    if command == "/checkin":
        if not args:
            return format_checkin_help()
        document = save_checkin(parse_checkin(args, user_id))
        return format_checkin_saved(document)
    if command == "/fuerza":
        strength_state = load_strength_state()
        response, updated_state, changed = handle_strength_command(
            args,
            sync,
            strength_state,
            owner_id,
            plan_session=_today_strength_session(owner_id),
        )
        if changed:
            save_strength_state(updated_state)
        return response
    if command == "/status":
        return format_status(sync)
    if command == "/syncinfo":
        return format_syncinfo(sync, load_sync_request())
    if text and not command.startswith("/"):
        document = create_ai_job(chat_id=ai_chat_id, user_id=user_id, owner_id=owner_id, text=text)
        return format_ai_queued(document)
    return "Te leo. Usa /help para ver los comandos disponibles."


async def send_telegram_message(chat_id: int | str, text: str) -> None:
    if not settings.telegram_bot_token:
        return
    url = f"https://api.telegram.org/bot{settings.telegram_bot_token}/sendMessage"
    async with httpx.AsyncClient(timeout=10) as client:
        await client.post(url, json={"chat_id": chat_id, "text": text})


def is_supported_lab_test_document(document: dict) -> bool:
    filename = str(document.get("file_name") or "").lower()
    mime_type = str(document.get("mime_type") or "").lower()
    return (
        filename.endswith(".pdf")
        or filename.endswith(".docx")
        or mime_type == "application/pdf"
        or mime_type == "application/vnd.openxmlformats-officedocument.wordprocessingml.document"
    )


def find_lab_test_for_apply(test_id: str | None = None) -> dict | None:
    if not test_id:
        return load_pending_lab_test()
    for item in reversed(load_lab_tests(100)):
        full_id = str(item.get("id") or "")
        if full_id == test_id or full_id.startswith(test_id):
            return item
    return None


def split_optional_lab_test_id(args: str) -> tuple[str | None, str]:
    first = args.split(maxsplit=1)[0] if args else ""
    if first and len(first) >= 4:
        for item in reversed(load_lab_tests(100)):
            full_id = str(item.get("id") or "")
            if full_id == first or full_id.startswith(first):
                rest = args.split(maxsplit=1)[1] if len(args.split(maxsplit=1)) > 1 else ""
                return full_id, rest
    return None, args


@app.get("/{full_path:path}", include_in_schema=False)
async def web_static(full_path: str) -> FileResponse:
    _web_available()
    if full_path == "api" or full_path.startswith("api/"):
        raise HTTPException(status_code=404, detail="Not found")
    if full_path in WEB_ROOT_FILES:
        static_file = WEB_DIST / full_path
        if not static_file.is_file():
            raise HTTPException(status_code=404, detail="Not found")
        media_type, cache = WEB_ROOT_FILES[full_path]
        response = FileResponse(static_file, media_type=media_type)
        response.headers["Cache-Control"] = cache
    elif full_path.startswith("assets/"):
        name = full_path.removeprefix("assets/")
        if not name or Path(name).name != name:
            raise HTTPException(status_code=404, detail="Not found")
        asset = WEB_DIST / "assets" / name
        if not asset.is_file():
            raise HTTPException(status_code=404, detail="Not found")
        response = FileResponse(asset)
        response.headers["Cache-Control"] = "public, max-age=31536000, immutable"
    else:
        index = WEB_DIST / "index.html"
        if not index.is_file():
            raise HTTPException(status_code=503, detail="Web build is unavailable")
        response = FileResponse(index)
        response.headers["Cache-Control"] = "no-store"
    response.headers["Content-Security-Policy"] = (
        "default-src 'none'; script-src 'self'; style-src 'self'; connect-src 'self'; "
        "img-src 'self' data:; font-src 'self'; manifest-src 'self'; form-action 'self'; "
        "frame-ancestors 'none'; base-uri 'none'"
    )
    response.headers["X-Content-Type-Options"] = "nosniff"
    return response
