"""Coach V5: deterministic analysis packet + local model that writes the assessment.

Flow (one model call, plus at most one corrective retry):

1. Python resolves the dates and sport of the question and builds an *analysis
   packet*: the activities involved, comparisons with similar earlier sessions,
   wellness against the athlete's own 28-day baseline, acute/chronic load, FTP
   intensity, best power windows (optional Garmin detail fetch) and plan sessions.
2. The local Ollama model receives the question and the packet and writes a
   conclusion with a recommendation, in Spanish, as structured JSON.
3. Every number in the answer is checked against the packet. Ungrounded numbers
   trigger one retry with feedback; a second failure raises `V5Failure` so the
   worker falls back to the existing engines.

V5 never modifies the training plan. Plan-change requests stay on their
explicit proposal/approval flow and are skipped here.
"""
from __future__ import annotations

import json
import os
import re
import time
import unicodedata
from dataclasses import dataclass, field
from datetime import date, datetime
from pathlib import Path
from typing import Any, Callable, Protocol
from zoneinfo import ZoneInfo

from pydantic import BaseModel, Field, ValidationError

from .coach_analytics import (
    activity_day,
    activity_facts,
    best_power_windows,
    compare_with_similar,
    load_summary,
    recovery_status,
    wellness_series,
)
from .coach_intent import DateResolutionScope, InvalidDateError, resolve_dates

MADRID = ZoneInfo("Europe/Madrid")
MAX_TARGET_ACTIVITIES = 3
MAX_WEEK_DAYS = 14
ANSWER_MAX_CHARS = 2200


def v5_enabled() -> bool:
    return os.getenv("COACH_V5_ENABLED", "").strip().lower() in {"1", "true", "on"}


class V5Failure(RuntimeError):
    def __init__(self, code: str, event: dict[str, Any] | None = None):
        super().__init__(code)
        self.code = code
        self.event = event or {}


class V5Answer(BaseModel):
    answer: str = Field(min_length=20, max_length=ANSWER_MAX_CHARS)
    confidence: str = Field(pattern="^(alta|media|baja)$")
    missing_data: list[str] = Field(default_factory=list, max_length=6)


@dataclass
class V5Result:
    answer: str
    structured_output: dict[str, Any]
    event: dict[str, Any] = field(default_factory=dict)


class PowerSamplesProvider(Protocol):
    def get_power_samples(self, activity_id: str, *, timeout_seconds: float) -> list[tuple[float, float]]:
        ...


ModelCall = Callable[[list[dict[str, str]], float, dict[str, Any]], dict[str, Any]]


# --------------------------------------------------------------------------- question parsing

def _normalize(text: str) -> str:
    return "".join(ch for ch in unicodedata.normalize("NFKD", text.lower()) if not unicodedata.combining(ch))


_SPORT_PATTERNS = (
    ("cycling", r"\b(?:bici\w*|ciclis\w*|gravel|mtb|rodillo|zwift|ciclismo|pedal\w*)\b"),
    ("swimming", r"\b(?:nad\w+|natacion|piscina)\b"),
    ("strength", r"\b(?:fuerza|gimnasio|gym|pesas)\b"),
    ("running", r"\b(?:corr\w+|running|rodaje|trote|series|carrera a pie|tirada)\b"),
)


def detect_sport(question: str) -> str | None:
    normalized = _normalize(question)
    for sport, pattern in _SPORT_PATTERNS:
        if re.search(pattern, normalized):
            return sport
    # "carrera" alone is ambiguous (a race or a run). Treat it as running only
    # when no other sport was named.
    if re.search(r"\bcarrera\b", normalized):
        return "running"
    return None


_CHANGE_REQUEST = re.compile(
    r"\b(?:cambia|cambiame|modifica|mueve|sustituye|reemplaza|quita|anade|crea)\b.*\b(?:plan|sesion|entreno)\b")
_POWER_CURVE = re.compile(r"\b(?:sostenid\w*|mejor(?:es)? (?:esfuerzo|potencia)|curva de potencia|"
                          r"\d+\s*(?:min|minutos)\b.*potencia|potencia.*\d+\s*(?:min|minutos)\b|ftp)")


_LAP_QUESTION = re.compile(r"\b(?:parcial\w*|vueltas?|laps?|splits?|kilometro mas rapido|km mas rapido)\b")


def is_lap_question(question: str) -> bool:
    """Lap/split questions are answered by V4.1, which reads Garmin laps."""
    return bool(_LAP_QUESTION.search(_normalize(question)))


def is_change_request(question: str) -> bool:
    return bool(_CHANGE_REQUEST.search(_normalize(question)))


def wants_power_curve(question: str) -> bool:
    return bool(_POWER_CURVE.search(_normalize(question)))


# --------------------------------------------------------------------------- packet

def _payload(context: dict[str, Any]) -> dict[str, Any]:
    return ((context.get("sync") or {}).get("payload") or {})


def _activities(context: dict[str, Any]) -> list[dict[str, Any]]:
    summary = _payload(context).get("summary") or {}
    return [item for item in summary.get("activities") or [] if isinstance(item, dict)]


def _ftp(context: dict[str, Any]) -> float | None:
    ftp = ((_payload(context).get("physiology") or {}).get("cycling_ftp") or {})
    for key in ("ftp", "watts"):
        value = ftp.get(key)
        if isinstance(value, (int, float)) and not isinstance(value, bool) and value > 0:
            return float(value)
    return None


def _plan_sessions(context: dict[str, Any], days: set[date]) -> list[dict[str, Any]]:
    plan = context.get("training_plan")
    if not isinstance(plan, dict):
        return []
    sessions = []
    for session in plan.get("sessions") or []:
        if not isinstance(session, dict):
            continue
        when = activity_day(session)
        if when in days:
            sessions.append({key: session[key] for key in (
                "date", "sport", "title", "type", "description", "duration_min", "distance_km",
                "intensity", "status") if session.get(key) not in (None, "")})
    return sessions


def resolve_scope(question: str, context: dict[str, Any], now: datetime) -> tuple[list[date], str]:
    """Dates the question is about, and how they were chosen."""
    try:
        resolved = list(resolve_dates(question, now=now, scope=DateResolutionScope.OBSERVED))
    except InvalidDateError as exc:
        raise V5Failure("INVALID_DATE") from exc
    today = now.astimezone(MADRID).date()
    resolved = sorted({day for day in resolved if day <= today})
    if resolved:
        return resolved[-MAX_WEEK_DAYS:], "explicit"
    sport = detect_sport(question)
    days = [activity_day(item) for item in _activities(context)
            if (sport is None or item.get("sport") == sport)]
    days = [day for day in days if day and day <= today]
    if days:
        return [max(days)], "latest_activity"
    return [today], "today"


def build_packet(question: str, context: dict[str, Any], *, now: datetime,
                 power_provider: PowerSamplesProvider | None = None,
                 deadline: float | None = None) -> dict[str, Any]:
    now = now.astimezone(MADRID)
    days, how = resolve_scope(question, context, now)
    sport = detect_sport(question)
    activities = _activities(context)
    ftp = _ftp(context)
    wellness_now = _payload(context).get("wellness")
    series = wellness_series(context.get("history") or [], wellness_now, now.date())
    focus_day = days[-1]
    notes: list[str] = []

    on_days = [item for item in activities if activity_day(item) in set(days)]
    targets = [item for item in on_days if sport is None or item.get("sport") == sport]
    if sport and on_days and not targets:
        notes.append(f"No hay actividades de {sport} en las fechas pedidas; se muestran las de otros deportes.")
        targets = on_days
    targets.sort(key=lambda item: (activity_day(item) or date.min, str(item.get("started_at") or "")))

    packet: dict[str, Any] = {
        "current_time": now.isoformat(timespec="minutes"),
        "question_scope": {"dates": [day.isoformat() for day in days], "chosen_by": how,
                           "sport": sport},
        "athlete": {"ftp_w": int(ftp) if ftp else None,
                    "race": _payload(context).get("race") or None},
    }

    week_mode = len(days) > 1
    if week_mode:
        packet["activities"] = [activity_facts(item, ftp) for item in targets]
    else:
        detailed = []
        for item in targets[-MAX_TARGET_ACTIVITIES:]:
            facts = activity_facts(item, ftp)
            facts["comparison_with_similar_sessions"] = compare_with_similar(item, activities, ftp)
            detailed.append(facts)
        packet["activities"] = detailed
    if not targets:
        notes.append("No hay actividades registradas en las fechas pedidas.")

    if wants_power_curve(question):
        packet["best_power"] = _best_power(targets, power_provider, deadline, notes)

    packet["recovery"] = recovery_status(series, focus_day)
    if packet["recovery"]["overall"] == "not_assessable":
        known = sum(1 for day in series if day < focus_day)
        notes.append(f"Solo hay {known} días previos de bienestar; la línea base necesita al menos 7.")
    packet["load"] = load_summary(activities, focus_day, wellness_now)
    packet["plan_sessions"] = _plan_sessions(context, set(days))
    packet["data_notes"] = notes
    return packet


def _best_power(targets: list[dict[str, Any]], provider: PowerSamplesProvider | None,
                deadline: float | None, notes: list[str]) -> list[dict[str, Any]]:
    rides = [item for item in targets if item.get("sport") == "cycling"]
    if not rides:
        notes.append("La curva de potencia solo se calcula para actividades de ciclismo.")
        return []
    if provider is None:
        notes.append("La lectura segundo a segundo de Garmin está desactivada; no se puede calcular la mejor potencia por duración.")
        return []
    results = []
    for ride in rides[-MAX_TARGET_ACTIVITIES:]:
        if ride.get("source") != "garmin" or not ride.get("id"):
            notes.append(f"La actividad {ride.get('name')} no viene de Garmin; no hay datos de potencia segundo a segundo.")
            continue
        remaining = (deadline - time.monotonic()) if deadline else 20.0
        if remaining < 5:
            notes.append("No quedó tiempo para leer la potencia segundo a segundo.")
            break
        try:
            samples = provider.get_power_samples(str(ride["id"]), timeout_seconds=min(20.0, remaining - 3))
        except Exception as exc:  # provider errors must not break the answer
            notes.append(f"No se pudo leer la potencia detallada de Garmin ({type(exc).__name__}).")
            continue
        best = best_power_windows(samples)
        if best:
            results.append({"activity_id": ride.get("id"), "date": (activity_day(ride) or date.min).isoformat(),
                            "best_mean_power_w": best})
        else:
            notes.append(f"La actividad {ride.get('name')} no tiene registro de potencia.")
    return results


def _prune(value: Any) -> Any:
    if isinstance(value, dict):
        return {k: _prune(v) for k, v in value.items() if v not in (None, [], {}, "")}
    if isinstance(value, list):
        return [_prune(v) for v in value]
    return value


# --------------------------------------------------------------------------- prompt

SYSTEM_PROMPT = """Eres un entrenador de resistencia (carrera y ciclismo) que habla en español de España.
Recibes una pregunta del atleta y un PAQUETE de análisis en JSON calculado por el sistema.

Reglas:
- Usa SOLO las cifras del paquete. No inventes ni calcules cifras nuevas; si una cifra no está, di que falta.
- Empieza con la respuesta directa a la pregunta en una frase.
- Después interpreta: compara con sus sesiones similares y con su línea base personal, y explica qué significa.
- Termina con una conclusión clara y una recomendación práctica para los próximos días.
- Si "recovery.overall" es "not_assessable" o faltan datos, dilo en una frase y baja la confianza, pero da igualmente la mejor conclusión posible con lo que hay.
- Si el atleta pide una puntuación (por ejemplo de 1 a 5), dala y justifícala con las cifras.
- No des consejos médicos. Si ves señales de sobrecarga (pulso en reposo alto y VFC baja varios días), recomienda consultar a un profesional.
- No propongas cambios en el plan guardado: puedes sugerir, pero el cambio lo aprueba el atleta en su flujo.
- Tono directo, sin halagos. Máximo 220 palabras. Sin tablas ni Markdown complejo.

Glosario del paquete: avg_hr pulso medio; max_hr pulso máximo; avg_power_w potencia media; max_power_w potencia máxima;
normalized_power_w potencia normalizada; intensity_factor potencia normalizada / FTP; watts_per_beat vatios por latido
(eficiencia, más es mejor); metres_per_beat metros por latido; delta_pct diferencia en % frente a la mediana de sesiones
similares; recovery.metrics.*.position above/below/usual frente a su rango habitual (p25–p75) de 28 días;
acute_chronic_ratio carga 7 días / media semanal de 28 días (0,8–1,2 habitual, >1,5 muy alta);
zepp_atl/ctl/tsb fatiga, forma y balance según Zepp; best_mean_power_w mejor potencia media por duración.

Responde SOLO con JSON: {"answer": "...", "confidence": "alta|media|baja", "missing_data": ["..."]}"""


RESPONSE_SCHEMA = {
    "type": "object",
    "properties": {
        "answer": {"type": "string"},
        "confidence": {"type": "string", "enum": ["alta", "media", "baja"]},
        "missing_data": {"type": "array", "items": {"type": "string"}},
    },
    "required": ["answer", "confidence", "missing_data"],
}


def build_messages(question: str, packet: dict[str, Any]) -> list[dict[str, str]]:
    return [
        {"role": "system", "content": SYSTEM_PROMPT},
        {"role": "user", "content": "PREGUNTA:\n" + question.strip() + "\n\nPAQUETE:\n"
         + json.dumps(_prune(packet), ensure_ascii=False, separators=(",", ":"))},
    ]


# --------------------------------------------------------------------------- grounding

_DATE = re.compile(r"\b\d{4}-\d{2}-\d{2}\b|\b\d{1,2}/\d{1,2}(?:/\d{2,4})?\b")
_CLOCK = re.compile(r"\b\d{1,2}:\d{2}\b")
_NUMBER = re.compile(r"(?<![\w.])\d+(?:[.,]\d+)?(?![\w])")
_MONTH_DAY = re.compile(r"\b\d{1,2}\s+de\s+(?:enero|febrero|marzo|abril|mayo|junio|julio|agosto|"
                        r"septiembre|setiembre|octubre|noviembre|diciembre)\b", re.IGNORECASE)


def _numbers(text: str) -> list[float]:
    values = []
    for raw in _NUMBER.findall(text):
        try:
            values.append(float(raw.replace(",", ".")))
        except ValueError:
            continue
    return values


def ungrounded_numbers(answer: str, packet: dict[str, Any], question: str) -> list[str]:
    """Numbers in the answer that appear neither in the packet nor in the question."""
    source = json.dumps(packet, ensure_ascii=False)
    clocks_allowed = set(_CLOCK.findall(source)) | set(_CLOCK.findall(question))
    allowed = _numbers(_DATE.sub(" ", source)) + _numbers(question)
    # Day numbers of the dates in scope may be written as "9 de diciembre".
    for day_text in packet.get("question_scope", {}).get("dates", []):
        allowed.append(float(day_text[8:10]))
        allowed.append(float(day_text[:4]))
    # Durations may be written as "1 h 30 min".
    for minutes in re.findall(r'"(?:duration_min|minutes_7d)":\s*(\d+(?:\.\d+)?)', source):
        total = round(float(minutes))
        allowed.extend([float(total // 60), float(total % 60), round(total / 60, 1)])
    text = _DATE.sub(" ", answer)
    problems = []
    for clock in _CLOCK.findall(text):
        if clock not in clocks_allowed:
            problems.append(clock)
    text = _CLOCK.sub(" ", text)
    text = _MONTH_DAY.sub(" ", text)
    for value in _numbers(text):
        if value <= 10 and value == int(value):
            continue  # scales (1-5), counts of days or sessions
        if any(abs(value - ref) <= max(0.06, abs(ref) * 0.006) or value == round(ref)
               or value == round(ref, 1) or value == abs(round(ref)) for ref in allowed):
            continue
        problems.append(f"{value:g}")
    return problems


# --------------------------------------------------------------------------- run

def _content(response: dict[str, Any]) -> str:
    if response.get("done_reason") == "length":
        raise V5Failure("MODEL_TRUNCATED")
    return str((response.get("message") or {}).get("content") or response.get("response") or "")


def run_coach_v5(question: str, context: dict[str, Any], *, now: datetime, model_call: ModelCall,
                 power_provider: PowerSamplesProvider | None = None,
                 budget_seconds: float = 100.0) -> V5Result:
    started = time.monotonic()
    deadline = started + budget_seconds
    event: dict[str, Any] = {"engine": "v5", "model_calls": 0, "phase_seconds": {}}
    if is_change_request(question):
        raise V5Failure("PLAN_CHANGE_REQUEST", event)
    packet = build_packet(question, context, now=now, power_provider=power_provider, deadline=deadline)
    event["phase_seconds"]["packet"] = round(time.monotonic() - started, 3)
    event["scope"] = packet["question_scope"]
    messages = build_messages(question, packet)
    last_problem = "NOT_RUN"
    for attempt in range(2):
        remaining = deadline - time.monotonic()
        if remaining < 8:
            raise V5Failure("BUDGET_EXHAUSTED", event)
        call_started = time.monotonic()
        try:
            response = model_call(messages, remaining - 2, RESPONSE_SCHEMA)
        except V5Failure:
            raise
        except Exception as exc:
            raise V5Failure(f"MODEL_ERROR_{type(exc).__name__}", event) from exc
        event["model_calls"] += 1
        event["phase_seconds"][f"model_{attempt + 1}"] = round(time.monotonic() - call_started, 3)
        content = _content(response)
        try:
            parsed = V5Answer.model_validate_json(content)
        except ValidationError:
            last_problem = "INVALID_JSON"
            messages = messages + [
                {"role": "assistant", "content": content[:4000]},
                {"role": "user", "content": "La respuesta no era JSON válido con answer, confidence y missing_data. Repite la respuesta en ese formato."},
            ]
            continue
        problems = ungrounded_numbers(parsed.answer, packet, question)
        if problems:
            last_problem = "UNGROUNDED_NUMBERS"
            event["ungrounded"] = problems[:10]
            messages = messages + [
                {"role": "assistant", "content": content[:4000]},
                {"role": "user", "content": "Estas cifras no están en el paquete: " + ", ".join(problems[:10])
                 + ". Reescribe la respuesta usando solo cifras del paquete, sin perder la conclusión."},
            ]
            continue
        answer = parsed.answer.strip()
        event["validation"] = "passed"
        event["budget_consumed_seconds"] = round(time.monotonic() - started, 3)
        structured = {"engine": "v5", "confidence": parsed.confidence,
                      "missing_data": parsed.missing_data, "packet": _prune(packet)}
        return V5Result(answer=answer, structured_output=structured, event=event)
    event["validation"] = last_problem
    raise V5Failure(last_problem, event)


# --------------------------------------------------------------------------- Garmin detail provider

class GarminActivityDetailsProvider:
    """Read per-sample power from Garmin Connect, only when explicitly enabled.

    Uses the activity id of Garmin-sourced activities from the synced summary, so no
    cross-provider identity matching is needed. Tokens stay in the local token store.
    """

    def __init__(self, *, token_store: Path | None = None, enabled: bool | None = None):
        self.token_store = token_store or Path(os.getenv("GARMINTOKENS", "~/.garminconnect")).expanduser()
        self.enabled = enabled if enabled is not None else (
            os.getenv("COACH_V5_GARMIN_DETAILS_ENABLED", "").strip().lower() in {"1", "true", "on"})
        self._client = None

    def get_power_samples(self, activity_id: str, *, timeout_seconds: float) -> list[tuple[float, float]]:
        if not self.enabled:
            raise RuntimeError("GARMIN_DETAILS_DISABLED")
        if not re.fullmatch(r"\d{5,20}", activity_id):
            raise ValueError("GARMIN_ACTIVITY_ID_INVALID")
        if self._client is None:
            if not self.token_store.exists():
                raise RuntimeError("GARMIN_TOKEN_STORE_UNAVAILABLE")
            from garminconnect import Garmin

            client = Garmin(retry_attempts=0)
            client.username = None
            client.password = None
            client.login(str(self.token_store))
            self._client = client
        details = self._client.get_activity_details(activity_id, maxchart=100000, maxpoly=0)
        return parse_power_samples(details)


def parse_power_samples(details: Any) -> list[tuple[float, float]]:
    if not isinstance(details, dict):
        return []
    index: dict[str, int] = {}
    for descriptor in details.get("metricDescriptors") or []:
        if isinstance(descriptor, dict) and isinstance(descriptor.get("metricsIndex"), int):
            index[str(descriptor.get("key"))] = descriptor["metricsIndex"]
    power_index = index.get("directPower")
    time_key = next((key for key in ("sumElapsedDuration", "sumDuration", "directTimestamp") if key in index), None)
    if power_index is None or time_key is None:
        return []
    time_index = index[time_key]
    scale = 1000.0 if time_key == "directTimestamp" else 1.0
    samples = []
    origin = None
    for row in details.get("activityDetailMetrics") or []:
        metrics = row.get("metrics") if isinstance(row, dict) else None
        if not isinstance(metrics, list) or max(power_index, time_index) >= len(metrics):
            continue
        t, p = metrics[time_index], metrics[power_index]
        if not isinstance(t, (int, float)) or not isinstance(p, (int, float)):
            continue
        t = float(t) / scale
        origin = t if origin is None else origin
        samples.append((t - origin, float(p)))
    return samples


def model_call_from_ollama(generate: Callable[..., dict[str, Any]], *, num_ctx: int, num_predict: int) -> ModelCall:
    def call(messages: list[dict[str, str]], timeout: float, schema: dict[str, Any]) -> dict[str, Any]:
        return generate(messages, think=False, timeout_seconds=timeout, num_predict=num_predict,
                        response_schema=schema, num_ctx=num_ctx)
    return call
