"""Opt-in V4 interpreter and guarded read-only activity/split tools."""
from __future__ import annotations

import math
import os
import re
import time
import unicodedata
from dataclasses import dataclass
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Callable, Literal, Protocol
from zoneinfo import ZoneInfo

import httpx
from pydantic import BaseModel, ConfigDict, Field, ValidationError

from .coach_intent import (
    ActivityMetric,
    CoachIntent,
    DateResolutionScope,
    InvalidDateError,
    resolve_dates,
    resolve_intent,
)
from .coach_job_time import job_created_at
from .coach_splits import normalize_garmin_splits


V4_DEADLINE_DEFAULT_SECONDS = 150
V4_MAX_INFERENCE_SECONDS = 45
V4_POST_INFERENCE_RESERVE_SECONDS = 30
V4_DELIVERY_RESERVE_SECONDS = 15
V4_MAX_DATE_RANGE_DAYS = 31
V4_MAX_TOOL_CALLS = 2
V4_NUM_PREDICT = 320
V4_NUM_CTX_DEFAULT = 8192

ToolName = Literal[
    "search_activities", "activity_detail", "list_laps", "fastest_lap",
    "slowest_lap", "lap_detail", "garmin_best_by_distance",
]
RequestedMetric = Literal[
    "distance", "duration", "speed", "pace",
    "avg_hr", "max_hr", "avg_power", "max_power", "normalized_power",
]


class V4ToolCall(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)

    tool: ToolName | None
    temporal_expression: str | None = Field(max_length=100)
    sport: Literal["running", "cycling"] | None
    activity_ref: str | None = Field(max_length=80)
    lap_index: int | None = Field(ge=1, le=999)
    activity_start_time: str | None = Field(default=None, max_length=8)
    distance_m: int | None = Field(ge=100, le=100000)
    include_incomplete: bool
    include_all_durations: bool
    requested_metrics: list[RequestedMetric] = Field(max_length=5)


class V4ActivitySelection(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)

    activity_ref: str | None = Field(max_length=80)
    needs_clarification: bool


@dataclass(frozen=True)
class V4Budget:
    threshold_seconds: float
    job_age_seconds: float
    remaining_deadline_seconds: float
    total_execution_seconds: float
    inference_seconds: float
    can_run: bool
    reason: str | None = None


@dataclass(frozen=True)
class V4Result:
    answer: str | None
    tool: str | None
    status: str
    event: dict[str, Any]


class V4Failure(RuntimeError):
    def __init__(self, code: str, event: dict[str, Any]):
        super().__init__(code)
        self.code = code
        self.event = event


class SplitsProvider(Protocol):
    def get_splits(self, activity: dict[str, Any], *, timeout_seconds: float) -> dict[str, Any]: ...


def _normalize(text: str) -> str:
    text = unicodedata.normalize("NFKD", text.lower())
    return " ".join("".join(char for char in text if not unicodedata.combining(char)).split())


def _has_exact_expression(question: str, expression: str) -> bool:
    normalized_question = _normalize(question)
    normalized_expression = _normalize(expression).strip()
    if not normalized_expression:
        return False
    return re.search(
        rf"(?<!\w){re.escape(normalized_expression)}(?!\w)", normalized_question,
    ) is not None


_RAW_PART_OF_DAY_PATTERN = re.compile(
    r"\b(?:por|de|en|durante|a)\s+la\s+(?:mañana|manana|tarde|noche)\b", re.IGNORECASE,
)


def _resolve_literal_dates(expression: str, now: datetime) -> list[date]:
    # A part of day ("de la mañana") qualifies the activity, not the date: without this,
    # "mañana" would also be read as tomorrow.
    expression = " ".join(_RAW_PART_OF_DAY_PATTERN.sub(" ", expression).split())
    if not expression:
        raise InvalidDateError("temporal expression has no date")
    candidates = [expression]
    candidate = expression
    for _ in range(3):
        stripped = re.sub(
            r"^(?:durante|desde|en|el|la|del|de)\s+", "", candidate,
            count=1, flags=re.IGNORECASE,
        )
        if stripped == candidate:
            break
        candidate = stripped
        candidates.append(candidate)
    for candidate in candidates:
        try:
            dates = resolve_dates(candidate, now=now, scope=DateResolutionScope.OBSERVED)
        except (InvalidDateError, TypeError, ValueError):
            continue
        if dates:
            return list(dates)
    raise InvalidDateError("temporal expression could not be resolved")


def _sport_from_question(normalized_question: str) -> str | None:
    running_terms = ("carrera", "carreras", "correr", "running", "run", "corriendo", "rodaje", "rodajes")
    cycling_terms = ("ciclismo", "bicicleta", "bici", "cycling", "bike", "pedalear", "ciclista")
    running = any(re.search(rf"(?<!\w){re.escape(term)}(?!\w)", normalized_question) for term in running_terms)
    cycling = any(re.search(rf"(?<!\w){re.escape(term)}(?!\w)", normalized_question) for term in cycling_terms)
    if running == cycling:
        return None
    return "running" if running else "cycling"


_CLOCK_PATTERN = re.compile(r"(?<![\w:])([01]?\d|2[0-3])[:h]([0-5]\d)(?!\w|:\d)")
_SPOKEN_HOUR_PATTERN = re.compile(
    r"\b(?:a|de|desde)\s+las?\s+([01]?\d|2[0-3])(?:\s*(?:h|horas))?(?!\w|[:.,]\d)"
    r"(?!\s*(?:vueltas?|parciales?|laps?|series|repeticiones|km|kilometros?|metros|minutos?|segundos?|veces)\b)"
)


def _start_times_from_question(normalized_question: str) -> set[str]:
    """Literal activity start times written in the question, as HH:MM."""
    times = {f"{int(h):02d}:{m}" for h, m in _CLOCK_PATTERN.findall(normalized_question)}
    without_clock = _CLOCK_PATTERN.sub(" ", normalized_question)
    times.update(f"{int(h):02d}:00" for h in _SPOKEN_HOUR_PATTERN.findall(without_clock))
    return times


def _normalize_model_time(value: str) -> str | None:
    match = re.fullmatch(r"\s*([01]?\d|2[0-3]):([0-5]\d)(?::00)?\s*", value)
    return f"{int(match.group(1)):02d}:{match.group(2)}" if match else None


def _local_start_time(activity: dict[str, Any]) -> str | None:
    raw = activity.get("started_at")
    if not isinstance(raw, str):
        return None
    try:
        started = datetime.fromisoformat(raw)
    except ValueError:
        return None
    if started.tzinfo is None:
        return None
    return started.astimezone(ZoneInfo("Europe/Madrid")).strftime("%H:%M")


# Local start-time windows used only to tell apart activities of the same day.
_PART_OF_DAY = {"manana": (5, 14), "tarde": (14, 21), "noche": (21, 29)}
_PART_OF_DAY_TEXT = {"manana": "por la mañana", "tarde": "por la tarde", "noche": "por la noche"}
_PART_OF_DAY_PATTERN = re.compile(r"\b(?:por|de|en|durante|a)\s+la\s+(manana|tarde|noche)\b")


def _part_of_day_from_question(normalized_question: str) -> str | None:
    parts = set(_PART_OF_DAY_PATTERN.findall(normalized_question))
    return next(iter(parts)) if len(parts) == 1 else None


def _in_part_of_day(activity: dict[str, Any], part: str) -> bool:
    local = _local_start_time(activity)
    if local is None:
        return False
    hour = int(local[:2])
    start, end = _PART_OF_DAY[part]
    return start <= hour < end or start <= hour + 24 < end


def _lap_index_from_question(normalized_question: str, temporal_expression: str) -> int | None:
    date_phrase = _normalize(temporal_expression)
    question_without_date = re.sub(re.escape(date_phrase), " ", normalized_question, count=1)
    question_without_date = _SPOKEN_HOUR_PATTERN.sub(" ", _CLOCK_PATTERN.sub(" ", question_without_date))
    ordinal = {
        "primera": 1, "primer": 1, "segunda": 2, "segundo": 2,
        "tercera": 3, "tercer": 3, "cuarta": 4, "cuarto": 4,
        "quinta": 5, "quinto": 5,
    }
    numeric = re.search(r"\b(?:vuelta|lap|parcial)\s*(?:numero\s*)?#?\s*(\d{1,3})\b", question_without_date)
    if numeric is None:
        numeric = re.search(
            r"\b(?:vuelta|lap|parcial)\b.{0,32}?\b(?:numero\s*)?#?\s*(\d{1,3})\b",
            question_without_date,
        )
    if numeric:
        return int(numeric.group(1))
    for word, value in ordinal.items():
        if re.search(rf"\b{word}\s+(?:vuelta|lap|parcial)\b|\b(?:vuelta|lap|parcial)\s+{word}\b", question_without_date):
            return value
    return None


# "Last" and "second to last" are resolved by Python once the lap list is known.
_RELATIVE_LAP_PATTERNS = (
    (-2, re.compile(r"\bpenultim[oa]\s+(?:vuelta|lap|parcial)\b|\b(?:vuelta|lap|parcial)\s+penultim[oa]\b")),
    (-1, re.compile(r"\bultim[oa]\s+(?:vuelta|lap|parcial)\b|\b(?:vuelta|lap|parcial)\s+(?:ultim[oa]|final)\b")),
)


def _relative_lap_from_question(normalized_question: str) -> int | None:
    matches = [position for position, pattern in _RELATIVE_LAP_PATTERNS if pattern.search(normalized_question)]
    return matches[0] if len(matches) == 1 else None


def _lap_index_at(normalized: dict[str, Any], position: int) -> int | None:
    """Index of the lap counted from the end, only when the lap list is complete."""
    integrity = normalized["integrity"]
    if not integrity["lap_count_matches"] or not integrity["indices_complete"]:
        return None
    indices = sorted(lap["lap_index"] for lap in normalized["laps"])
    return indices[position] if len(indices) >= -position else None


def can_v3_answer_completely(
    question: str, result: Any, *, now: datetime,
) -> bool:
    """Require structured intent, metric and matching evidence before keeping V3."""
    if getattr(result, "source", None) != "deterministic":
        return False
    payload = getattr(result, "structured_output", None)
    if not isinstance(payload, dict):
        return False
    try:
        resolution = resolve_intent(question, now=now)
    except (TypeError, ValueError):
        return False
    if len(resolution.components) != 1:
        return False
    component = resolution.components[0]
    if component.intent in {CoachIntent.CLARIFY, CoachIntent.MIXED}:
        return False
    if component.sport is None or len(component.observed_dates) != 1:
        return False

    normalized = _normalize(question)
    if re.search(r"\b(?:parcial|vuelta|lap|split|intervalo|tramo continuo)\b", normalized):
        return False
    if component.metric is ActivityMetric.MAX_HR:
        required_code = "ACTIVITY_METRIC_VALUE"
    elif re.search(r"\b(?:ritmo|pace)\b", normalized):
        required_code = "PACE_BLOCKS_NOT_COMPARABLE"
    else:
        return False

    if payload.get("response_type") != "information" or not isinstance(payload.get("evidence"), list):
        return False
    decisions = payload.get("decisions")
    if not isinstance(decisions, list) or not decisions:
        return False
    if any(not isinstance(item, dict) or item.get("action") == "ask_user" for item in decisions):
        return False
    target_date = component.observed_dates[0].isoformat()
    return any(
        isinstance(item, dict)
        and item.get("source") in {"garmin", "strava", "zepp"}
        and item.get("date") == target_date
        and isinstance(item.get("fact"), str)
        and item["fact"].startswith(required_code + ":")
        for item in payload["evidence"]
    )


def is_v4_eligible(question: str) -> bool:
    """Fast deterministic scope gate; the model still interprets the request."""
    normalized = _normalize(question)
    if re.search(r"\b(?:plan(?:es)?|semana de entrenamientos?|recomiend|que entreno|cambia|modifica)\b", normalized):
        return False
    # Explicit listing requests over plural activity nouns ("busca mis carreras ...").
    if re.search(
        r"\b(?:busca|buscar|lista|listar|muestra|muestrame|ensename|enumera)\b.{0,40}"
        r"\b(?:carreras|salidas|rodajes|entrenamientos|sesiones)\b",
        normalized,
    ):
        return True
    return bool(re.search(
        r"\b(?:parcial(?:es)?|vuelta(?:s)?|lap(?:s)?|split(?:s)?|ritmos?|pace|km|kilometros?|distancias?|"
        r"duracion(?:es)?|pulso|frecuencia cardiaca|potencia|velocidad(?:es)?|actividad(?:es)?|"
        r"salidas?|tramos?|segmentos?|continuo|mejor marca)\b",
        normalized,
    ))


def _is_continuous_segment_question(question: str) -> bool:
    normalized = _normalize(question)
    return bool(re.search(
        r"\b(?:tramo|segmento|kilometro|km)\b.{0,40}\bcontinu[oa]s?\b|"
        r"\bcontinu[oa]s?\b.{0,40}\b(?:tramo|segmento|kilometro|km)\b|"
        r"\bbest continuous\b",
        normalized,
    ))


# Lap rankings are by speed only; the question must ask for that ranking explicitly.
_RANKING_PATTERNS = {
    "fastest_lap": re.compile(r"\bmas (?:rapid[oa]s?|veloz)\b|\bmejor(?:es)? (?:vuelta|parcial|lap)s?\b"),
    "slowest_lap": re.compile(r"\bmas lent[oa]s?\b|\bpeor(?:es)? (?:vuelta|parcial|lap)s?\b"),
}


_LAP_NOUN = r"(?:vuelta|parcial|lap)s?"
_SENSOR_TERMS = {"power": r"potencia", "heart_rate": r"(?:pulso|pulsaciones|frecuencia cardiaca|fc)"}


def _sensor_lap_rank(question: str) -> str | None:
    """Which sensor the question ranks laps by, if it does; speed rankings are excluded."""
    normalized = _normalize(question)
    if re.search(r"\b(?:rapid[oa]s?|veloz|lent[oa]s?|velocidad)\b", normalized):
        return None
    which = r"\b(?:que|cual|en que)\b"
    extreme = r"(?:mas (?:alt|baj)[oa]s?|mayor(?:es)?|menor(?:es)?|maxim[oa]s?|minim[oa]s?)"
    amount = r"(?:mas|menos|mayor|menor)"
    for sensor, term in _SENSOR_TERMS.items():
        patterns = (
            rf"{which}\s+(?:(?:fue|es)\s+(?:el|la)\s+)?{_LAP_NOUN}\b.{{0,60}}\b{term}\b.{{0,25}}\b{extreme}\b",
            rf"{which}.{{0,20}}\b{_LAP_NOUN}\b.{{0,40}}\b{amount}\s+{term}\b",
            rf"\b{_LAP_NOUN}\s+(?:con|de)\s+(?:(?:el|la|las)\s+)?(?:{amount}\s+{term}\b|{term}\s+{extreme}\b)",
        )
        if any(re.search(pattern, normalized) for pattern in patterns):
            return sensor
    return None


def _is_cross_activity_comparison_question(question: str) -> bool:
    normalized = _normalize(question)
    refers_to_many = re.search(r"\b(?:dos|varias|ambas|comparar|compara)\b", normalized)
    refers_to_activities = re.search(r"\b(?:actividades|carreras|salidas|entrenamientos)\b", normalized)
    asks_ranking = re.search(r"\b(?:mas rapida|mas lenta|mejor|peor)\b", normalized)
    return bool(refers_to_many and refers_to_activities and asks_ranking)


def _is_cross_activity_aggregation_question(question: str) -> bool:
    normalized = _normalize(question)
    return bool(re.search(
        r"\b(?:suman|sumar|en conjunto|total acumulado|total de las actividades)\b",
        normalized,
    ))


def calculate_v4_budget(
    created_at: datetime,
    now: datetime,
    *,
    threshold_seconds: float = V4_DEADLINE_DEFAULT_SECONDS,
) -> V4Budget:
    if created_at.tzinfo is None or created_at.utcoffset() is None:
        raise ValueError("created_at must be timezone-aware")
    if now.tzinfo is None or now.utcoffset() is None:
        raise ValueError("now must be timezone-aware")
    if not math.isfinite(threshold_seconds) or threshold_seconds <= 0:
        raise ValueError("threshold_seconds must be positive and finite")
    age = max(0.0, (now.astimezone(timezone.utc) - created_at.astimezone(timezone.utc)).total_seconds())
    remaining = max(0.0, threshold_seconds - age)
    total = max(0.0, remaining - V4_DELIVERY_RESERVE_SECONDS)
    inference = max(0.0, min(
        V4_MAX_INFERENCE_SECONDS,
        total - V4_POST_INFERENCE_RESERVE_SECONDS,
    ))
    can_run = inference >= 1.0 and total >= inference + V4_POST_INFERENCE_RESERVE_SECONDS
    reason = None if can_run else "INSUFFICIENT_REMAINING_BUDGET"
    return V4Budget(threshold_seconds, age, remaining, total, inference, can_run, reason)


def configured_deadline_seconds(
    threshold_seconds: float = V4_DEADLINE_DEFAULT_SECONDS,
    source: str = "web_chat.FACTUAL_AFTER_SECONDS",
) -> tuple[float, str]:
    try:
        value = float(threshold_seconds)
        if math.isfinite(value) and value > 0:
            return value, source
    except (TypeError, ValueError):
        pass
    return float(V4_DEADLINE_DEFAULT_SECONDS), "v4_default_150s"


def _model_content(response: dict[str, Any]) -> str:
    if response.get("done_reason") == "length":
        raise ValueError("MODEL_OUTPUT_TRUNCATED")
    message = response.get("message")
    content = message.get("content") if isinstance(message, dict) else response.get("response")
    if not isinstance(content, str) or not content.strip():
        raise ValueError("MODEL_OUTPUT_EMPTY")
    return content


def _render_activity_options(activities: list[dict[str, Any]]) -> str:
    lines = []
    for item in activities:
        summary = item.get("summary") if isinstance(item.get("summary"), dict) else {}
        lines.append(
            f"{item.get('activity_ref')} | {item.get('date')} | {item.get('started_at') or 'hora desconocida'} | "
            f"{item.get('sport')} | {summary.get('distance_km', '?')} km | "
            f"{summary.get('duration_s', '?')} s"
        )
    return "\n".join(lines)


def _requested_metric_mentions(question: str) -> set[str]:
    normalized = _normalize(question)
    patterns = {
        # A bare "km" names a unit (pace per km, best 5 km), not a request for distance.
        "distance": (r"\b(?:distancia|distance|longitud)\b|\bcuant[oa]s?\s+(?:km|kilometros?|metros)\b"
                     r"|\bcuanto\s+(?:mid(?:io|e)|recorri)\b"),
        "duration": (r"\b(?:duracion|tiempo total|duration)\b|\bcuanto\s+(?:duro|dure|tarde|tiempo)\b"),
        "speed": r"\bvelocidad(?:es)?\b|\bspeed\b",
        "pace": r"\britmos?\b|\bpace\b",
        "max_hr": r"\b(?:pulso|frecuencia cardiaca|fc)\s+(?:maxim[oa]|mas alto|mas elevada)\b",
        "avg_hr": r"\b(?:pulso|frecuencia cardiaca|fc)\s+(?:medio|promedio|media)\b",
        "avg_power": r"\bpotencia\s+(?:media|promedio)\b",
        "max_power": r"\bpotencia\s+maxima\b",
        "normalized_power": r"\bpotencia\s+normalizada\b",
    }
    return {metric for metric, pattern in patterns.items() if re.search(pattern, normalized)}


_METRIC_LABELS = {
    "distance": "distancia", "duration": "duración", "speed": "velocidad media", "pace": "ritmo medio",
    "avg_hr": "pulso medio", "max_hr": "pulso máximo", "avg_power": "potencia media",
    "max_power": "potencia máxima", "normalized_power": "potencia normalizada",
}
_METRIC_ORDER = tuple(_METRIC_LABELS)


def _format_detail(activity: dict[str, Any], metrics: set[str]) -> str:
    summary = activity.get("summary") if isinstance(activity.get("summary"), dict) else {}
    fields = {
        "avg_hr": ("avg_hr", "lpm"), "max_hr": ("max_hr", "lpm"), "avg_power": ("avg_power", "W"),
        "max_power": ("max_power", "W"), "normalized_power": ("normalized_power", "W"),
    }
    distance_km = summary.get("distance_km")
    duration_s = summary.get("duration_s")
    values = []
    missing = []
    for metric in (_METRIC_ORDER if metrics else ("distance", "duration")):
        if metrics and metric not in metrics:
            continue
        label = _METRIC_LABELS[metric]
        if metric == "distance":
            if distance_km is not None:
                values.append(f"{distance_km:g} km")
            elif metrics:
                missing.append(label)
        elif metric == "duration":
            if duration_s is not None:
                values.append(f"{duration_s:g} s")
            elif metrics:
                missing.append(label)
        elif metric in {"speed", "pace"}:
            if distance_km is None or duration_s is None or distance_km <= 0 or duration_s <= 0:
                missing.append(label)
            elif metric == "speed":
                values.append(f"{label} {distance_km / (duration_s / 3600):.2f} km/h (calculada a partir de distancia y duración)")
            else:
                values.append(f"{label} {_pace_from_speed(distance_km * 1000 / duration_s)} (calculado a partir de distancia y duración)")
        else:
            key, unit = fields[metric]
            if summary.get(key) is not None:
                values.append(f"{label} {summary[key]:g} {unit}")
            else:
                missing.append(label)
    sentences = []
    if values:
        sentences.append(f"Actividad {activity.get('sport')} del {activity.get('date')}: " + ", ".join(values) + ".")
    if missing:
        sentences.append(
            "No disponible en el registro de esta actividad: " + ", ".join(missing) + "."
            if values else
            f"La actividad {activity.get('sport')} del {activity.get('date')} no tiene registrado: " + ", ".join(missing) + "."
        )
    if not sentences:
        return "No hay métricas básicas válidas disponibles para esa actividad."
    return " ".join(sentences)


def _integrity_reason(result: dict[str, Any]) -> str:
    reasons = set(result.get("integrity", {}).get("issues") or [])
    if "lap_count_mismatch" in reasons or "lap_index_duplicate" in reasons or "lap_index_gap_or_unexpected_range" in reasons:
        return "la cantidad o los índices de vueltas no coinciden"
    if "distance_total_mismatch" in reasons or "distance_reconciliation_unavailable" in reasons:
        return "la suma de distancias no coincide con la actividad"
    if any("duration" in reason and "mismatch" in reason for reason in reasons):
        return "las duraciones no concuerdan con los totales correspondientes"
    return "faltan datos o hay valores que impiden verificar la integridad"


def _pace_from_speed(speed_mps: float) -> str:
    total_seconds = int(round(1000 / speed_mps))
    minutes, seconds = divmod(total_seconds, 60)
    return f"{minutes}:{seconds:02d}/km"


_LAP_METRIC_FIELDS = {
    "avg_hr": ("heart_rate_bpm", "lpm"), "max_hr": ("max_heart_rate_bpm", "lpm"),
    "avg_power": ("power_w", "W"), "max_power": ("max_power_w", "W"),
    "normalized_power": ("normalized_power_w", "W"),
}


def _absent_lap_metric(lap: dict[str, Any], label: str, field: str) -> str:
    status = (lap.get("metric_status") or {}).get(field, "not_reported")
    if status == "invalid":
        return f"{label}: Garmin envía un valor no válido para esta vuelta y no lo utilizo"
    return f"{label}: Garmin no proporciona este dato para esta vuelta"


def _lap_metric_statements(lap: dict[str, Any], metrics: set[str]) -> list[str]:
    """One explicit statement per requested metric, including absent ones."""
    statements = []
    for metric in _METRIC_ORDER:
        if metric not in metrics:
            continue
        label = _METRIC_LABELS[metric]
        if metric == "distance":
            value = lap.get("distance_m")
            statements.append(f"{label} {value:g} m" if value is not None else _absent_lap_metric(lap, label, "distance_m"))
        elif metric == "duration":
            durations = [
                f"{name} {lap[field]:g} s" for field, name in (
                    ("duration_s", "duration"), ("movingDuration_s", "movingDuration"),
                    ("elapsedDuration_s", "elapsedDuration"),
                ) if lap.get(field) is not None
            ]
            statements.append(f"{label}: " + ", ".join(durations) if durations else _absent_lap_metric(lap, label, "duration_s"))
        elif metric in {"speed", "pace"}:
            calculated = lap.get("calculated_speed_mps")
            garmin = lap.get("average_speed_mps")
            render = (lambda v: f"{v * 3.6:.2f} km/h") if metric == "speed" else _pace_from_speed
            parts = []
            if calculated is not None and calculated > 0:
                parts.append(f"{render(calculated)} calculado a partir de distancia y duración")
            if garmin is not None and garmin > 0:
                parts.append(f"{render(garmin)} según Garmin")
            statements.append(f"{label} " + "; ".join(parts) if parts else _absent_lap_metric(lap, label, "average_speed_mps"))
        else:
            field, unit = _LAP_METRIC_FIELDS[metric]
            value = lap.get(field)
            statements.append(f"{label} {value:g} {unit}" if value is not None else _absent_lap_metric(lap, label, field))
    return statements


def _lap_summary(
    lap: dict[str, Any], sport: str, *, include_all_durations: bool = False,
    requested_metrics: set[str] | None = None,
) -> str:
    distance = lap.get("distance_m")
    parts = []
    if distance is not None:
        parts.append(f"{distance:g} m")
    basis = lap.get("duration_basis")
    if include_all_durations or basis is None:
        for field, label in (("duration_s", "duration"), ("movingDuration_s", "movingDuration"),
                             ("elapsedDuration_s", "elapsedDuration")):
            if lap.get(field) is not None:
                parts.append(f"{label} {lap[field]:g} s")
    elif lap.get(f"{basis}_s") is not None:
        parts.append(f"{basis} {lap[f'{basis}_s']:g} s")
    speed = lap.get("average_speed_mps")
    if speed is not None:
        if sport == "running":
            parts.append(f"ritmo Garmin {_pace_from_speed(speed)}")
        else:
            parts.append(f"velocidad Garmin {speed * 3.6:.2f} km/h")
    if lap.get("calculated_speed_mps") is not None:
        if sport == "running":
            parts.append(f"ritmo calculado {_pace_from_speed(lap['calculated_speed_mps'])}")
        else:
            parts.append(f"velocidad calculada {lap['calculated_speed_mps'] * 3.6:.2f} km/h")
    metric_fields = (
        ("avg_hr", "heart_rate_bpm", "pulso medio", "lpm"),
        ("max_hr", "max_heart_rate_bpm", "pulso máximo", "lpm"),
        ("avg_power", "power_w", "potencia media", "W"),
        ("max_power", "max_power_w", "potencia máxima", "W"),
        ("normalized_power", "normalized_power_w", "potencia normalizada", "W"),
    )
    for requested, metric, label, unit in metric_fields:
        if requested_metrics is not None and requested not in requested_metrics:
            continue
        value = lap.get(metric)
        if value is not None:
            parts.append(f"{label} {value:g} {unit}")
        elif requested_metrics:
            parts.append(_absent_lap_metric(lap, label, metric))
    completeness = lap.get("completeness", "indeterminate")
    if lap.get("candidate_incomplete"):
        completeness = "indeterminada; posible vuelta incompleta"
    return f"Vuelta {lap.get('lap_index')}: " + ", ".join(parts) + f" ({completeness})."


def _format_tool_result(
    call: V4ToolCall,
    activities: list[dict[str, Any]],
    selected: dict[str, Any] | None,
    normalized: dict[str, Any] | None,
) -> tuple[str, str]:
    if call.tool == "search_activities":
        if not activities:
            return "No encuentro actividades de ese deporte en las fechas indicadas entre las fuentes disponibles.", "no_data"
        return "Actividades encontradas:\n" + "\n".join(
            f"{item['date']} {item.get('started_at') or '(hora desconocida)'}: "
            + _format_detail(item, set(call.requested_metrics)) for item in activities
        ), "completed"
    if selected is None:
        return "No encuentro una actividad que corresponda a la consulta.", "no_data"
    if call.tool == "activity_detail":
        return _format_detail(selected, set(call.requested_metrics)), "completed"
    if normalized is None:
        return "La actividad no tiene una identidad Garmin única y verificada; no puedo consultar sus vueltas.", "capability_unavailable"

    if call.tool == "garmin_best_by_distance":
        best = next((
            item for item in normalized["fastest_splits_by_distance"]
            if item["distance_m"] == call.distance_m
        ), None)
        if best is None:
            return f"Garmin no facilita una mejor marca de {call.distance_m} m en esta actividad.", "no_data"
        answer = (
            f"Garmin informa {best['time_s']:g} s como mejor marca por distancia de {best['distance_m']} m. "
            "Su método no está verificado y no corresponde necesariamente a una vuelta registrada; "
            "Garmin no indica su posición en la actividad."
        )
        if best["comparison_status"] == "contradiction":
            answer += " Además, hay vueltas completas equivalentes más rápidas que este valor, por lo que la comparación es contradictoria."
        return answer, "completed"

    if call.tool == "lap_detail":
        matches = [lap for lap in normalized["laps"] if lap.get("lap_index") == call.lap_index]
        if len(matches) != 1:
            return "No puedo identificar de forma inequívoca esa vuelta en la respuesta recibida.", "data_incomplete"
        lap = matches[0]
        if lap.get("completeness") == "incomplete" and not call.include_incomplete:
            return "Esa vuelta está marcada como incompleta; confirma si quieres consultar sus métricas.", "clarification"
        if lap.get("candidate_incomplete") and not call.include_incomplete:
            return "La vuelta podría estar incompleta, pero el proveedor no lo confirma; confirma si quieres consultarla.", "clarification"
        if lap.get("distance_m") is None or lap["distance_m"] <= 0:
            return "La vuelta existe, pero su distancia no es válida para informar métricas.", "data_incomplete"
        statements = _lap_metric_statements(lap, set(call.requested_metrics))
        summary = _lap_summary(
            lap, selected["sport"],
            include_all_durations=call.include_all_durations or lap.get("duration_basis") is None,
            requested_metrics=set() if statements else set(call.requested_metrics),
        )
        if statements:
            lead = f"Vuelta {lap.get('lap_index')} — " + "; ".join(statements) + "."
            return lead + " Detalle registrado: " + summary, "completed"
        return summary, "completed"

    if call.tool == "list_laps":
        if not normalized["integrity"]["verified"]:
            return (
                "No puedo asegurar que la lista de vueltas esté completa: "
                + _integrity_reason(normalized) + ". Puedo revisar una vuelta individual si indicas su número.",
                "integrity_unverified",
            )
        return "Vueltas registradas:\n" + "\n".join(
            _lap_summary(
                lap, selected["sport"], include_all_durations=True,
                requested_metrics=set(call.requested_metrics),
            )
            for lap in normalized["laps"]
        ), "completed"

    ranking = normalized["ranking"]
    if not ranking["available"]:
        reason = _integrity_reason(normalized) if ranking["reason"] == "lap_integrity_unverified" else (
            "no hay al menos dos vueltas completas con una duración comparable"
            if ranking["reason"] in {"fewer_than_two_confirmed_complete_laps", "duration_basis_not_comparable"}
            else "faltan datos comparables"
        )
        return f"No puedo clasificar las vueltas con fiabilidad porque {reason}.", "comparison_unavailable"
    key = "fastest_lap_index" if call.tool == "fastest_lap" else "slowest_lap_index"
    lap = next((item for item in normalized["laps"] if item.get("lap_index") == ranking[key]), None)
    if lap is None:
        return "No puedo identificar la vuelta clasificada en el conjunto recibido.", "data_incomplete"
    label = "más rápida" if call.tool == "fastest_lap" else "más lenta"
    statements = _lap_metric_statements(lap, set(call.requested_metrics))
    if statements:
        lap_summary = _lap_summary(lap, selected["sport"], requested_metrics=set())
        return (f"La vuelta {ranking[key]} es la {label} entre las vueltas completas verificadas — "
                + "; ".join(statements) + ". " + lap_summary), "completed"
    return f"La vuelta {ranking[key]} es la {label} entre las vueltas completas verificadas. " + _lap_summary(
        lap, selected["sport"], requested_metrics=set(call.requested_metrics),
    ), "completed"


_SPORT_TEXT = {"running": "carrera", "cycling": "ciclismo"}


def _period_text(start: date, end_exclusive: date) -> str:
    last = end_exclusive - timedelta(days=1)
    if last == start:
        return f"el {start.strftime('%d/%m/%Y')}"
    return f"entre el {start.strftime('%d/%m/%Y')} y el {last.strftime('%d/%m/%Y')}"


def _no_activity_answer(
    tool: str | None, sport: str, period: str, start_time: str | None, part_of_day: str | None = None,
) -> str:
    sport_text = _SPORT_TEXT.get(sport, sport)
    time_text = f" que empezara a las {start_time}" if start_time else (f" {part_of_day}" if part_of_day else "")
    base = f"No encuentro ninguna actividad tuya de {sport_text}{time_text} {period}"
    if tool in {"fastest_lap", "slowest_lap", "list_laps", "lap_detail"}:
        return base + ", así que no puedo consultar sus vueltas."
    if tool == "garmin_best_by_distance":
        return base + ", así que no puedo consultar su mejor marca por distancia."
    if tool == "activity_detail":
        return base + ", así que no puedo darte sus datos."
    return base + "."


def _garmin_error_code(exc: Exception) -> str:
    known_codes = {
        "GARMIN_PROVIDER_DISABLED",
        "GARMIN_TOKEN_STORE_UNAVAILABLE",
        "GARMIN_BUDGET_EXHAUSTED",
        "GARMIN_RESPONSE_INVALID",
        "ACTIVITY_IDENTITY_CONFLICT",
        "GARMIN_IDENTITY_MISSING_OR_AMBIGUOUS",
    }
    message = str(exc)
    if message in known_codes:
        return message
    error_type = type(exc).__name__.lower()
    if isinstance(exc, TimeoutError) or "timeout" in error_type:
        return "GARMIN_PROVIDER_TIMEOUT"
    if "rate" in error_type or "toomany" in error_type or "429" in error_type:
        return "GARMIN_RATE_LIMIT"
    if "auth" in error_type or "login" in error_type:
        return "GARMIN_AUTH_FAILED"
    return "GARMIN_PROVIDER_ERROR"


def _validate_call(
    question: str, call: V4ToolCall, event: dict[str, Any],
) -> tuple[date, date, str, str | None]:
    """Compare every model argument with the value Python derives from the question.

    The derived values are recorded in ``evaluation_trace``; production logging
    filters that key out because it may contain fragments of the question.
    """
    derived = event.setdefault("evaluation_trace", {}).setdefault("derived_from_question", {})
    if call.tool is None:
        normalized_question = _normalize(question)
        if call.temporal_expression is None:
            raise _UserClarification("¿Qué fecha o periodo quieres consultar?", "date")
        if _sport_from_question(normalized_question) is None:
            raise _UserClarification("¿Te refieres a una actividad de carrera o de ciclismo?", "sport")
        raise _UserClarification(
            "No he identificado una herramienta compatible con esa petición. ¿Puedes concretar el dato?",
            "unsupported",
        )
    if call.activity_ref is not None:
        raise V4Failure("UNTRUSTED_ACTIVITY_REFERENCE", event)
    normalized_question = _normalize(question)
    sport = _sport_from_question(normalized_question)
    derived["sport"] = sport
    if sport is None:
        raise _UserClarification("¿Te refieres a una actividad de carrera o de ciclismo?", "sport")
    if call.sport is not None and call.sport != sport:
        raise V4Failure("SPORT_ARGUMENT_UNSUPPORTED", event)
    if call.temporal_expression is None or not _has_exact_expression(question, call.temporal_expression):
        raise _UserClarification("¿Qué fecha o periodo quieres consultar?", "date")
    created_at = job_created_at(event["job"])
    try:
        dates = _resolve_literal_dates(call.temporal_expression, created_at)
    except (InvalidDateError, TypeError, ValueError):
        raise _UserClarification("No puedo resolver esa fecha con seguridad. ¿Puedes concretarla?", "date") from None
    created_local_date = created_at.astimezone(ZoneInfo("Europe/Madrid")).date()
    if not dates or any(day > created_local_date for day in dates):
        raise _UserClarification("Esa fecha no está disponible como actividad pasada. ¿Puedes indicar otra?", "date")
    ordered = sorted(set(dates))
    if len(ordered) != (ordered[-1] - ordered[0]).days + 1:
        raise _UserClarification("Indica un único día o un periodo continuo de fechas.", "date")
    if (ordered[-1] - ordered[0]).days + 1 > V4_MAX_DATE_RANGE_DAYS:
        raise _UserClarification("El periodo es demasiado amplio. Indica un intervalo de hasta 31 días.", "date")
    derived["dates"] = [ordered[0].isoformat(), ordered[-1].isoformat()]
    if call.tool == "lap_detail":
        requested_index = _lap_index_from_question(normalized_question, call.temporal_expression)
        relative_lap = _relative_lap_from_question(normalized_question)
        derived["lap_index"] = requested_index
        derived["relative_lap"] = relative_lap
        if (requested_index is None) == (relative_lap is None):
            raise _UserClarification("¿Qué número de vuelta quieres consultar?", "activity")
        if call.lap_index != requested_index:
            raise V4Failure("LAP_INDEX_ARGUMENT_MISMATCH", event)
    elif call.lap_index is not None:
        derived["lap_index"] = None
        raise V4Failure("UNEXPECTED_LAP_INDEX", event)
    if call.tool in _RANKING_PATTERNS:
        derived["ranking_supported_by_question"] = bool(_RANKING_PATTERNS[call.tool].search(normalized_question))
        if not derived["ranking_supported_by_question"]:
            raise V4Failure("RANKING_TOOL_NOT_SUPPORTED_BY_QUESTION", event)
    start_times = _start_times_from_question(normalized_question)
    derived["activity_start_time"] = sorted(start_times)
    if len(start_times) > 1:
        raise _UserClarification("Indica una sola hora de inicio para elegir la actividad.", "activity")
    expected_start_time = next(iter(start_times), None)
    if call.activity_start_time is not None:
        model_start_time = _normalize_model_time(call.activity_start_time)
        if model_start_time is None:
            raise V4Failure("START_TIME_ARGUMENT_INVALID", event)
        if model_start_time != expected_start_time:
            raise V4Failure("START_TIME_ARGUMENT_MISMATCH", event)
    if call.tool == "garmin_best_by_distance":
        matches = re.findall(
            r"\b(\d+(?:[.,]\d+)?)\s*(kilometros?|km|millas?|mi|m)\b", normalized_question,
        )
        if len(matches) != 1:
            raise _UserClarification("¿De qué distancia quieres consultar la mejor marca de Garmin?", "distance")
        value = float(matches[0][0].replace(",", "."))
        unit = matches[0][1]
        distance_m = round(value * 1000) if unit in {"km", "kilometro", "kilometros"} else (
            round(value * 1609.344) if unit in {"mi", "milla", "millas"} else round(value)
        )
        derived["distance_m"] = distance_m
        if call.distance_m != distance_m:
            raise V4Failure("DISTANCE_ARGUMENT_MISMATCH", event)
    elif call.distance_m is not None:
        raise V4Failure("UNEXPECTED_DISTANCE_ARGUMENT", event)
    if call.include_incomplete and call.tool not in {"list_laps", "lap_detail"}:
        raise V4Failure("INVALID_INCOMPLETE_FLAG", event)
    if call.include_incomplete and not re.search(
        r"\b(?:incomplet[oa]s?|parcial(?:es)?|final|inacabada)\b", normalized_question,
    ):
        raise V4Failure("INCOMPLETE_FLAG_NOT_SUPPORTED_BY_QUESTION", event)
    duration_detail_requested = bool(re.search(
        r"\b(?:duration|movingduration|elapsedduration|duracion(?:es)?|tiempo transcurrido)\b",
        normalized_question,
    )) or "duration" in _requested_metric_mentions(question)
    if call.include_all_durations and call.tool not in {"lap_detail", "list_laps"}:
        raise V4Failure("INVALID_DURATION_DETAIL_FLAG", event)
    if call.include_all_durations and call.tool == "lap_detail" and not duration_detail_requested:
        raise V4Failure("DURATION_DETAIL_NOT_SUPPORTED_BY_QUESTION", event)
    if call.tool == "lap_detail" and duration_detail_requested and not call.include_all_durations:
        raise V4Failure("DURATION_DETAIL_FLAG_MISSING", event)
    mentioned_metrics = _requested_metric_mentions(question)
    if call.tool == "garmin_best_by_distance":
        mentioned_metrics.discard("distance")
        mentioned_metrics.discard("duration")
    derived["requested_metrics"] = sorted(mentioned_metrics)
    derived["include_all_durations_required"] = call.tool == "lap_detail" and duration_detail_requested
    if (len(call.requested_metrics) != len(set(call.requested_metrics))
            or set(call.requested_metrics) != mentioned_metrics):
        raise V4Failure("METRIC_ARGUMENT_MISMATCH", event)
    return ordered[0], ordered[-1] + timedelta(days=1), sport, expected_start_time


class _UserClarification(Exception):
    def __init__(self, answer: str, code: str):
        super().__init__(code)
        self.answer = answer
        self.code = code


def run_coach_v4(
    job_id: str,
    question: str,
    job: dict[str, Any],
    *,
    model_call: Callable[[list[dict[str, str]], float, dict[str, Any]], dict[str, Any]],
    fetch_activities: Callable[[str, date, date, str, float], dict[str, Any]],
    splits_provider: SplitsProvider,
    now: datetime,
    monotonic: Callable[[], float] = time.monotonic,
    threshold_seconds: float = V4_DEADLINE_DEFAULT_SECONDS,
    threshold_source: str = "v4_default_150s",
) -> V4Result:
    event: dict[str, Any] = {
        "job_id": job_id,
        "engine": "v4.1",
        "model": os.getenv("OLLAMA_MODEL", "garmin-coach:9b"),
        "route": "v4",
        "tool_requested": None,
        "tool_executed": [],
        "validation": "not_run",
        "model_calls": 0,
        "cache_used": False,
        "phase_seconds": {},
        "budget_threshold_seconds": threshold_seconds,
        "budget_threshold_source": threshold_source,
        "budget_consumed_seconds": 0.0,
        "fallback_reason": None,
    }
    try:
        created_at = job_created_at(job)
    except ValueError:
        event["fallback_reason"] = "JOB_AGE_UNAVAILABLE"
        raise V4Failure("JOB_AGE_UNAVAILABLE", event) from None
    budget = calculate_v4_budget(created_at, now, threshold_seconds=threshold_seconds)
    event.update({
        "job_age_seconds": budget.job_age_seconds,
        "budget_remaining_seconds": budget.remaining_deadline_seconds,
        "budget_total_execution_seconds": budget.total_execution_seconds,
        "budget_inference_seconds": budget.inference_seconds,
    })
    if not budget.can_run:
        event["route"] = "v3"
        event["fallback_reason"] = budget.reason
        return V4Result(None, None, "skipped", event)
    execution_deadline = monotonic() + budget.total_execution_seconds
    inference_deadline = monotonic() + budget.inference_seconds
    started = monotonic()
    inference_elapsed = 0.0
    activity_elapsed = 0.0
    provider_elapsed = 0.0
    normalization_elapsed = 0.0
    split_cache: dict[str, dict[str, Any]] = {}

    def invoke(messages: list[dict[str, str]], schema: dict[str, Any]) -> dict[str, Any]:
        nonlocal inference_elapsed
        if event["model_calls"] >= V4_MAX_TOOL_CALLS:
            raise V4Failure("MODEL_CALL_LIMIT_REACHED", event)
        remaining = min(execution_deadline - monotonic(), inference_deadline - monotonic())
        if remaining < 1:
            raise V4Failure("INFERENCE_BUDGET_EXHAUSTED", event)
        event["model_calls"] += 1
        call_started = monotonic()
        try:
            response = model_call(messages, remaining, schema)
        except httpx.TimeoutException:
            raise V4Failure("MODEL_TIMEOUT", event) from None
        except httpx.HTTPError:
            raise V4Failure("MODEL_UNAVAILABLE", event) from None
        finally:
            elapsed = max(0.0, monotonic() - call_started)
            inference_elapsed += elapsed
        return response

    try:
        if _is_continuous_segment_question(question):
            event["tool_requested"] = "continuous_segment_unavailable"
            event["validation"] = "continuous_segment_unavailable"
            answer = (
                "No puedo calcular el tramo continuo más rápido a partir de vueltas registradas. "
                "Los campos de mejor marca por distancia de Garmin tienen una metodología no verificada; "
                "si quieres, puedo consultar una vuelta registrada."
            )
            return _finish_result(
                answer, "continuous_segment_unavailable", "capability_unavailable", event, started, monotonic,
                inference_elapsed, activity_elapsed, provider_elapsed, normalization_elapsed,
            )
        sensor_rank = _sensor_lap_rank(question)
        if sensor_rank == "power":
            event["tool_requested"] = "power_rank_not_supported"
            event["validation"] = "power_is_not_speed"
            answer = (
                "La potencia máxima no equivale a la vuelta más rápida. "
                "No puedo clasificar vueltas por potencia con las herramientas actuales."
            )
            return _finish_result(
                answer, "power_rank_not_supported", "capability_unavailable", event, started, monotonic,
                inference_elapsed, activity_elapsed, provider_elapsed, normalization_elapsed,
            )
        if sensor_rank == "heart_rate":
            event["tool_requested"] = "heart_rate_rank_not_supported"
            event["validation"] = "heart_rate_rank_not_supported"
            answer = (
                "Solo puedo clasificar vueltas por velocidad o ritmo, no por pulso. "
                "Puedo darte el pulso medio de una vuelta concreta o listar las vueltas con su pulso medio."
            )
            return _finish_result(
                answer, "heart_rate_rank_not_supported", "capability_unavailable", event, started, monotonic,
                inference_elapsed, activity_elapsed, provider_elapsed, normalization_elapsed,
            )
        if _is_cross_activity_comparison_question(question):
            event["tool_requested"] = "cross_activity_comparison_unavailable"
            event["validation"] = "cross_activity_comparison_requires_user_selection"
            answer = "No puedo comparar vueltas entre varias actividades a la vez. Indica una actividad concreta para revisarla."
            return _finish_result(
                answer, "cross_activity_comparison_unavailable", "clarification", event, started, monotonic,
                inference_elapsed, activity_elapsed, provider_elapsed, normalization_elapsed,
            )
        if _is_cross_activity_aggregation_question(question):
            event["tool_requested"] = "cross_activity_aggregation_unavailable"
            event["validation"] = "cross_activity_aggregation_not_supported"
            answer = "No puedo sumar métricas de varias actividades en esta consulta. Puedo listar las actividades por separado."
            return _finish_result(
                answer, "cross_activity_aggregation_unavailable", "capability_unavailable", event, started, monotonic,
                inference_elapsed, activity_elapsed, provider_elapsed, normalization_elapsed,
            )

        system_prompt = (
            "Eres un intérprete de consultas de actividades deportivas. Responde únicamente con el JSON del esquema. "
            "No contestes con texto libre; selecciona solo una herramienta registrada. "
            "Herramientas: vuelta más rápida/lenta -> fastest_lap/slowest_lap; una vuelta concreta por su número u ordinal -> lap_detail; "
            "listar o enumerar vueltas -> list_laps; buscar o listar actividades -> search_activities; "
            "datos o métricas de una actividad completa -> activity_detail; fastestSplit o mejor marca Garmin por distancia -> garmin_best_by_distance. "
            "Devuelve tool=null cuando la petición no tenga una herramienta compatible; Python determinará qué aclaración falta.\n"
            "Reglas por campo:\n"
            "- temporal_expression: copia literal de la fecha o periodo de la pregunta, la expresión más corta posible, "
            "sin conectores como 'durante'; nunca fechas ISO ni años inventados.\n"
            "- sport: siempre null; Python lo deriva del deporte escrito. activity_ref: siempre null. No escribas propietario ni ID Garmin.\n"
            "- lap_index: solo con lap_detail, el número de la vuelta ('tercera vuelta' -> 3, 'vuelta 4' -> 4). "
            "Con cualquier otra herramienta, null. Un ordinal que califica a la actividad ('la segunda carrera', 'la primera salida') "
            "no es un número de vuelta. Para 'la última vuelta' o 'la penúltima vuelta' usa lap_detail con lap_index=null: "
            "Python calcula el número.\n"
            "- activity_start_time: la hora de inicio de la actividad en formato HH:MM si la pregunta la escribe "
            "('la que empezó a las 7:30' -> '07:30'); si no, null.\n"
            "- distance_m: solo con garmin_best_by_distance, en metros; si no, null.\n"
            "- requested_metrics: solo las métricas que la pregunta nombra expresamente, igual para actividades y para vueltas: "
            "distancia, cuánto midió o cuántos km -> distance; duración, cuánto duró o cuánto tardé -> duration; "
            "velocidad -> speed; ritmo -> pace; "
            "pulso o frecuencia cardiaca medio/promedio -> avg_hr; pulso máximo -> max_hr; potencia media -> avg_power; "
            "potencia máxima -> max_power; potencia normalizada -> normalized_power. "
            "Si la pregunta pide un detalle, los datos, un resumen o cómo fue sin nombrar una métrica -> []. "
            "'Más rápida' o 'más lenta' no son métricas. Una lista de vueltas no implica pedir pulso o potencia.\n"
            "- include_all_durations: con lap_detail es true exactamente cuando requested_metrics incluye 'duration' "
            "(duración, cuánto duró o cuánto tardé en una vuelta); en los demás casos de lap_detail es false. "
            "Python devolverá duration, movingDuration y elapsedDuration por separado. "
            "include_incomplete: true solo si se piden expresamente vueltas incompletas.\n"
            "Ejemplos (fechas ilustrativas):\n"
            "'vuelta más rápida de carrera el viernes pasado' -> fastest_lap, temporal_expression='viernes pasado', lap_index=null, requested_metrics=[].\n"
            "'cuarta vuelta de bici el 3 de noviembre' -> lap_detail, lap_index=4, requested_metrics=[].\n"
            "'la última vuelta de mi carrera del lunes' -> lap_detail, lap_index=null, requested_metrics=[].\n"
            "'distancia de la vuelta 6 de mi carrera del domingo' -> lap_detail, lap_index=6, requested_metrics=['distance'].\n"
            "'a qué velocidad fue la vuelta 2 del ciclismo del lunes' -> lap_detail, lap_index=2, requested_metrics=['speed'].\n"
            "'ritmo de la quinta vuelta de carrera del 2 de noviembre' -> lap_detail, lap_index=5, requested_metrics=['pace'].\n"
            "'pulso medio en la vuelta 3 de bici del martes' -> lap_detail, lap_index=3, requested_metrics=['avg_hr'].\n"            "'cuánto tardé en la vuelta 7 de la carrera del lunes' -> lap_detail, lap_index=7, requested_metrics=['duration'], "
            "include_all_durations=true.\n"
            "'pulso promedio de carrera ayer' -> activity_detail, requested_metrics=['avg_hr'].\n"
            "'resumen de mi salida en bici del sábado' -> activity_detail, requested_metrics=[].\n"
            "'vuelta más lenta de la primera carrera del jueves, la de las 7:15' -> slowest_lap, lap_index=null, activity_start_time='07:15'.\n"
            "'mejor marca Garmin de 10 km corriendo el domingo' -> garmin_best_by_distance, distance_m=10000, requested_metrics=[]."
        )
        user_prompt = (
            "Herramientas: search_activities, activity_detail, list_laps, fastest_lap, slowest_lap, "
            "lap_detail, garmin_best_by_distance.\n"
            "Campos: tool, temporal_expression, sport, activity_ref=null, lap_index, activity_start_time, distance_m, "
            "include_incomplete, include_all_durations, requested_metrics.\n"
            f"Pregunta del usuario:\n{question}"
        )
        response = invoke(
            [{"role": "system", "content": system_prompt}, {"role": "user", "content": user_prompt}],
            V4ToolCall.model_json_schema(),
        )
        trace = event.setdefault("evaluation_trace", {})
        try:
            raw_content = _model_content(response)
            trace["model_output"] = raw_content[:2000]
            request = V4ToolCall.model_validate_json(raw_content)
        except (ValidationError, ValueError, TypeError):
            event["validation"] = "json_schema_invalid"
            trace["argument_validation"] = "rejected:MODEL_JSON_INVALID"
            raise V4Failure("MODEL_JSON_INVALID", event) from None
        event["tool_requested"] = request.tool
        event["validation"] = "schema_valid"
        trace["model_arguments"] = request.model_dump()
        try:
            start_date, end_date, sport, start_time = _validate_call(
                question, request, {**event, "job": job},
            )
        except _UserClarification as clarification:
            trace["argument_validation"] = f"clarification:{clarification.code}"
            event["validation"] = "clarification_required"
            event["phase_seconds"]["model"] = max(0.0, inference_elapsed)
            event["phase_seconds"]["total"] = max(0.0, monotonic() - started)
            event["budget_consumed_seconds"] = event["phase_seconds"]["total"]
            return V4Result(clarification.answer, request.tool, "clarification", event)
        except V4Failure as failure:
            trace["argument_validation"] = f"rejected:{failure.code}"
            event["validation"] = "arguments_rejected"
            raise V4Failure(failure.code, event) from None
        trace["argument_validation"] = "accepted"
        trace["validated_arguments"] = {
            "tool": request.tool, "sport": sport,
            "start_date": start_date.isoformat(), "end_date_exclusive": end_date.isoformat(),
            "lap_index": request.lap_index, "activity_start_time": start_time,
            "distance_m": request.distance_m, "requested_metrics": sorted(request.requested_metrics),
            "include_incomplete": request.include_incomplete,
            "include_all_durations": request.include_all_durations,
        }
        event["validation"] = "arguments_valid"
        event["validated_sport"] = sport
        event["validated_start_date"] = start_date.isoformat()
        event["validated_end_date_exclusive"] = end_date.isoformat()

        remaining = execution_deadline - monotonic()
        if remaining < 1:
            raise V4Failure("EXECUTION_BUDGET_EXHAUSTED", event)
        phase = monotonic()
        try:
            result = fetch_activities(
                job_id, start_date, end_date, sport, min(8.0, remaining),
            )
        except httpx.TimeoutException:
            raise V4Failure("ACTIVITY_LOOKUP_TIMEOUT", event) from None
        except httpx.HTTPError:
            raise V4Failure("ACTIVITY_LOOKUP_FAILED", event) from None
        finally:
            activity_elapsed += max(0.0, monotonic() - phase)
        activities = result.get("activities") if isinstance(result, dict) else None
        if not isinstance(activities, list) or any(not isinstance(item, dict) for item in activities):
            event["validation"] = "activity_response_invalid"
            raise V4Failure("ACTIVITY_RESPONSE_INVALID", event)
        if result.get("truncated") is True:
            event["validation"] = "activity_candidates_truncated"
            return _finish_result(
                "El periodo contiene demasiadas actividades para elegir con seguridad. Indica un intervalo más corto.",
                request.tool, "clarification", event, started, monotonic,
                inference_elapsed, activity_elapsed, provider_elapsed, normalization_elapsed,
            )
        activities = sorted(
            (item for item in activities if item.get("sport") == sport),
            key=lambda item: (str(item.get("started_at") or ""), str(item.get("activity_ref") or "")),
        )
        event["tool_executed"].append("search_activities")
        if start_time is not None:
            activities = [item for item in activities if _local_start_time(item) == start_time]
        part_of_day = None if start_time is not None else _part_of_day_from_question(_normalize(question))
        if part_of_day is not None and len(activities) > 1:
            activities = [item for item in activities if _in_part_of_day(item, part_of_day)]
            trace["part_of_day_filter"] = part_of_day
        period = _period_text(start_date, end_date)
        if not activities:
            # Only the authorized owner's activities are ever returned; nothing else is revealed.
            event["validation"] = "no_matching_activity"
            answer = _no_activity_answer(
                request.tool, sport, period, start_time,
                _PART_OF_DAY_TEXT.get(part_of_day) if part_of_day else None,
            )
            return _finish_result(answer, request.tool, "no_data", event, started, monotonic,
                                  inference_elapsed, activity_elapsed, provider_elapsed, normalization_elapsed)
        if request.tool == "search_activities":
            answer, status = _format_tool_result(request, activities, None, None)
            return _finish_result(answer, request.tool, status, event, started, monotonic,
                                  inference_elapsed, activity_elapsed, provider_elapsed, normalization_elapsed)

        selected = activities[0] if len(activities) == 1 else None
        if selected is None:
            remaining = min(execution_deadline - monotonic(), inference_deadline - monotonic())
            if remaining < 1:
                raise V4Failure("INFERENCE_BUDGET_EXHAUSTED", event)
            candidates = _render_activity_options(activities)
            selection_prompt = (
                "Elige una actividad únicamente entre estos activity_ref internos, según la pregunta. "
                "Las candidatas están en orden cronológico por hora de inicio. "
                "No inventes referencias. Si no puede distinguirse, marca needs_clarification=true y activity_ref=null.\n"
                f"Pregunta: {question}\nCandidatas:\n{candidates}"
            )
            try:
                raw_selection = invoke(
                    [{"role": "system", "content": "Selecciona una actividad de una lista autorizada; devuelve solo JSON."},
                     {"role": "user", "content": selection_prompt}],
                    V4ActivitySelection.model_json_schema(),
                )
                selection = V4ActivitySelection.model_validate_json(_model_content(raw_selection))
            except (ValidationError, ValueError, TypeError):
                event["validation"] = "activity_selection_invalid"
                raise V4Failure("ACTIVITY_SELECTION_INVALID", event) from None
            if selection.needs_clarification:
                event["validation"] = "activity_ambiguous"
                options = "\n".join(
                    f"{item.get('date')} {item.get('started_at') or '(hora desconocida)'}: "
                    f"{item.get('summary', {}).get('distance_km', '?')} km, "
                    f"{item.get('summary', {}).get('duration_s', '?')} s" for item in activities
                )
                answer = "Hay varias actividades compatibles. ¿Cuál quieres consultar?\n" + options
                return _finish_result(answer, request.tool, "clarification", event, started, monotonic,
                                      inference_elapsed, activity_elapsed, provider_elapsed, normalization_elapsed)
            selected = next((item for item in activities if item.get("activity_ref") == selection.activity_ref), None)
            if selected is None:
                event["validation"] = "untrusted_activity_reference"
                raise V4Failure("UNTRUSTED_ACTIVITY_REFERENCE", event)
        if request.tool == "activity_detail":
            answer, status = _format_tool_result(request, activities, selected, None)
            event["tool_executed"].append("activity_detail")
            return _finish_result(answer, request.tool, status, event, started, monotonic,
                                  inference_elapsed, activity_elapsed, provider_elapsed, normalization_elapsed)
        if selected.get("has_conflict"):
            answer = "La actividad tiene identidades de proveedor en conflicto; no puedo seleccionar una identidad Garmin."
            return _finish_result(answer, request.tool, "identity_conflict", event, started, monotonic,
                                  inference_elapsed, activity_elapsed, provider_elapsed, normalization_elapsed)
        garmin_ids = {
            str(item.get("source_activity_id")) for item in selected.get("source_records", [])
            if isinstance(item, dict) and item.get("source") == "garmin" and item.get("source_activity_id")
        }
        if not garmin_ids:
            answer = "No hay una identidad Garmin vinculada a esta actividad; no puedo consultar sus vueltas."
            return _finish_result(answer, request.tool, "identity_unavailable", event, started, monotonic,
                                  inference_elapsed, activity_elapsed, provider_elapsed, normalization_elapsed)
        if len(garmin_ids) != 1:
            answer = "Hay varias identidades Garmin incompatibles; no puedo seleccionar una para consultar las vueltas."
            return _finish_result(answer, request.tool, "identity_unavailable", event, started, monotonic,
                                  inference_elapsed, activity_elapsed, provider_elapsed, normalization_elapsed)

        if request.tool in {
            "fastest_lap", "slowest_lap", "list_laps", "lap_detail", "garmin_best_by_distance",
        }:
            if selected.get("activity_ref") in split_cache:
                provider_result = split_cache[selected["activity_ref"]]
                event["cache_used"] = True
            else:
                remaining = execution_deadline - monotonic()
                if remaining < 1:
                    raise V4Failure("EXECUTION_BUDGET_EXHAUSTED", event)
                phase = monotonic()
                try:
                    provider_result = splits_provider.get_splits(selected, timeout_seconds=remaining)
                except Exception as exc:
                    code = _garmin_error_code(exc)
                    event["tool_executed"].append("get_garmin_splits")
                    event["fallback_reason"] = code
                    raise V4Failure(code, event) from None
                finally:
                    provider_elapsed += max(0.0, monotonic() - phase)
                split_cache[selected["activity_ref"]] = provider_result
                event["tool_executed"].append("get_garmin_splits")
            if (not isinstance(provider_result, dict)
                    or not isinstance(provider_result.get("summary"), dict)
                    or not isinstance(provider_result.get("splits"), dict)):
                event["validation"] = "provider_response_invalid"
                raise V4Failure("GARMIN_RESPONSE_INVALID", event)
            phase = monotonic()
            try:
                normalized = normalize_garmin_splits(
                    selected, provider_result["summary"], provider_result["splits"],
                )
            except ValueError as exc:
                event["fallback_reason"] = (
                    str(exc) if str(exc) in {"ACTIVITY_IDENTITY_CONFLICT", "GARMIN_IDENTITY_MISSING_OR_AMBIGUOUS"}
                    else "SPLIT_NORMALIZATION_FAILED"
                )
                raise V4Failure(event["fallback_reason"], event) from None
            finally:
                normalization_elapsed += max(0.0, monotonic() - phase)
            if request.tool == "list_laps" and request.include_incomplete:
                event["validation"] = "explicit_incomplete_records_requested"
            relative_lap = _relative_lap_from_question(_normalize(question))
            if request.tool == "lap_detail" and relative_lap is not None:
                request = request.model_copy(update={"lap_index": _lap_index_at(normalized, relative_lap)})
                trace["resolved_lap_index"] = request.lap_index
            answer, status = _format_tool_result(request, activities, selected, normalized)
            event["tool_executed"].append(request.tool)
            return _finish_result(answer, request.tool, status, event, started, monotonic,
                                  inference_elapsed, activity_elapsed, provider_elapsed, normalization_elapsed)
        event["validation"] = "tool_not_registered"
        raise V4Failure("TOOL_NOT_REGISTERED", event)
    except _UserClarification as clarification:
        event["validation"] = "clarification_required"
        event["phase_seconds"]["model"] = max(0.0, inference_elapsed)
        event["phase_seconds"]["total"] = max(0.0, monotonic() - started)
        event["budget_consumed_seconds"] = event["phase_seconds"]["total"]
        return V4Result(clarification.answer, event.get("tool_requested"), "clarification", event)
    except V4Failure:
        event["phase_seconds"]["model"] = max(0.0, inference_elapsed)
        event["phase_seconds"]["activity_lookup"] = max(0.0, activity_elapsed)
        event["phase_seconds"]["provider"] = max(0.0, provider_elapsed)
        event["phase_seconds"]["normalization"] = max(0.0, normalization_elapsed)
        event["phase_seconds"]["total"] = max(0.0, monotonic() - started)
        event["budget_consumed_seconds"] = event["phase_seconds"]["total"]
        raise
    except Exception:
        event["validation"] = "unexpected_execution_error"
        event["fallback_reason"] = "V4_UNEXPECTED_ERROR"
        event["phase_seconds"]["total"] = max(0.0, monotonic() - started)
        event["budget_consumed_seconds"] = event["phase_seconds"]["total"]
        raise V4Failure("V4_UNEXPECTED_ERROR", event) from None


def _finish_result(
    answer: str,
    tool: str | None,
    status: str,
    event: dict[str, Any],
    started: float,
    monotonic: Callable[[], float],
    inference_elapsed: float,
    activity_elapsed: float,
    provider_elapsed: float,
    normalization_elapsed: float,
) -> V4Result:
    event["phase_seconds"] = {
        "model": max(0.0, inference_elapsed),
        "activity_lookup": max(0.0, activity_elapsed),
        "provider": max(0.0, provider_elapsed),
        "normalization": max(0.0, normalization_elapsed),
        "total": max(0.0, monotonic() - started),
    }
    event["budget_consumed_seconds"] = event["phase_seconds"]["total"]
    return V4Result(answer, tool, status, event)


class GarminConnectSplitsProvider:
    """Read Garmin laps only after explicit enablement and exact owner-scoped identity lookup."""

    def __init__(self, *, token_store: Path | None = None, enabled: bool | None = None):
        self.token_store = token_store or Path(os.getenv("GARMINTOKENS", "~/.garminconnect")).expanduser()
        self.enabled = enabled if enabled is not None else os.getenv("COACH_V4_GARMIN_ENABLED", "").lower() in {"1", "true", "on"}
        self._client = None

    def get_splits(self, activity: dict[str, Any], *, timeout_seconds: float) -> dict[str, Any]:
        if not self.enabled:
            raise RuntimeError("GARMIN_PROVIDER_DISABLED")
        if activity.get("has_conflict"):
            raise ValueError("ACTIVITY_IDENTITY_CONFLICT")
        records = activity.get("source_records")
        ids = {
            str(item.get("source_activity_id")) for item in records or []
            if isinstance(item, dict) and item.get("source") == "garmin" and item.get("source_activity_id")
        }
        if len(ids) != 1:
            raise ValueError("GARMIN_IDENTITY_MISSING_OR_AMBIGUOUS")
        if timeout_seconds < 1:
            raise TimeoutError("GARMIN_BUDGET_EXHAUSTED")
        should_login = self._client is None
        if self._client is None:
            if not self.token_store.exists():
                raise RuntimeError("GARMIN_TOKEN_STORE_UNAVAILABLE")
            from garminconnect import Garmin

            self._client = Garmin(retry_attempts=0)
            self._client.username = None
            self._client.password = None
        session = self._client.client._api_session
        native_request = session.request
        request_started = time.monotonic()

        def bounded_request(method: str, url: str, *args: Any, **kwargs: Any) -> Any:
            remaining = timeout_seconds - (time.monotonic() - request_started)
            if remaining <= 0:
                raise TimeoutError("GARMIN_BUDGET_EXHAUSTED")
            kwargs["timeout"] = min(15.0, remaining)
            return native_request(method, url, *args, **kwargs)

        session.request = bounded_request
        try:
            if should_login:
                self._client.login(str(self.token_store))
            activity_id = next(iter(ids))
            raw_summary = self._client.get_activity(activity_id)
            raw_splits = self._client.get_activity_splits(activity_id)
        finally:
            session.request = native_request
        if not isinstance(raw_summary, dict) or not isinstance(raw_splits, dict):
            raise ValueError("GARMIN_RESPONSE_INVALID")
        allowed = {
            "distance", "duration", "movingDuration", "elapsedDuration", "averageSpeed",
            "averageHR", "maxHR", "avgPower", "averagePower", "maxPower", "normPower",
            "normalizedPower", "lapCount", "hasSplits", "hasIntensityIntervals",
        }
        summary = {
            key: value for key, value in raw_summary.items()
            if key in allowed or re.fullmatch(r"fastestSplit_\d+", key)
        }
        return {"summary": summary, "splits": raw_splits}