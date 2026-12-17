from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import threading
import unicodedata
from dataclasses import dataclass
from datetime import date as Date
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any
from urllib.parse import quote, urlencode
from zoneinfo import ZoneInfo

import httpx
from pydantic import ValidationError

from .lab_tests import parse_lab_test
from .sync import API_URL, SYNC_SECRET
from .wattwise_context import fetch_wattwise_context
from .ai_contracts import CoachDecision, CoachStructuredResponse
from .coach_validation import CoachValidationError
from .coach_job_time import job_created_at
from .coach_engine_contract import required_engine_error
from .coach_v4 import (
    GarminConnectSplitsProvider,
    V4Failure,
    V4_NUM_CTX_DEFAULT,
    V4_NUM_PREDICT,
    can_v3_answer_completely,
    configured_deadline_seconds,
    is_v4_eligible,
    run_coach_v4,
)
from .coach_v5 import (
    GarminActivityDetailsProvider,
    V5Failure,
    is_lap_question,
    load_saved_races,
    model_call_from_ollama,
    races_to_remember,
    run_coach_v5,
    save_races,
    v5_enabled,
)


PROJECT_ROOT = Path(__file__).resolve().parents[3]
BOT_APP_DIR = PROJECT_ROOT / "apps" / "bot"
if str(BOT_APP_DIR) not in sys.path:
    sys.path.insert(0, str(BOT_APP_DIR))

from app.config import settings
from app.delay_notice_threshold import parse_delay_notice_seconds
from app.response_timing import MADRID, UNKNOWN_VALIDITY_PREFIX, late_response_prefix

try:
    from app.coach import build_ai_brief, format_natural_coach
except Exception:
    build_ai_brief = None
    format_natural_coach = None

OLLAMA_URL = os.getenv("OLLAMA_URL", "http://127.0.0.1:11434").rstrip("/")
OLLAMA_MODEL = os.getenv("OLLAMA_MODEL", "garmin-coach:9b")
COACH_ANALYSIS_V3_ENABLED = os.getenv('COACH_ANALYSIS_V3_ENABLED', '').strip().lower() in {'1', 'true', 'on'}
COACH_V4_ENABLED = os.getenv('COACH_V4_ENABLED', '').strip().lower() in {'1', 'true', 'on'}
try:
    COACH_V4_NUM_CTX = int(os.getenv("COACH_V4_NUM_CTX", str(V4_NUM_CTX_DEFAULT)))
except ValueError:
    COACH_V4_NUM_CTX = V4_NUM_CTX_DEFAULT
if COACH_V4_NUM_CTX not in {4096, 8192}:
    COACH_V4_NUM_CTX = V4_NUM_CTX_DEFAULT
COACH_V4_SPLITS_PROVIDER = GarminConnectSplitsProvider()
MAX_JOBS = int(os.getenv("GARMIN_COACH_AI_MAX_JOBS", "3"))
OLLAMA_TIMEOUT_SECONDS = int(os.getenv("OLLAMA_TIMEOUT_SECONDS", "600"))
OLLAMA_NUM_CTX = int(os.getenv("OLLAMA_NUM_CTX", "32768"))
OLLAMA_NUM_PREDICT = int(os.getenv("OLLAMA_NUM_PREDICT", "900"))
OLLAMA_PLAN_NUM_PREDICT = int(os.getenv("OLLAMA_PLAN_NUM_PREDICT", "1400"))
TELEGRAM_BOT_TOKEN = os.getenv("TELEGRAM_BOT_TOKEN", "")
TELEGRAM_ACTION_INTERVAL_SECONDS = float(os.getenv("TELEGRAM_ACTION_INTERVAL_SECONDS", "4"))
WHISPER_MODEL = os.getenv("WHISPER_MODEL", "small")
WHISPER_DEVICE = os.getenv("WHISPER_DEVICE", "auto")
WHISPER_COMPUTE_TYPE = os.getenv("WHISPER_COMPUTE_TYPE", "int8")
PIPER_BIN = os.getenv("PIPER_BIN", str(Path(sys.executable).resolve().parent / "piper"))
PIPER_VOICE_MODEL = os.getenv("PIPER_VOICE_MODEL", "")
PIPER_SPEAKER = os.getenv("PIPER_SPEAKER", "")
PIPER_LENGTH_SCALE = os.getenv("PIPER_LENGTH_SCALE", "1.12")
PIPER_NOISE_SCALE = os.getenv("PIPER_NOISE_SCALE", "0.45")
PIPER_NOISE_W_SCALE = os.getenv("PIPER_NOISE_W_SCALE", "0.55")
PIPER_SENTENCE_SILENCE = os.getenv("PIPER_SENTENCE_SILENCE", "0.25")
PIPER_VOLUME = os.getenv("PIPER_VOLUME", "1.0")
FFMPEG_BIN = os.getenv("FFMPEG_BIN", "ffmpeg")
COACH_RACES_FILE = Path(os.getenv("COACH_RACES_FILE", "~/Library/Application Support/Garmin Coach/races.json")).expanduser()
VOICE_DIR = Path(os.getenv("GARMIN_COACH_VOICE_DIR", "~/Library/Application Support/Garmin Coach/voice")).expanduser()
COACH_V5_ENABLED = v5_enabled()
COACH_V5_BUDGET_SECONDS = max(30.0, min(140.0, float(os.getenv("COACH_V5_BUDGET_SECONDS", "100"))))
COACH_V5_NUM_CTX = max(4096, int(os.getenv("COACH_V5_NUM_CTX", "8192")))
COACH_V5_NUM_PREDICT = max(300, int(os.getenv("COACH_V5_NUM_PREDICT", "900")))
COACH_V5_DETAILS_PROVIDER = GarminActivityDetailsProvider()
ANSWER_MAX_CHARS = max(300, min(3500, int(os.getenv("GARMIN_COACH_ANSWER_MAX_CHARS", "3200"))))
INTENSITY_LABELS = frozenset(
    {
        "easy",
        "moderate",
        "tempo",
        "threshold",
        "vo2max",
        "hard",
        "recovery",
        "very_easy",
        "z1",
        "z2",
        "z1-z2",
        "marathon_pace",
    }
)


@dataclass(frozen=True)
class CoachRunResult:
    answer: str
    structured_output: dict[str, Any] | None
    source: str


TTS_TERM_REPLACEMENTS = (
    (r"\bWattwise\b", "guat guais"),
    (r"\bGarmin\b", "garmin"),
    (r"\bpace\b", "ritmo"),
    (r"\beasy run\b", "rodaje facil"),
    (r"\blong run\b", "tirada larga"),
    (r"\btempo run\b", "rodaje tempo"),
    (r"\bthreshold\b", "umbral"),
    (r"\btraining load\b", "carga de entrenamiento"),
    (r"\bload\b", "carga"),
    (r"\breadiness\b", "preparacion"),
    (r"\brecovery\b", "recuperacion"),
    (r"\bworkout\b", "entrenamiento"),
    (r"\bsession\b", "sesion"),
    (r"\bnormalized power\b", "potencia normalizada"),
    (r"\baverage power\b", "potencia media"),
    (r"\bpower\b", "potencia"),
    (r"\bcadence\b", "cadencia"),
    (r"\bcore\b", "zona media"),
    (r"\bfull body\b", "cuerpo completo"),
    (r"\bhip thrust\b", "hip trust"),
    (r"\bsplit squat\b", "split escuat"),
    (r"\bsplits?\b(?!\s+(?:squat|escuat))", "parciales"),
    (r"\bsquat\b", "sentadilla"),
    (r"\brunning\b", "carrera"),
    (r"\bcycling\b", "ciclismo"),
    (r"\bbike\b", "bici"),
)

TTS_ACRONYM_REPLACEMENTS = (
    (r"\bACWR\b", "a ce doble uve erre"),
    (r"\bFTP\b", "efe te pe"),
    (r"\bHRV\b", "variabilidad de pulso"),
    (r"\bTSS\b", "te ese ese"),
    (r"\bIF\b", "factor de intensidad"),
    (r"\bVI\b", "indice de variabilidad"),
    (r"\bNP\b", "potencia normalizada"),
    (r"\bRPE\b", "erre pe e"),
    (r"\bRIR\b", "repeticiones en reserva"),
    (r"\bVO2\s*max\b", "uve o dos maximo"),
    (r"\bSpO2\b", "saturacion de oxigeno"),
    (r"\bBMR\b", "metabolismo basal"),
    (r"\bIMC\b", "indice de masa corporal"),
    (r"\bREM\b", "fase REM"),
)


def headers() -> dict[str, str]:
    return {"X-Sync-Secret": SYNC_SECRET} if SYNC_SECRET else {}


def get_json(path: str) -> dict[str, Any]:
    response = httpx.get(f"{API_URL}{path}", headers=headers(), timeout=25)
    response.raise_for_status()
    return response.json()


def fetch_goals() -> list[dict[str, Any]]:
    """Active athlete goals (Stage 4). Missing endpoint or flag off means no goals, never a failure."""
    try:
        goals = get_json("/goals").get("goals")
    except (httpx.HTTPError, ValueError, AttributeError):
        return []
    return [goal for goal in goals if isinstance(goal, dict)] if isinstance(goals, list) else []


WEEK_PLANS_UNAVAILABLE = {"week_context_status": "unavailable"}


def fetch_week_plans(job_id: str, monday: Date) -> dict[str, Any]:
    """Read one job's historical week, with a verified old-API fallback."""
    path = f"/ai/jobs/{job_id}/week-plans?week_start={monday.isoformat()}"
    try:
        return get_json(path)
    except httpx.HTTPStatusError as exc:
        if exc.response.status_code not in (404, 405):
            raise
        try:
            detail = exc.response.json().get("detail")
        except (ValueError, AttributeError):
            detail = None
        if isinstance(detail, dict) and detail.get("code") == "job_not_found":
            raise
        try:
            schema = get_json("/openapi.json")
        except (httpx.HTTPError, ValueError):
            raise exc
        paths = schema.get("paths") if isinstance(schema, dict) else None
        if not isinstance(paths, dict):
            raise exc
        route_path = "/ai/jobs/{job_id}/week-plans"
        if route_path not in paths or (isinstance(paths[route_path], dict)
                                     and "get" not in paths[route_path]):
            return WEEK_PLANS_UNAVAILABLE
        raise exc


def add_week_assessment_context(
    question: str, job: dict[str, Any], context: dict[str, Any],
    *, now: datetime | None = None,
) -> dict[str, Any]:
    """Attach verified week plans only for a free-form evaluative coach job."""
    from .coach_intent import resolve_week_assessment

    scope = resolve_week_assessment(
        question, now=now or job_created_at(job), factual_scope=job.get("factual_scope"),
    )
    if scope is None:
        return context
    owner_id = str(job.get("owner_id") or (job.get("chat_id") if job.get("delivery_channel", "telegram") == "telegram" else "") or "")
    if not owner_id:
        raise ValueError("week assessment job has no owner")
    result = fetch_week_plans(str(job["id"]), scope.monday)
    unavailable = result is WEEK_PLANS_UNAVAILABLE
    return {
        **context,
        "week_scope": {"monday": scope.monday.isoformat(), "sunday": scope.sunday.isoformat(),
                       "reference_day": scope.reference_day.isoformat()},
        "week_owner_id": owner_id,
        "week_context_status": "unavailable" if unavailable else "available",
        "week_plans": None if unavailable else result,
    }


def post_json(path: str, payload: dict[str, Any]) -> dict[str, Any]:
    response = httpx.post(f"{API_URL}{path}", json=payload, headers=headers(), timeout=25)
    response.raise_for_status()
    return response.json()


def require_telegram_delivery_authorization(job_id: str) -> None:
    result = get_json(
        f"/ai/jobs/{quote(str(job_id), safe='')}/delivery-authorized"
    )
    if result.get("authorized") is not True:
        raise RuntimeError("Telegram delivery authorization denied")


def telegram_api(method: str, payload: dict[str, Any] | None = None) -> dict[str, Any]:
    if not TELEGRAM_BOT_TOKEN:
        raise RuntimeError("TELEGRAM_BOT_TOKEN is required for voice jobs")
    response = httpx.post(
        f"https://api.telegram.org/bot{TELEGRAM_BOT_TOKEN}/{method}",
        data=payload or {},
        timeout=30,
    )
    response.raise_for_status()
    data = response.json()
    if not data.get("ok"):
        raise RuntimeError(f"Telegram {method} failed: {data}")
    return data


def start_telegram_processing_indicator(
    chat_id: str | None, job_id: str | None = None
) -> tuple[threading.Event, threading.Thread] | None:
    if not chat_id or not TELEGRAM_BOT_TOKEN:
        return None
    stop = threading.Event()

    def show_typing() -> None:
        while not stop.is_set():
            try:
                if job_id:
                    require_telegram_delivery_authorization(job_id)
                telegram_api("sendChatAction", {"chat_id": str(chat_id), "action": "typing"})
            except Exception:
                break
            stop.wait(TELEGRAM_ACTION_INTERVAL_SECONDS)

    thread = threading.Thread(target=show_typing, name="telegram-coach-typing", daemon=True)
    thread.start()
    return stop, thread


def stop_telegram_processing_indicator(indicator: tuple[threading.Event, threading.Thread] | None) -> None:
    if not indicator:
        return
    stop, thread = indicator
    stop.set()
    thread.join(timeout=1)


def check_ollama() -> None:
    response = httpx.get(f"{OLLAMA_URL}/api/tags", timeout=5)
    response.raise_for_status()


def download_telegram_audio(file_id: str, output_dir: Path) -> Path:
    file_data = telegram_api("getFile", {"file_id": file_id})
    file_path = (file_data.get("result") or {}).get("file_path")
    if not file_path:
        raise RuntimeError("Telegram did not return an audio file path")

    suffix = Path(str(file_path)).suffix or ".oga"
    output_path = output_dir / f"telegram_audio{suffix}"
    url = f"https://api.telegram.org/file/bot{TELEGRAM_BOT_TOKEN}/{file_path}"
    response = httpx.get(url, timeout=60)
    response.raise_for_status()
    output_path.write_bytes(response.content)
    return output_path


def download_telegram_document(job: dict[str, Any], output_dir: Path) -> Path:
    file_id = str(job.get("document_file_id") or "")
    if not file_id:
        raise RuntimeError("Missing Telegram document file_id")
    file_data = telegram_api("getFile", {"file_id": file_id})
    file_path = (file_data.get("result") or {}).get("file_path")
    if not file_path:
        raise RuntimeError("Telegram did not return a document file path")

    filename = str(job.get("document_name") or Path(str(file_path)).name or "lab-test")
    suffix = Path(filename).suffix or Path(str(file_path)).suffix
    if suffix.lower() not in {".pdf", ".docx"}:
        raise RuntimeError("Solo puedo procesar pruebas de esfuerzo en PDF o DOCX")
    output_path = output_dir / f"lab_test{suffix.lower()}"
    url = f"https://api.telegram.org/file/bot{TELEGRAM_BOT_TOKEN}/{file_path}"
    response = httpx.get(url, timeout=90)
    response.raise_for_status()
    output_path.write_bytes(response.content)
    return output_path


def transcribe_audio(audio_path: Path) -> str:
    try:
        from faster_whisper import WhisperModel
    except ImportError as exc:
        raise RuntimeError("faster-whisper is not installed in the local sync venv") from exc

    model = WhisperModel(WHISPER_MODEL, device=WHISPER_DEVICE, compute_type=WHISPER_COMPUTE_TYPE)
    segments, _info = model.transcribe(str(audio_path), language="es", vad_filter=True)
    transcript = " ".join(segment.text.strip() for segment in segments if segment.text.strip())
    return re.sub(r"\s+", " ", transcript).strip()


def enrich_context_for_question(question: str, context: dict[str, Any]) -> dict[str, Any]:
    if not question or build_ai_brief is None:
        return context
    enriched = dict(context)
    enriched["coach_brief"] = build_ai_brief(
        question,
        enriched.get("sync"),
        enriched.get("profile"),
        enriched.get("checkins"),
        enriched.get("history"),
        enriched.get("wattwise"),
        enriched.get("strength_state"),
        enriched.get("strength_owner_id"),
        enriched.get("training_plan"), 
    )
    return enriched


def synthesize_voice(text: str, output_dir: Path) -> Path | None:
    if not PIPER_VOICE_MODEL:
        return None
    model_path = Path(PIPER_VOICE_MODEL).expanduser()
    if not model_path.exists():
        raise RuntimeError(f"Piper voice model not found: {model_path}")
    piper_path = shutil.which(PIPER_BIN) or PIPER_BIN
    wav_path = output_dir / "coach_response.wav"
    command = [piper_path, "--model", str(model_path), "--output_file", str(wav_path)]
    if PIPER_SPEAKER:
        command.extend(["--speaker", PIPER_SPEAKER])
    _append_piper_option(command, "--length-scale", PIPER_LENGTH_SCALE)
    _append_piper_option(command, "--noise-scale", PIPER_NOISE_SCALE)
    _append_piper_option(command, "--noise-w-scale", PIPER_NOISE_W_SCALE)
    _append_piper_option(command, "--sentence-silence", PIPER_SENTENCE_SILENCE)
    _append_piper_option(command, "--volume", PIPER_VOLUME)
    subprocess.run(command, input=prepare_text_for_tts(text), text=True, capture_output=True, check=True, timeout=90)

    ffmpeg_path = shutil.which(FFMPEG_BIN)
    if not ffmpeg_path:
        return wav_path
    ogg_path = output_dir / "coach_response.ogg"
    subprocess.run(
        [ffmpeg_path, "-y", "-i", str(wav_path), "-c:a", "libopus", "-b:a", "32k", str(ogg_path)],
        capture_output=True,
        check=True,
        timeout=90,
    )
    return ogg_path if ogg_path.exists() else wav_path


def prepare_text_for_tts(text: str) -> str:
    value = "\n".join(_punctuate_line(line) for line in clean_answer(text).splitlines() if line.strip())
    value = re.sub(r"\b(\d{4})-(\d{2})-(\d{2})\b", lambda match: _spoken_date(match, iso=True), value)
    value = re.sub(r"\b(\d{1,2})/(\d{1,2})/(\d{4})\b", _spoken_date, value)
    value = _apply_tts_replacements(value, TTS_TERM_REPLACEMENTS)
    value = _apply_tts_replacements(value, TTS_ACRONYM_REPLACEMENTS)
    value = re.sub(r"\b(\d+)\s*d\b", lambda match: f"{_number_text(match.group(1))} dias", value, flags=re.IGNORECASE)
    value = re.sub(
        r"\b(\d{1,2}:\d{2})\s*([-–]|a|y)\s*(\d{1,2}:\d{2})\s*(?:min\s*)?/\s*km\b",
        lambda match: f"{match.group(1)}/km {'y' if match.group(2).lower() == 'y' else 'a'} {match.group(3)}/km",
        value, flags=re.IGNORECASE,
    )
    value = re.sub(r"\b(\d{1,2}):(\d{2})\s*(?:min\s*)?/\s*(?:km|kilómetros?|kilometros?)\b", _pace_to_tts, value, flags=re.IGNORECASE)
    value = re.sub(r"\b(\d{1,2}):(\d{2})\b", _time_to_tts, value)
    value = re.sub(r"\b(\d+(?:[.,]\d+)?)\s*h\s+(\d{1,2})\s*min\b", _duration_to_tts, value, flags=re.IGNORECASE)
    value = re.sub(r"\b(\d+)[.,](\d+)\s*h\b", _decimal_hours_to_tts, value, flags=re.IGNORECASE)
    value = re.sub(r"\b(\d+(?:[.,]\d+)?)\s*-\s*(\d+(?:[.,]\d+)?)\s*(min|km|h|W|ppm|bpm)\b", _range_unit_to_tts, value, flags=re.IGNORECASE)
    unit_patterns = (
        (r"\b(\d+(?:[.,]\d+)?)\s*km/h\b", "kilometros por hora"),
        (r"\b(\d+(?:[.,]\d+)?)\s*W/kg\b", "vatios por kilo"),
        (r"\b(\d+(?:[.,]\d+)?)\s*(?:ppm|bpm)\b", "pulsaciones por minuto"),
        (r"\b(\d+(?:[.,]\d+)?)\s*W\b", "vatios"),
        (r"\b(\d+(?:[.,]\d+)?)\s*kcal\b", "kilocalorias"),
        (r"\b(\d+(?:[.,]\d+)?)\s*km\b", "kilometros"),
        (r"\b(\d+(?:[.,]\d+)?)\s*min\b", "minutos"),
        (r"\b(\d+(?:[.,]\d+)?)\s*h\b", "horas"),
        (r"\b(\d+(?:[.,]\d+)?)\s*kg\b", "kilos"),
        (r"\b(\d+(?:[.,]\d+)?)\s*cm\b", "centimetros"),
        (r"\b(\d+(?:[.,]\d+)?)\s*%", "por ciento"),
    )
    for pattern, unit in unit_patterns:
        value = re.sub(pattern, lambda match: f"{_number_text(match.group(1))} {unit}", value, flags=re.IGNORECASE)
    replacements = (
        (r"\bBody battery\b", "energia corporal Garmin"),
        (r"\bTraining readiness\b", "preparacion Garmin"),
        (r"\bTraining effect\b", "efecto de entrenamiento"),
        (r"\bFCmax\b", "frecuencia cardiaca maxima"),
        (r"\bFC reposo\b", "frecuencia cardiaca en reposo"),
        (r"\bFC umbral\b", "frecuencia cardiaca de umbral"),
        (r"\bFC\b", "frecuencia cardiaca"),
        (r"\bVT1\b", "umbral ventilatorio uno"),
        (r"\bVT2\b", "umbral ventilatorio dos"),
        (r"\bZ\s*1\b", "zona uno"),
        (r"\bZ\s*2\b", "zona dos"),
        (r"\bZ\s*3\b", "zona tres"),
        (r"\bZ\s*4\b", "zona cuatro"),
        (r"\bZ\s*5\b", "zona cinco"),
        (r"\bppm\b", "pulsaciones por minuto"),
        (r"\bbpm\b", "pulsaciones por minuto"),
        (r"\bW/kg\b", "vatios por kilo"),
        (r"\bW\b", "vatios"),
        (r"\bkm/h\b", "kilometros por hora"),
        (r"\bkm\b", "kilometros"),
        (r"\bkcal\b", "kilocalorias"),
        (r"\bmin\b", "minutos"),
        (r"\bh\b", "horas"),
        (r"\b10K\b", "diez kilometros"),
    )
    for pattern, replacement in replacements:
        value = re.sub(pattern, replacement, value, flags=re.IGNORECASE)
    value = re.sub(r"(\d+(?:[.,]\d+)?)\s*/\s*(\d+(?:[.,]\d+)?)", lambda match: f"{_number_text(match.group(1))} sobre {_number_text(match.group(2))}", value)
    value = re.sub(r"\b\d+(?:[.,]\d+)?\b", lambda match: _number_text(match.group(0)), value)
    value = value.replace("/", " por ")
    value = value.replace(" - ", ". ")
    value = value.replace(":", ". ")
    value = re.sub(r"\(([^)]*)\)", r", \1,", value)
    value = re.sub(r",\s*([.!?])", r"\1", value)
    value = re.sub(r"\s+", " ", value)
    return _punctuate_line(value.strip())


def _spoken_date(match: re.Match[str], iso: bool = False) -> str:
    first, month, last = (int(value) for value in match.groups())
    year, day = (first, last) if iso else (last, first)
    try:
        datetime(year, month, day)
    except ValueError:
        return match.group(0)
    months = ("enero", "febrero", "marzo", "abril", "mayo", "junio", "julio", "agosto", "septiembre", "octubre", "noviembre", "diciembre")
    return f"{_number_to_spanish(day)} de {months[month - 1]} de {_number_to_spanish(year)}"


def _apply_tts_replacements(value: str, replacements: tuple[tuple[str, str], ...]) -> str:
    for pattern, replacement in replacements:
        value = re.sub(pattern, replacement, value, flags=re.IGNORECASE)
    return value


def _append_piper_option(command: list[str], option: str, value: str) -> None:
    if value.strip():
        command.extend([option, value.strip()])


def _pace_to_tts(match: re.Match[str]) -> str:
    minutes = int(match.group(1))
    seconds = int(match.group(2))
    duration = _minutes_text(minutes)
    if seconds:
        duration += f" y {_number_to_spanish(seconds)} segundos"
    return f"{duration} por kilómetro"


def _time_to_tts(match: re.Match[str]) -> str:
    hours = int(match.group(1))
    minutes = int(match.group(2))
    return f"{_number_to_spanish(hours)} horas {_number_to_spanish(minutes)}"


def _duration_to_tts(match: re.Match[str]) -> str:
    hours = _number_text(match.group(1))
    minutes = _number_text(match.group(2))
    return f"{hours} horas y {minutes} minutos"


def _decimal_hours_to_tts(match: re.Match[str]) -> str:
    hours = int(match.group(1))
    decimal = match.group(2)
    minutes = round(float(f"0.{decimal}") * 60)
    if minutes == 0:
        return f"{_hours_text(hours)}"
    return f"{_hours_text(hours)} y {_minutes_text(minutes)}"


def _range_unit_to_tts(match: re.Match[str]) -> str:
    start = _number_text(match.group(1))
    end = _number_text(match.group(2))
    unit = match.group(3).lower()
    unit_labels = {
        "min": "minutos",
        "km": "kilometros",
        "h": "horas",
        "w": "vatios",
        "ppm": "pulsaciones por minuto",
        "bpm": "pulsaciones por minuto",
    }
    return f"{start} a {end} {unit_labels.get(unit, unit)}"


def _hours_text(value: int) -> str:
    if value == 1:
        return "una hora"
    return f"{_number_to_spanish(value)} horas"


def _minutes_text(value: int) -> str:
    if value == 1:
        return "un minuto"
    return f"{_number_to_spanish(value)} minutos"


def _number_text(raw: str) -> str:
    value = raw.strip().replace(",", ".")
    try:
        number = float(value)
    except ValueError:
        return raw
    if number.is_integer():
        return _number_to_spanish(int(number))
    integer, decimal = value.split(".", 1)
    decimal = decimal.rstrip("0") or "0"
    decimal_text = _number_to_spanish(int(decimal)) if len(decimal) <= 2 and not decimal.startswith("0") else " ".join(_number_to_spanish(int(digit)) for digit in decimal)
    return f"{_number_to_spanish(int(integer))} coma {decimal_text}"


def _number_to_spanish(value: int) -> str:
    if value < 0:
        return f"menos {_number_to_spanish(abs(value))}"
    units = {
        0: "cero",
        1: "uno",
        2: "dos",
        3: "tres",
        4: "cuatro",
        5: "cinco",
        6: "seis",
        7: "siete",
        8: "ocho",
        9: "nueve",
        10: "diez",
        11: "once",
        12: "doce",
        13: "trece",
        14: "catorce",
        15: "quince",
        16: "dieciseis",
        17: "diecisiete",
        18: "dieciocho",
        19: "diecinueve",
        20: "veinte",
        21: "veintiuno",
        22: "veintidos",
        23: "veintitres",
        24: "veinticuatro",
        25: "veinticinco",
        26: "veintiseis",
        27: "veintisiete",
        28: "veintiocho",
        29: "veintinueve",
    }
    tens_words = {
        30: "treinta",
        40: "cuarenta",
        50: "cincuenta",
        60: "sesenta",
        70: "setenta",
        80: "ochenta",
        90: "noventa",
    }
    hundreds_words = {
        100: "cien",
        200: "doscientos",
        300: "trescientos",
        400: "cuatrocientos",
        500: "quinientos",
        600: "seiscientos",
        700: "setecientos",
        800: "ochocientos",
        900: "novecientos",
    }
    if value == 100:
        return "cien"
    if value in units:
        return units[value]
    if value < 100:
        tens = value - value % 10
        units = value % 10
        if units == 0:
            return tens_words[tens]
        return f"{tens_words[tens]} y {_number_to_spanish(units)}"
    if value < 200:
        return f"ciento {_number_to_spanish(value - 100)}"
    if value < 1000:
        hundreds = value - value % 100
        remainder = value % 100
        if remainder == 0:
            return hundreds_words[hundreds]
        return f"{hundreds_words[hundreds]} {_number_to_spanish(remainder)}"
    if value < 2000:
        remainder = value - 1000
        if remainder == 0:
            return "mil"
        return f"mil {_number_to_spanish(remainder)}"
    if value < 1_000_000:
        thousands = value // 1000
        remainder = value % 1000
        prefix = f"{_number_to_spanish(thousands)} mil"
        if remainder == 0:
            return prefix
        return f"{prefix} {_number_to_spanish(remainder)}"
    return str(value)


def send_telegram_voice(chat_id: str, audio_path: Path, caption: str) -> None:
    if not TELEGRAM_BOT_TOKEN:
        raise RuntimeError("TELEGRAM_BOT_TOKEN is required to send voice responses")
    method = "sendVoice" if audio_path.suffix == ".ogg" else "sendAudio"
    field = "voice" if method == "sendVoice" else "audio"
    url = f"https://api.telegram.org/bot{TELEGRAM_BOT_TOKEN}/{method}"
    with audio_path.open("rb") as file:
        response = httpx.post(
            url,
            data={"chat_id": chat_id, "caption": caption[:1000]},
            files={field: (audio_path.name, file, "audio/ogg" if audio_path.suffix == ".ogg" else "audio/wav")},
            timeout=90,
        )
    response.raise_for_status()
    data = response.json()
    if not data.get("ok"):
        raise RuntimeError(f"Telegram {method} failed: {data}")


def call_coach(question: str, context: dict[str, Any], *, job_id: str | None = None,
               now: datetime | None = None) -> CoachRunResult:
    if not COACH_ANALYSIS_V3_ENABLED:
        return call_ollama(question, context, job_id=job_id, now=now)
    from .coach_deterministic import deterministic_response, safe_response
    try:
        structured = deterministic_response(question, compact_context(context, now=now),
            now=now or datetime.now(ZoneInfo('Europe/Madrid')), max_chars=ANSWER_MAX_CHARS)
    except ValueError as exc:
        if isinstance(exc, CoachValidationError) and context.get("week_scope") is not None:
            raise
        # V3 must never fall through to the legacy prescriptive fallback.
        structured = safe_response()
        print(json.dumps({'type': 'coach_v3_context_unresolved', 'code': 'INVALID_CONTEXT'}))
    return CoachRunResult(structured.answer, structured.model_dump(mode='json'), 'deterministic')


def call_ollama(question: str, context: dict[str, Any], *, job_id: str | None = None,
                now: datetime | None = None) -> CoachRunResult:
    from .coach_generation_pipeline import generate_validated

    structured = generate_validated(
        question, compact_context(context), generate=ollama_generate, job_id=job_id,
        timeout_seconds=OLLAMA_TIMEOUT_SECONDS, max_chars=ANSWER_MAX_CHARS, now=now,
        num_predict=OLLAMA_PLAN_NUM_PREDICT if _is_plan_question(question) else OLLAMA_NUM_PREDICT,
    )
    return CoachRunResult(answer=structured.answer,
                          structured_output=structured.model_dump(mode="json"), source="ollama")


def _validate_ollama_response(
    result: dict[str, Any],
    compact: dict[str, Any],
) -> tuple[CoachStructuredResponse, str]:
    if result.get("done_reason") == "length":
        raise ValueError("Ollama structured response was truncated")

    content = (
        (result.get("message") or {}).get("content")
        or result.get("response")
        or ""
    )
    if not str(content).strip():
        raise ValueError("Ollama returned an empty structured response")

    try:
        structured = CoachStructuredResponse.model_validate_json(content)
    except ValidationError as exc:
        raise ValueError(
            f"Invalid Ollama structured response: {exc}"
        ) from exc

    if structured.change_proposal is not None and (compact.get('extra_context') or {}).get('change_proposal_allowed_now') is not True:
        raise ValueError('Change proposal not authorized in execution context')

    planned_decisions = _planned_decisions(compact)
    if planned_decisions:
        if structured.decisions:
            raise ValueError(
                "Model must not emit decisions for planned tomorrow sessions"
            )
        structured = structured.model_copy(
            update={"decisions": planned_decisions}
        )

    validate_coach_decisions(structured, compact)

    answer = clean_answer(structured.answer)
    if is_bad_answer(answer):
        raise ValueError("Invalid natural-language answer")

    return structured, finish_coach_answer(answer, compact)


def _is_plan_question(question: str) -> bool:
    normalized = _normalize(question)
    return bool(re.search(r"\b(?:plan|semana|semanal|siete dias|dia por dia)\b", normalized))


def ollama_generate(
    messages: list[dict[str, str]],
    *,
    think: bool,
    timeout_seconds: float,
    num_predict: int | None = None,
    response_schema: dict[str, Any] | None = None,
    num_ctx: int | None = None,
) -> dict[str, Any]:
    options = {
        "temperature": 0 if response_schema else 0.2,
        "top_p": 0.9,
        "top_k": 20,
        "num_ctx": num_ctx or OLLAMA_NUM_CTX,
        "num_predict": num_predict or OLLAMA_NUM_PREDICT,
    }

    payload: dict[str, Any] = {
        "model": OLLAMA_MODEL,
        "messages": messages,
        "stream": False,
        "think": think,
        "options": options,
    }

    if response_schema:
        payload["format"] = response_schema
    response = httpx.post(
        f"{OLLAMA_URL}/api/chat",
        json=payload,
        timeout=timeout_seconds,
    )
    response.raise_for_status()
    return response.json()


def validate_coach_decisions(
    result: CoachStructuredResponse,
    compact: dict[str, Any],
) -> None:
    madrid = ZoneInfo("Europe/Madrid")
    today = datetime.now(madrid).date()
    available_sources = _available_evidence_sources(compact)

    for evidence in result.evidence:
        if evidence.source not in available_sources:
            raise ValueError(
                f"Evidence references unavailable source: {evidence.source}"
            )

    _validate_question_target(result, compact)

    # Una respuesta de una única sesión no debería
    # contener varias decisiones independientes.
    if result.response_type == "single_session":
        question_target = ((compact.get("extra_context") or {}).get("question_target") or {})
        if (
            len(result.decisions) > 1
            and question_target.get("kind") != "tomorrow"
        ):
            raise ValueError(
                "single_session cannot contain multiple decisions"
            )

    # Protección básica ante una salida absurda del modelo.
    if result.response_type == "weekly_plan":
        if len(result.decisions) > 7:
            raise ValueError(
                "weekly_plan cannot contain more than 7 decisions"
            )

    for decision in result.decisions:

        # No permitir recomendaciones para fechas ya pasadas.
        if decision.date and decision.date < today:
            raise ValueError(
                f"Decision points to past date: {decision.date}"
            )

        # Descanso no puede contener objetivos incompatibles.
        if decision.action == "rest":
            if decision.intensity not in {"rest", "recovery"}:
                raise ValueError(
                    "Rest decision has incompatible intensity"
                )

            if decision.target_pace:
                raise ValueError(
                    "Rest decision cannot contain target pace"
                )

            if decision.target_power_w:
                raise ValueError(
                    "Rest decision cannot contain target power"
                )

            if decision.distance_km not in (None, 0):
                raise ValueError(
                    "Rest decision cannot contain distance"
                )


def _question_target(
    question: str,
    compact: dict[str, Any],
) -> dict[str, Any] | None:
    if not re.search(r"\bmanana\b", _normalize(question)):
        return None

    target_date = (
        datetime.now(ZoneInfo("Europe/Madrid")).date()
        + timedelta(days=1)
    )
    training_plan = (compact.get("extra_context") or {}).get("training_plan")
    sessions = []
    for session in (training_plan or {}).get("sessions") or []:
        if str(session.get("date") or "")[:10] != target_date.isoformat():
            continue
        if session.get("status") not in (None, "planned"):
            continue
        sessions.append(
            {
                key: session.get(key)
                for key in (
                    "date",
                    "sport",
                    "session_type",
                    "duration_min",
                    "duration_max",
                    "distance_km",
                    "intensity",
                    "target_pace",
                )
                if session.get(key) is not None
            }
        )

    return {
        "kind": "tomorrow",
        "date": target_date.isoformat(),
        "sessions": sessions,
    }


def _response_schema(compact: dict[str, Any]) -> dict[str, Any]:
    schema = CoachStructuredResponse.model_json_schema()
    if (compact.get('extra_context') or {}).get('change_proposal_allowed_now') is not True:
        schema['properties']['change_proposal'] = {'type': 'null', 'default': None}
    target = ((compact.get("extra_context") or {}).get("question_target") or {})
    if target.get("kind") != "tomorrow" or not target.get("date"):
        return schema

    if target.get("sessions"):
        schema["properties"]["decisions"]["maxItems"] = 0
        return schema

    decision_schema = schema["$defs"]["CoachDecision"]
    decision_schema["properties"]["date"]["const"] = target["date"]
    required = [*decision_schema.get("required", []), "date"]
    session_types = [
        session["session_type"]
        for session in target.get("sessions") or []
        if session.get("session_type")
    ]
    if not session_types:
        decision_schema["required"] = list(dict.fromkeys(required))
        return schema

    decision_schema["properties"]["session_type"]["enum"] = list(
        dict.fromkeys(session_types)
    )
    decision_schema["required"] = [
        *required,
        "session_type",
    ]
    return schema


def _planned_decisions(compact: dict[str, Any]) -> list[CoachDecision]:
    target = ((compact.get("extra_context") or {}).get("question_target") or {})
    sessions = target.get("sessions") or []
    if target.get("kind") != "tomorrow" or not sessions:
        return []

    decisions: list[CoachDecision] = []
    for session in sessions:
        payload = {
            "action": "keep_plan",
            "source": "training_plan",
            "reason": "Sesión vigente del plan de entrenamiento.",
            "date": target["date"],
        }
        for decision_key, plan_key in (
            ("sport", "sport"),
            ("session_type", "session_type"),
            ("intensity", "intensity"),
            ("duration_min", "duration_min"),
            ("duration_max_min", "duration_max"),
            ("distance_km", "distance_km"),
            ("target_pace", "target_pace"),
        ):
            value = session.get(plan_key)
            if value is not None:
                payload[decision_key] = value
        decisions.append(CoachDecision.model_validate(payload))

    return decisions


def _validate_question_target(
    result: CoachStructuredResponse,
    compact: dict[str, Any],
) -> None:
    target = ((compact.get("extra_context") or {}).get("question_target") or {})
    sessions = target.get("sessions") or []
    if target.get("kind") != "tomorrow":
        return

    expected_count = len(sessions) if sessions else 1
    if len(result.decisions) != expected_count:
        raise ValueError(
            "Tomorrow question requires one decision per planned session"
        )

    target_date = Date.fromisoformat(str(target["date"]))
    if not sessions:
        if result.decisions[0].date != target_date:
            raise ValueError("Decision does not match target date")
        return

    for decision, planned in zip(result.decisions, sessions):
        if decision.date != target_date:
            raise ValueError("Decision does not match target date")
        if decision.action == "modify_session":
            raise ValueError(
                "modify_session cannot reproduce the training plan unchanged"
            )

        for decision_key, plan_key in (
            ("sport", "sport"),
            ("session_type", "session_type"),
            ("intensity", "intensity"),
            ("duration_min", "duration_min"),
            ("duration_max_min", "duration_max"),
            ("distance_km", "distance_km"),
            ("target_pace", "target_pace"),
        ):
            planned_value = planned.get(plan_key)
            if planned_value is None:
                continue
            if getattr(decision, decision_key) != planned_value:
                raise ValueError(
                    f"Decision {decision_key} does not match training plan: "
                    f"expected {planned_value!r}, got "
                    f"{getattr(decision, decision_key)!r}"
                )

        duration_min = planned.get("duration_min")
        duration_max = planned.get("duration_max")
        if duration_min is not None and duration_max is not None:
            if not _answer_states_duration(result.answer, duration_min, duration_max):
                expected = (
                    f"{duration_min} minutos" if duration_min == duration_max
                    else f"{duration_min} a {duration_max} minutos"
                )
                raise ValueError(
                    "Answer does not state the validated duration range: "
                    f"session_type={planned.get('session_type')!r}, "
                    f"date={target['date']}, expected {expected!r}"
                )


def _answer_states_duration(answer: str, minimum: int, maximum: int) -> bool:
    # Parse a whole numeric duration so the end of '25–35 min' cannot be
    # mistaken for a fixed '35 min' session.
    pattern = re.compile(
        r"(?<![\w.,])(?P<low>\d+(?:[.,]\d+)?)\s*"
        r"(?:(?:a|y|[-–—])\s*(?P<high>\d+(?:[.,]\d+)?)\s*)?"
        r"(?:minutos|minuto|mins|min)\b",
        re.IGNORECASE,
    )
    for match in pattern.finditer(answer):
        low = float(match['low'].replace(',', '.'))
        high = float((match['high'] or match['low']).replace(',', '.'))
        if low == minimum and high == maximum:
            return True
    return False


def _available_evidence_sources(compact: dict[str, Any]) -> set[str]:
    extra = compact.get("extra_context") or {}
    summary = extra.get("summary") or {}
    available = {"backend"}

    if any(
        value not in (None, [], {})
        for value in (
            extra.get("last_sync"),
            extra.get("generated_at"),
            extra.get("recent_activities"),
            extra.get("wellness"),
            extra.get("physiology"),
            extra.get("history"),
            *summary.values(),
        )
    ):
        available.add("garmin")

    if extra.get("training_plan"):
        available.add("training_plan")
    if extra.get("profile"):
        available.add("profile")
    if extra.get("applied_lab_tests"):
        available.add("lab_test")
    if extra.get("checkins"):
        available.add("checkin")
    if extra.get("strength_manual") or extra.get("strength_manual_current"):
        available.add("strength")
    if extra.get("wattwise_snapshot"):
        available.add("wattwise")

    wattwise_live = extra.get("wattwise_live") or {}
    if wattwise_live and wattwise_live.get("status") != "unavailable":
        available.add("wattwise")

    return available


def basic_fallback_answer(question: str, context: dict[str, Any], compact: dict[str, Any] | None = None) -> str:
    notice = "No he podido completar el análisis del modelo. Esta es una lectura básica de los datos disponibles."
    answer = deterministic_answer(question, context)
    if not answer:
        answer = fallback_answer(question, compact or compact_context(context))
    return finish_coach_answer(f"{notice}\n\n{answer}", compact or compact_context(context))


def finish_coach_answer(answer: str, compact: dict[str, Any]) -> str:
    notice = ((compact.get("extra_context") or {}).get("data_freshness") or {}).get("notice")
    if notice:
        answer = f"{notice}\n\n{answer}"
    return polish_coach_answer(answer)


def deterministic_answer(question: str, context: dict[str, Any]) -> str | None:
    if format_natural_coach is None:
        return None
    answer = format_natural_coach(
        question,
        context.get("sync"),
        context.get("profile"),
        context.get("checkins"),
        context.get("history"),
        context.get("wattwise"),
        context.get("strength_state"),
        context.get("strength_owner_id"),
        context.get("training_plan"),
    )
    return polish_coach_answer(answer) if answer else None


def polish_coach_answer(value: str, max_chars: int = ANSWER_MAX_CHARS) -> str:
    value = clean_answer(value)
    banned_starts = (
        "hola",
        "he analizado",
        "based on",
        "here is",
        "te ofrezco",
        "a continuacion",
    )
    lines = []
    for raw_line in value.splitlines():
        line = raw_line.strip(" -\t")
        if not line:
            if lines and lines[-1] != "":
                lines.append("")
            continue
        normalized = _normalize(line)
        if any(normalized.startswith(prefix) for prefix in banned_starts):
            continue
        line = _fix_unit_language(line)
        lines.append(_punctuate_line(line))
    polished = "\n".join(lines).strip()
    if not polished:
        polished = "No tengo contexto suficiente para afinar; lanza /sync y repite la pregunta."
    return trim_answer(polished, max_chars=max_chars)


def trim_answer(value: str, max_chars: int = ANSWER_MAX_CHARS) -> str:
    if len(value) <= max_chars:
        return value
    # Cut only at a complete sentence, never inside a decimal or a qualification.
    endings = [match for match in re.finditer(r"[.!?](?=\s|$)", value) if match.end() <= max_chars]
    if endings:
        return value[:endings[-1].end()].rstrip()
    return "La respuesta era demasiado larga y no contenía frases completas. Reformula la consulta para poder concretar."


def _punctuate_line(value: str) -> str:
    value = re.sub(r"^[#>*•\-]+\s*|^\d+[.)]\s+", "", value).strip()
    value = re.sub(r"[ \t]+", " ", value)
    value = re.sub(r"\s+([,;.!?])", r"\1", value)
    if value and value[-1] not in ".!?":
        value = value.rstrip(",;:") + "."
    return value


def _fix_unit_language(value: str) -> str:
    value = re.sub(r"\bHR promedio\b", "pulso medio", value, flags=re.IGNORECASE)
    value = re.sub(r"\bHR media\b", "pulso medio", value, flags=re.IGNORECASE)
    value = re.sub(r"\bpace\b", "ritmo", value, flags=re.IGNORECASE)
    return value


def clean_answer(value: str) -> str:
    value = re.sub(r"<think>.*?(?:</think>|$)", "", value, flags=re.DOTALL | re.IGNORECASE)
    value = value.replace("###", "")
    value = value.replace("**", "")
    value = value.replace("* ", "- ")
    value = re.sub(r"[\U0001F300-\U0001FAFF]", "", value)
    value = value.strip()
    return value or "No he podido generar una respuesta util con el contexto disponible."


def is_bad_answer(value: str) -> bool:
    lowered = value.lower()
    english_markers = (
        "based on the data",
        "cycling performance",
        "training effectiveness",
        "current session",
        "provided",
        "here is",
        "wellness profile",
    )
    if any(marker in lowered for marker in english_markers):
        return True
    spanish_markers = ("que", "con", "para", "hoy", "manana", "entreno", "si", "no", "ritmo", "carga")
    return sum(1 for marker in spanish_markers if marker in lowered) < 2


def fallback_answer(question: str, compact: dict[str, Any]) -> str:
    brief = compact.get("coach_brief") or {}
    sections = brief.get("sections") or []
    lines = ["Voy con lo importante:"]
    for section in sections[:3]:
        content = str(section.get("content") or "")
        for line in content.splitlines()[1:6]:
            line = line.strip()
            if line:
                lines.append(line)
        if len(lines) >= 12:
            break
    if len(lines) == 1:
        lines.append("No tengo contexto suficiente para afinar; lanza /sync y repite la pregunta.")
    if "malaga" in _normalize(question) or "maraton" in _normalize(question):
        lines.append("Para Malaga, la prioridad es no confundir bici fuerte con descanso: suma aerobica, pero tambien carga.")
    return "\n".join(lines[:14])


def compact_context(context: dict[str, Any], *, now: datetime | None = None) -> dict[str, Any]:
    now = now or datetime.now(ZoneInfo('Europe/Madrid'))
    sync = context.get("sync") or {}
    payload = sync.get("payload") or {}
    summary = payload.get("summary") or {}
    wellness = _compact_wellness(payload.get("wellness"))
    physiology = payload.get("physiology") or {}
    activities = _compact_activities(summary.get("activities") or [])

    extra_context = {
        'change_proposal_allowed_now': context.get('change_proposal_allowed_now') is True,
        'proposal_evidence_sources': context.get('proposal_evidence_sources', []),
        "current_time": now.isoformat(timespec="seconds"),
        "data_freshness": sync_freshness(sync, now=now),
        "activity_provider_status": payload.get('activity_provider_status') or {},
        "last_sync": sync.get("received_at"),
        "generated_at": payload.get("generated_at"),
        "race": payload.get("race"),
        "profile": _profile_payload(context.get("profile")),
        "training_plan": _normalize_training_plan(context.get("training_plan")),
        "summary": {
            "weekly": summary.get("weekly"),
            "runs_count_28d": summary.get("runs_count_28d"),
            "median_run_km_56d": summary.get("median_run_km_56d"),
            "runs_count_120d": summary.get("runs_count_120d"),
            "km_28d": summary.get("km_28d"),
            "km_56d": summary.get("km_56d"),
            "avg_weekly_km_8w": summary.get("avg_weekly_km_8w"),
            "longest_120d": summary.get("longest_120d"),
            "today": summary.get("today"),
            "week": summary.get("week"),
            "sports": summary.get("sports"),
            "fatigue": summary.get("fatigue"),
            "running_load": summary.get("running_load"),
            "next_workout": summary.get("next_workout"),
        },
        "recent_activities": activities,
        "wellness": wellness,
        "physiology": physiology,
        "checkins": _compact_injury_checkins(context.get("checkins")),
        "history": compact_history(context.get("history") or []),
        "history_note": "Último registro de cada día disponible; la sincronización puede tener varios registros diarios.",
        "applied_lab_tests": [item for item in (context.get("lab_tests") or []) if item.get("status") == "applied"],
        "wattwise_snapshot": context.get("wattwise"),
        "wattwise_live": context.get("wattwise_live"),
    }
    coach_brief = context.get("coach_brief") or {}
    extra_context["strength_manual"] = coach_brief.get("strength_load")
    extra_context["strength_manual_current"] = coach_brief.get("strength_load_current")
    if "week_scope" in context:
        extra_context["week_scope"] = context["week_scope"]
        extra_context["week_owner_id"] = context.get("week_owner_id")
        extra_context["week_context_status"] = context.get("week_context_status")
        extra_context["week_plans"] = context.get("week_plans")

    return {
        "coach_brief": coach_brief,
        "extra_context": extra_context,
    }


def _compact_activities(activities: list[Any]) -> list[dict[str, Any]]:
    allowed = {
        "id", "source", "source_activity_id", "date", "local_date", "started_at",
        "started_at_utc", "time_context", "name", "sport", "type",
        "source_device", "source_records", "duplicate_candidates",
        "km", "duration_s", "hours", "pace", "avg_speed_kmh", "avg_hr", "max_hr",
        "training_effect", "anaerobic_training_effect", "training_load", "provider_exercise_load",
        "calories", "elevation_gain_m", "avg_power", "normalized_power", "max_power", "running_load",
        "running_load_source", "hr_reserve_pct", "intensity_factor", "rolling_ftp", "ftp_at_activity",
        "decoupling_pct", "efficiency_factor", "lap_count", "race", "indoor", "enriched_from",
    }
    return [
        {key: value for key, value in activity.items() if key in allowed}
        for activity in activities
        if isinstance(activity, dict)
    ]


def _compact_wellness(value: Any) -> dict[str, Any]:
    """Keep the resolved v2 view for Ollama, never raw provider payloads."""
    if not isinstance(value, dict):
        return {}
    if value.get("schema_version") != 2:
        return value

    effective = value.get("effective")
    return {
        "schema_version": 2,
        "timezone": value.get("timezone"),
        "effective": effective if isinstance(effective, dict) else {},
        "provider_status": value.get('provider_status') or {},
    }


def _normalize_training_plan(value: Any) -> dict[str, Any] | None:
    if not isinstance(value, dict):
        return None

    plan = dict(value)
    sessions = []
    for source_session in value.get("sessions") or []:
        if not isinstance(source_session, dict):
            continue
        session = dict(source_session)
        if _is_intensity_label(session.get("target_pace")):
            session["target_pace"] = None
        sessions.append(session)
    plan["sessions"] = sessions
    return plan


def _is_intensity_label(value: Any) -> bool:
    return _normalize(str(value or "")).strip() in INTENSITY_LABELS


def sync_freshness(sync: dict[str, Any], now: datetime | None = None) -> dict[str, Any]:
    madrid = ZoneInfo("Europe/Madrid")
    now = now or datetime.now(madrid)
    stamp = (sync.get("payload") or {}).get("generated_at") or sync.get("received_at")
    try:
        measured = datetime.fromisoformat(str(stamp).replace("Z", "+00:00"))
        if measured.tzinfo is None:
            measured = measured.replace(tzinfo=madrid)
        measured = measured.astimezone(madrid)
        days = (now.astimezone(madrid).date() - measured.date()).days
    except (ValueError, TypeError):
        return {
            "status": "unknown", "date": None,
            "notice": "No tengo una fecha válida de sincronización para confirmar tu estado actual. Usa /sync para actualizar los datos.",
            "instruction": "Falta una fecha válida. No afirmes conocer la recuperación de hoy; pide actualizar los datos y condiciona cualquier propuesta.",
        }
    if days == 0:
        return {"status": "current", "date": measured.date().isoformat(), "notice": None,
                "instruction": "La sincronización es de hoy; comprueba también las fechas de cada medición y actividad."}
    if days < 0:
        return {"status": "future", "date": measured.date().isoformat(),
                "notice": "La fecha de los datos aparece en el futuro. Revisa la sincronización antes de usarlos para decidir el entrenamiento de hoy.",
                "instruction": "La fecha es futura. Señala la incoherencia y no afirmes conocer la recuperación actual."}
    months = ("enero", "febrero", "marzo", "abril", "mayo", "junio", "julio", "agosto", "septiembre", "octubre", "noviembre", "diciembre")
    date_label = f"{measured.day} de {months[measured.month - 1]} de {measured.year}"
    return {
        "status": "stale", "date": measured.date().isoformat(), "age_days": days,
        "notice": f"Los últimos datos de Garmin son del {date_label}. Permiten valorar ese periodo, pero no confirmar cómo estás hoy. Usa /sync para actualizarlos.",
        "instruction": f"Los datos son del {date_label}, hace {days} días. Valora el entrenamiento histórico en pasado. Para hoy pide actualizar Garmin; cualquier propuesta debe ser condicional, sin atribuir a hoy la fatiga o el sueño de ese día.",
    }


def _compact_injury_checkins(value: Any) -> list[dict[str, Any]]:
    if not isinstance(value, list):
        return []
    compact = []
    for document in value:
        if not isinstance(document, dict):
            continue
        checkin = document.get("checkin", document)
        if not isinstance(checkin, dict):
            continue
        soreness = checkin.get("soreness")
        pain = checkin.get("pain")
        if not pain and not soreness:
            continue
        compact.append(
            {
                "created_at": document.get("created_at"),
                "pain": pain,
                "soreness": soreness,
                "note": checkin.get("note"),
            }
        )
    return compact


def compact_history(history: list[dict[str, Any]]) -> list[dict[str, Any]]:
    # Repeated intraday snapshots otherwise crowd out the current evidence.
    daily = {}
    for index, item in enumerate(history):
        stamp = (item.get("payload") or {}).get("generated_at") or item.get("received_at")
        try:
            parsed = datetime.fromisoformat(str(stamp).replace("Z", "+00:00"))
            if parsed.tzinfo:
                parsed = parsed.astimezone(ZoneInfo("Europe/Madrid"))
            key = parsed.date().isoformat()
        except (ValueError, TypeError):
            key = f"undated-{index}"
        daily[key] = item
    rows = []
    for item in daily.values():
        payload = item.get("payload") or {}
        summary = payload.get("summary") or {}
        rows.append(
            {
                "received_at": item.get("received_at"),
                "generated_at": payload.get("generated_at"),
                "km_28d": summary.get("km_28d"),
                "avg_weekly_km_8w": summary.get("avg_weekly_km_8w"),
                "fatigue": summary.get("fatigue"),
                "running_load": summary.get("running_load"),
                "wellness": payload.get("wellness"),
            }
        )
    return rows


def _profile_payload(document: dict[str, Any] | None) -> dict[str, Any]:
    if not document:
        return {}
    profile = document.get("profile", document)
    return profile if isinstance(profile, dict) else {}


def _normalize(value: str) -> str:
    normalized = unicodedata.normalize("NFKD", value.lower())
    return "".join(char for char in normalized if not unicodedata.combining(char))


def complete_coach_job(job_id: str, payload: dict[str, Any]) -> dict[str, Any]:
    """Retry transport/server failures with the exact same generated response."""
    for attempt in range(3):
        try:
            return post_json(f'/ai/jobs/{job_id}/complete', payload)
        except httpx.HTTPError as exc:
            retryable = not isinstance(exc, httpx.HTTPStatusError) or exc.response.status_code >= 500
            if not retryable or attempt == 2:
                raise
    raise AssertionError('unreachable')


def late_response_details(
    job: dict[str, Any], *, now: datetime
) -> tuple[str, str | None, str | None]:
    """Return classification, complete visible note, and short spoken note."""
    if now.tzinfo is None or now.utcoffset() is None:
        raise ValueError("now must be a timezone-aware datetime")
    try:
        created_at = job_created_at(job)
    except ValueError:
        return (
            "unreliable",
            UNKNOWN_VALIDITY_PREFIX,
            "No se ha podido confirmar la vigencia temporal de esta respuesta. ",
        )

    prefix = late_response_prefix(created_at, now=now)
    if prefix is None:
        return "on_time", None, None
    if prefix.startswith(UNKNOWN_VALIDITY_PREFIX):
        return (
            "unreliable",
            prefix,
            "No se ha podido confirmar la vigencia temporal de esta respuesta. ",
        )

    timestamp = created_at.astimezone(MADRID).strftime("%d/%m/%Y %H:%M")
    spoken_note = (
        f"Respuesta tardía. Consulta del {timestamp}; "
        "la recomendación corresponde a ese momento. "
    )
    return "late", prefix, spoken_note


def _emit_coach_v4_event(event: dict[str, Any]) -> None:
    fields = (
        "job_id", "engine", "model", "route", "routing_reason", "tool_requested",
        "tool_executed", "validation", "model_calls", "cache_used", "phase_seconds",
        "job_age_seconds", "budget_threshold_seconds", "budget_threshold_source",
        "budget_remaining_seconds", "budget_total_execution_seconds", "budget_inference_seconds",
        "budget_consumed_seconds", "fallback_reason",
    )
    safe = {key: event[key] for key in fields if key in event}
    print(json.dumps({"type": "coach_v4_execution", **safe}, ensure_ascii=False))


def _fetch_v4_activity_candidates(
    job_id: str,
    start_date: Date,
    end_date_exclusive: Date,
    sport: str,
    timeout_seconds: float,
) -> dict[str, Any]:
    if not SYNC_SECRET:
        raise RuntimeError("SYNC_SECRET_UNAVAILABLE")
    params = urlencode({
        "start_date": start_date.isoformat(),
        "end_date_exclusive": end_date_exclusive.isoformat(),
        "sport": sport,
    })
    response = httpx.get(
        f"{API_URL}/ai/jobs/{quote(str(job_id), safe='')}/activities?{params}",
        headers=headers(),
        timeout=timeout_seconds,
    )
    response.raise_for_status()
    payload = response.json()
    if not isinstance(payload, dict):
        raise ValueError("ACTIVITY_RESPONSE_INVALID")
    return payload


def _maybe_run_coach_v4(
    job: dict[str, Any],
    question: str,
    v3_result: CoachRunResult,
    *,
    created_at: datetime,
) -> CoachRunResult:
    job_id = str(job.get("id") or "")
    configured_notice_seconds = parse_delay_notice_seconds(settings.coach_delay_notice_seconds)
    threshold, threshold_source = configured_deadline_seconds(
        float(configured_notice_seconds) if configured_notice_seconds is not None else 150.0,
        "COACH_DELAY_NOTICE_SECONDS" if configured_notice_seconds is not None
        else "v4_default_150s_notice_missing_or_invalid",
    )

    def skip(reason: str) -> CoachRunResult:
        _emit_coach_v4_event({
            "job_id": job_id,
            "engine": "v4.1",
            "model": OLLAMA_MODEL,
            "route": "v3",
            "routing_reason": reason,
            "tool_requested": None,
            "tool_executed": [],
            "validation": "not_run",
            "model_calls": 0,
            "cache_used": False,
            "phase_seconds": {},
            "budget_threshold_seconds": threshold,
            "budget_threshold_source": threshold_source,
            "budget_consumed_seconds": 0.0,
            "fallback_reason": None,
        })
        return v3_result

    if not COACH_V4_ENABLED:
        return v3_result
    if not COACH_ANALYSIS_V3_ENABLED:
        return skip("V3_DISABLED")
    if job.get("required_engine"):
        return skip("EXPLICIT_ENGINE_REQUIREMENT")
    if can_v3_answer_completely(question, v3_result, now=created_at):
        return skip("V3_COMPLETE_WITH_STRUCTURED_EVIDENCE")
    if not is_v4_eligible(question):
        return skip("NO_V4_CAPABILITY_FOR_QUERY")


    def model_call(messages: list[dict[str, str]], timeout: float, schema: dict[str, Any]) -> dict[str, Any]:
        return ollama_generate(
            messages,
            think=False,
            timeout_seconds=timeout,
            num_predict=V4_NUM_PREDICT,
            response_schema=schema,
            num_ctx=COACH_V4_NUM_CTX,
        )

    try:
        result = run_coach_v4(
            job_id,
            question,
            job,
            model_call=model_call,
            fetch_activities=_fetch_v4_activity_candidates,
            splits_provider=COACH_V4_SPLITS_PROVIDER,
            now=datetime.now(MADRID),
            threshold_seconds=threshold,
            threshold_source=threshold_source,
        )
    except V4Failure as exc:
        event = exc.event
        event["route"] = "fallback"
        event["routing_reason"] = "V4_TECHNICAL_FAILURE"
        event["fallback_reason"] = exc.code
        _emit_coach_v4_event(event)
        return v3_result
    except Exception:
        _emit_coach_v4_event({
            "job_id": job_id, "engine": "v4.1", "model": OLLAMA_MODEL,
            "route": "fallback", "routing_reason": "V4_UNEXPECTED_FAILURE",
            "tool_requested": None, "tool_executed": [], "validation": "unexpected_error",
            "model_calls": 0, "cache_used": False, "phase_seconds": {},
            "budget_threshold_seconds": threshold, "budget_threshold_source": threshold_source,
            "budget_consumed_seconds": 0.0, "fallback_reason": "V4_UNEXPECTED_ERROR",
        })
        return v3_result

    event = result.event
    if result.status == "skipped" or result.answer is None:
        event["route"] = "v3"
        event["routing_reason"] = result.status.upper()
        _emit_coach_v4_event(event)
        return v3_result
    event["route"] = "v4"
    event["routing_reason"] = "V3_INCOMPLETE_OR_UNSUPPORTED"
    _emit_coach_v4_event(event)
    return CoachRunResult(result.answer, None, "v4")


def _emit_coach_v5_event(event: dict[str, Any]) -> None:
    print(json.dumps({"type": "coach_v5", **event}, ensure_ascii=False, default=str))


def _maybe_run_coach_v5(
    job: dict[str, Any],
    question: str,
    context: dict[str, Any],
    *,
    created_at: datetime,
) -> CoachRunResult | None:
    """Run V5 first when enabled; return None to keep the existing V3/V4 route."""
    if not COACH_V5_ENABLED:
        return None
    job_id = str(job.get("id") or "")
    if job.get("required_engine"):
        _emit_coach_v5_event({"job_id": job_id, "route": "skip", "reason": "EXPLICIT_ENGINE_REQUIREMENT"})
        return None
    if COACH_V4_ENABLED and is_lap_question(question):
        _emit_coach_v5_event({"job_id": job_id, "route": "skip", "reason": "LAP_QUERY_FOR_V4"})
        return None
    if context.get("change_proposal_allowed_now") is True:
        _emit_coach_v5_event({"job_id": job_id, "route": "skip", "reason": "CHANGE_PROPOSAL_FLOW"})
        return None
    age = max(0.0, (datetime.now(MADRID) - created_at).total_seconds())
    budget = COACH_V5_BUDGET_SECONDS - min(age, COACH_V5_BUDGET_SECONDS)
    if budget < 20:
        _emit_coach_v5_event({"job_id": job_id, "route": "skip", "reason": "QUEUE_AGE_EXHAUSTED_BUDGET"})
        return None
    model_call = model_call_from_ollama(
        ollama_generate, num_ctx=COACH_V5_NUM_CTX, num_predict=COACH_V5_NUM_PREDICT,
    )
    try:
        result = run_coach_v5(
            question, {**context, "saved_races": load_saved_races(COACH_RACES_FILE), "goals": fetch_goals()},
            now=created_at, model_call=model_call,
            power_provider=COACH_V5_DETAILS_PROVIDER if COACH_V5_DETAILS_PROVIDER.enabled else None,
            budget_seconds=budget,
        )
    except V5Failure as exc:
        _emit_coach_v5_event({"job_id": job_id, "route": "fallback", "reason": exc.code, **exc.event})
        return None
    except Exception as exc:
        _emit_coach_v5_event({"job_id": job_id, "route": "fallback",
                              "reason": f"UNEXPECTED_{type(exc).__name__}"})
        return None
    _emit_coach_v5_event({"job_id": job_id, "route": "v5", **result.event})
    try:
        save_races(COACH_RACES_FILE, races_to_remember(result.structured_output.get("packet") or {}))
    except OSError:
        pass  # remembering races is a convenience; never fail the answer for it
    return CoachRunResult(result.answer, result.structured_output, "v5")


def process_job(job: dict[str, Any], context: dict[str, Any]) -> None:
    job_id = job["id"]
    delivery_channel = job.get("delivery_channel", "telegram")
    telegram_delivery = delivery_channel == "telegram"
    if delivery_channel not in ("telegram", "web"):
        print(json.dumps({"type": "unknown_delivery_channel", "job": job_id}))
    requirement_error = required_engine_error(
        job, v3_enabled=COACH_ANALYSIS_V3_ENABLED
    )
    if requirement_error:
        complete_coach_job(job_id, {
            "status": "failed",
            "error": requirement_error,
        })
        return
    transcript = None
    completing = False
    indicator = None
    try:
        if telegram_delivery:
            require_telegram_delivery_authorization(job_id)
            indicator = start_telegram_processing_indicator(
                str(job.get("chat_id") or "") or None, job_id
            )
        question = str(job.get("text") or "").strip()
        if job.get("document_file_id"):
            with tempfile.TemporaryDirectory(prefix="garmin-coach-lab-") as tmp:
                document_path = download_telegram_document(job, Path(tmp))
                result = parse_lab_test(document_path)
            result["source"] = {
                "name": job.get("document_name") or "prueba_esfuerzo",
                "mime_type": job.get("document_mime_type"),
                "telegram_file_id": job.get("document_file_id"),
                "telegram_unique_id": job.get("document_unique_id"),
                "caption": question,
            }
            saved = post_json("/lab-tests", result)
            answer = saved.get("message") or "Prueba de esfuerzo procesada. Revisa /ver_prueba."
            post_json(f"/ai/jobs/{job_id}/complete", {"status": "completed", "answer": answer})
            print(json.dumps({"ok": True, "job": job_id, "status": "completed", "type": "lab_test"}))
            return

        if job.get("audio_file_id"):
            with tempfile.TemporaryDirectory(prefix="garmin-coach-voice-") as tmp:
                audio_path = download_telegram_audio(str(job["audio_file_id"]), Path(tmp))
                transcript = transcribe_audio(audio_path)
            if not transcript:
                raise RuntimeError("No he podido transcribir la nota de voz")
            question = f"{question}\n{transcript}".strip()

        context = enrich_context_for_question(question, context)
        context = dict(context)
        context["wattwise_live"] = fetch_wattwise_context()
        enqueued_at = job_created_at(job)
        if COACH_ANALYSIS_V3_ENABLED:
            context = add_week_assessment_context(question, job, context, now=enqueued_at)
        coach_result = _maybe_run_coach_v5(job, question, context, created_at=enqueued_at)
        try:
            if coach_result is None:
                coach_result = call_coach(question, context, job_id=job_id, now=enqueued_at)
        except (httpx.HTTPError, ValueError) as exc:
            if COACH_ANALYSIS_V3_ENABLED:
                raise
            coach_result = CoachRunResult(
                answer=basic_fallback_answer(
                    question,
                    context,
                ),
                structured_output=None,
                source="deterministic_fallback",
            )

            print(
                json.dumps(
                    {
                        "type": "coach_fallback",
                        "job": job_id,
                        "error": str(exc) if isinstance(exc, CoachValidationError) else "GENERATION_FAILED",
                    },
                    ensure_ascii=False,
                )
            )

        if coach_result.source != "v5":
            coach_result = _maybe_run_coach_v4(
                job, question, coach_result, created_at=enqueued_at,
            )

        answer = coach_result.answer
        _timing_status, full_note, spoken_note = late_response_details(
            job,
            now=datetime.now(MADRID),
        )
        delivery_answer = f"{full_note}{answer}" if full_note else answer
        spoken_answer = f"{spoken_note}{answer}" if spoken_note else answer

        payload: dict[str, Any] = {
            "status": "completed",
            "answer": answer,
            "structured_output": coach_result.structured_output,
            "output_source": coach_result.source,
        }

        if transcript:
            payload["transcript"] = transcript

        if telegram_delivery and job.get("response_mode") == "voice" and job.get("chat_id"):
            try:
                VOICE_DIR.mkdir(parents=True, exist_ok=True)
                with tempfile.TemporaryDirectory(prefix="garmin-coach-piper-", dir=str(VOICE_DIR)) as tmp:
                    voice_path = synthesize_voice(spoken_answer, Path(tmp))
                    if not voice_path:
                        payload["response_mode"] = "text"
                    if voice_path:
                        require_telegram_delivery_authorization(job_id)
                        caption = delivery_answer
                        needs_text_backup = len(caption) > 1000
                        if needs_text_backup and spoken_note:
                            caption = f"{spoken_note.strip()} Respuesta completa en texto."
                        send_telegram_voice(str(job["chat_id"]), voice_path, caption)
                        if needs_text_backup:
                            require_telegram_delivery_authorization(job_id)
                            telegram_api(
                                "sendMessage",
                                {"chat_id": str(job["chat_id"]), "text": delivery_answer},
                            )
                        payload["answer"] = answer
                        payload["notify_telegram"] = False
                        payload["response_mode"] = "voice"
            except Exception:
                payload["answer"] = answer
                payload["response_mode"] = "text"
        completing = True
        complete_coach_job(job_id, payload)
        print(json.dumps({"ok": True, "job": job_id, "status": "completed"}))
    except Exception as exc:
        # A lost acknowledgement may hide a committed proposal. Do not overwrite
        # that completion with FAILED. An uncommitted running job remains retryable.
        if completing and isinstance(exc, httpx.HTTPError) and (
            not isinstance(exc, httpx.HTTPStatusError)
            or exc.response.status_code >= 500 or exc.response.status_code == 409
        ):
            raise
        error_payload: dict[str, Any] = {"status": "failed", "error": str(exc)[:500]}
        if transcript:
            error_payload["transcript"] = transcript
        post_json(f"/ai/jobs/{job_id}/complete", error_payload)
        raise
    finally:
        stop_telegram_processing_indicator(indicator)


def main() -> int:
    processed = 0
    for _ in range(MAX_JOBS):
        payload = get_json("/ai/jobs/next")
        job = payload.get("job")
        if not job:
            break
        process_job(job, payload.get("context") or {})
        processed += 1
    print(json.dumps({"ok": True, "processed": processed, "model": OLLAMA_MODEL}))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
