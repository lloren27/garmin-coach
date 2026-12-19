"""Athlete profile for the web: personal data, thresholds, effort tests and connected platforms.

The profile document is the same one the Telegram /perfil command and the coach read
(sync_state key "athlete_profile"), so whatever the user saves here is what the coach uses.
"""
from __future__ import annotations

import re
from dataclasses import dataclass
from datetime import datetime
from typing import Any


class ProfileInputError(ValueError):
    pass


@dataclass(frozen=True)
class Field:
    key: str
    kind: str  # "int", "float", "pace", "text", "choice", "bool", "multi", "numbers", "limitations"
    minimum: float | None = None
    maximum: float | None = None
    max_length: int = 0
    choices: tuple[str, ...] = ()


FIELDS: dict[str, Field] = {field.key: field for field in (
    Field("name", "text", max_length=80),
    Field("sex", "choice", choices=("hombre", "mujer", "otro")),
    Field("age", "int", 12, 90),
    Field("height_cm", "float", 100, 230),
    Field("weight_kg", "float", 35, 200),
    Field("ftp", "int", 50, 600),
    Field("max_hr", "int", 90, 230),
    Field("resting_hr", "int", 30, 100),
    Field("lactate_hr", "int", 90, 220),
    Field("vt1_hr", "int", 70, 190),
    Field("vt2_hr", "int", 90, 220),
    Field("vt1_power", "int", 50, 600),
    Field("vt2_power", "int", 50, 600),
    Field("max_power", "int", 100, 1000),
    Field("vo2max", "float", 25, 90),
    Field("running_threshold_pace", "pace"),
    Field("notes", "text", max_length=500),
    # Strength profile (Stage 7, docs/superpowers/specs/2026-12-19-strength-training-rules.md §1).
    Field("strength_load_experience", "choice", choices=("ninguna", "algo", "habitual")),
    Field("strength_jump_experience", "choice", choices=("ninguna", "suaves", "habitual")),
    Field("strength_equipment", "multi", choices=("peso_corporal", "bandas", "mancuernas", "barra", "maquinas", "cajon")),
    Field("strength_dumbbells_kg", "numbers", 0.5, 100),
    Field("strength_session_minutes", "choice_int", choices=("20", "30", "45")),
    Field("strength_limitations", "limitations"),
    Field("strength_same_day_ok", "bool"),
    Field("strength_bike_handling", "bool"),
)}

LIMITATION_TYPES = ("resuelto", "sintomas", "restriccion")
LIMITATION_ZONES = ("rodilla", "tobillo", "cadera", "lumbar", "hombro", "otra")
LIMITATION_MOVEMENTS = ("sentadilla_profunda", "zancada", "saltos", "peso_muerto", "carga_espalda", "gemelo_de_pie",
                        "por_encima_cabeza", "excentrico")

PACE = re.compile(r"^([2-9]|1[0-2]):([0-5][0-9])$")


def _clean(field: Field, value: Any) -> Any:
    if value is None or (isinstance(value, str) and not value.strip()):
        return None
    if field.kind == "bool":
        if not isinstance(value, bool):
            raise ProfileInputError(f"{field.key} must be true or false")
        return value
    if field.kind == "choice_int":
        if isinstance(value, bool) or str(value) not in field.choices:
            raise ProfileInputError(f"{field.key} must be one of {', '.join(field.choices)}")
        return int(value)
    if field.kind == "multi":
        if not isinstance(value, list) or any(item not in field.choices for item in value):
            raise ProfileInputError(f"{field.key} must list some of {', '.join(field.choices)}")
        return sorted(set(value), key=field.choices.index) or None
    if field.kind == "numbers":
        if not isinstance(value, list) or len(value) > 30 or any(
                isinstance(v, bool) or not isinstance(v, (int, float)) or not field.minimum <= v <= field.maximum
                for v in value):
            raise ProfileInputError(f"{field.key} must list weights between {field.minimum:g} and {field.maximum:g}")
        return sorted({round(float(v), 1) for v in value}) or None
    if field.kind == "limitations":
        if not isinstance(value, list) or len(value) > 10:
            raise ProfileInputError(f"{field.key} must be a list of up to 10 items")
        out = []
        for item in value:
            if not isinstance(item, dict) or item.get("type") not in LIMITATION_TYPES:
                raise ProfileInputError("Each limitation needs a type: resuelto, sintomas or restriccion")
            zone, movement = item.get("zone") or None, item.get("movement") or None
            if zone is not None and zone not in LIMITATION_ZONES or movement is not None and movement not in LIMITATION_MOVEMENTS:
                raise ProfileInputError("Unknown limitation zone or movement")
            if zone is None and movement is None:
                raise ProfileInputError("Each limitation needs a zone or a movement")
            note = str(item.get("note") or "").strip()[:200]
            out.append({"type": item["type"], **({"zone": zone} if zone else {}),
                        **({"movement": movement} if movement else {}), **({"note": note} if note else {})})
        return out or None
    if field.kind in {"int", "float"}:
        if isinstance(value, bool):
            raise ProfileInputError(f"{field.key} must be a number")
        try:
            number = float(str(value).replace(",", ".")) if isinstance(value, str) else float(value)
        except (TypeError, ValueError):
            raise ProfileInputError(f"{field.key} must be a number")
        if not field.minimum <= number <= field.maximum:
            raise ProfileInputError(f"{field.key} must be between {field.minimum:g} and {field.maximum:g}")
        return int(round(number)) if field.kind == "int" else round(number, 1)
    if not isinstance(value, str):
        raise ProfileInputError(f"{field.key} must be text")
    text = value.strip()
    if field.kind == "pace":
        if not PACE.match(text):
            raise ProfileInputError(f"{field.key} must be M:SS per km")
        return text
    if field.kind == "choice":
        if text not in field.choices:
            raise ProfileInputError(f"{field.key} must be one of {', '.join(field.choices)}")
        return text
    if len(text) > field.max_length:
        raise ProfileInputError(f"{field.key} is too long")
    return text


def validate_update(payload: Any) -> dict[str, Any]:
    """Validated changes; a None value means "clear this field"."""
    if not isinstance(payload, dict) or not payload:
        raise ProfileInputError("Invalid profile update")
    unknown = sorted(set(payload) - set(FIELDS))
    if unknown:
        raise ProfileInputError(f"Unknown profile field: {unknown[0]}")
    return {key: _clean(FIELDS[key], value) for key, value in payload.items()}


def profile_payload(document: Any) -> dict[str, Any]:
    if not isinstance(document, dict):
        return {}
    profile = document.get("profile", document)
    return dict(profile) if isinstance(profile, dict) else {}


def apply_update(document: Any, update: dict[str, Any], owner_id: str | None = None) -> dict[str, Any]:
    profile = profile_payload(document)
    profile.pop("raw", None)
    if owner_id and "user_id" not in profile:
        profile["user_id"] = owner_id
    for key, value in update.items():
        if value is None:
            profile.pop(key, None)
        else:
            profile[key] = value
    return profile


def lab_test_update(lab_test: dict[str, Any], overrides: Any = None) -> dict[str, Any]:
    """Profile values proposed by an effort test, optionally corrected by the user before applying."""
    proposed = {key: value for key, value in (lab_test.get("profile_update") or {}).items() if key in FIELDS}
    if overrides is not None:
        if not isinstance(overrides, dict):
            raise ProfileInputError("values must be an object")
        proposed.update(overrides)
    proposed = {key: value for key, value in proposed.items() if value not in (None, "")}
    if not proposed:
        raise ProfileInputError("The test has no values to apply")
    return validate_update(proposed)


def lab_test_view(item: dict[str, Any]) -> dict[str, Any]:
    source = item.get("source") if isinstance(item.get("source"), dict) else {}
    return {
        "id": item.get("id"),
        "created_at": item.get("created_at"),
        "applied_at": item.get("applied_at"),
        "status": item.get("status") or "pending",
        "name": source.get("name") or "Prueba de esfuerzo",
        "origin": "web" if source.get("origin") == "web" else "telegram",
        "test_date": (item.get("extracted") or {}).get("test_date"),
        "hr_zones": (item.get("extracted") or {}).get("hr_zones") or [],
        "extracted": item.get("extracted") or {},
        "profile_update": item.get("profile_update") or {},
        "notes": item.get("notes") or [],
    }


def _number(value: Any) -> float | None:
    if isinstance(value, dict):
        value = value.get("value")
    if isinstance(value, bool):
        return None
    if isinstance(value, (int, float)):
        return value
    try:
        return float(value) if isinstance(value, str) and value.strip() else None
    except ValueError:
        return None


def device_values(sync_document: Any) -> dict[str, dict[str, Any]]:
    """What the watches report, shown next to the user's own values (never saved automatically)."""
    payload = sync_document.get("payload") if isinstance(sync_document, dict) else None
    if not isinstance(payload, dict):
        return {}
    physiology = payload.get("physiology") if isinstance(payload.get("physiology"), dict) else {}
    wellness = payload.get("wellness") if isinstance(payload.get("wellness"), dict) else {}
    effective = wellness.get("effective") if isinstance(wellness.get("effective"), dict) else {}
    result: dict[str, dict[str, Any]] = {}

    def put(key: str, value: Any, source: str, when: Any = None) -> None:
        number = _number(value)
        if number is not None and number > 0:
            result[key] = {"value": round(number) if key != "vo2max" else round(number, 1),
                           "source": source, **({"date": str(when)[:10]} if when else {})}

    ftp = physiology.get("cycling_ftp") or {}
    put("ftp", ftp.get("ftp") or ftp.get("watts"), "garmin", ftp.get("date"))
    lactate = physiology.get("lactate_threshold") or {}
    put("lactate_hr", lactate.get("heart_rate"), "garmin", lactate.get("date"))
    max_metrics = physiology.get("max_metrics") or {}
    put("vo2max", max_metrics.get("vo2max_running") or max_metrics.get("vo2max_cycling"), "garmin")
    for key in ("resting_hr", "vo2max"):
        metric = effective.get(key)
        if key not in result and isinstance(metric, dict):
            put(key, metric.get("value"), str(metric.get("source") or "reloj"), effective.get("date"))
    return result


# Platforms trAIner reads today, and the ones planned. Connections are configured on the sync
# computer for now, so the web only shows their state.
PLATFORMS = (
    {"id": "garmin", "label": "Garmin Connect", "offers": "Actividades, vueltas, potencia y bienestar"},
    {"id": "intervals", "label": "intervals.icu", "offers": "Actividades, carga (CTL/ATL) y bienestar con VFC"},
    {"id": "zepp", "label": "Zepp (Amazfit)", "offers": "Sueño, pulso en reposo, estrés y carga"},
    {"id": "strava", "label": "Strava", "offers": "Solo resumen de actividades; sus términos limitan el análisis con IA"},
)
UPCOMING = (
    {"id": "coros", "label": "COROS", "offers": "Actividades y métricas de entrenamiento"},
    {"id": "suunto", "label": "Suunto", "offers": "Actividades y métricas de entrenamiento"},
    {"id": "polar", "label": "Polar", "offers": "Actividades, sueño y recuperación"},
    {"id": "whoop", "label": "WHOOP", "offers": "Recuperación, sueño y esfuerzo diario"},
    {"id": "wahoo", "label": "Wahoo", "offers": "Rutas y entrenamientos de ciclismo"},
    {"id": "apple_health", "label": "Apple Salud", "offers": "Bienestar y entrenamientos del iPhone y Apple Watch"},
)
CONNECTED = {"ok", "partial"}
ERROR = {"api_error", "invalid_data", "error", "auth_error", "unauthorized", "rate_limited"}


def _later(first: Any, second: Any) -> Any:
    def parsed(value: Any) -> datetime | None:
        try:
            return datetime.fromisoformat(str(value).replace("Z", "+00:00")) if value else None
        except ValueError:
            return None
    a, b = parsed(first), parsed(second)
    if a and b:
        return first if a >= b else second
    return first or second


def platforms(sync_document: Any) -> list[dict[str, Any]]:
    payload = sync_document.get("payload") if isinstance(sync_document, dict) else None
    payload = payload if isinstance(payload, dict) else {}
    wellness = payload.get("wellness") if isinstance(payload.get("wellness"), dict) else {}
    states = []
    for kind, source in (("activities", payload.get("activity_provider_status")),
                         ("wellness", wellness.get("provider_status"))):
        if isinstance(source, dict):
            states.append((kind, source))
    order = (payload.get("providers") or {}).get("activity_order") if isinstance(payload.get("providers"), dict) else None
    result = []
    for platform in PLATFORMS:
        seen = [(kind, state) for kind, source in states
                if isinstance(state := source.get(platform["id"]), dict)]
        statuses = {str(state.get("status") or "unknown") for _, state in seen}
        last_success = None
        for _, state in seen:
            last_success = _later(last_success, state.get("last_success_at"))
        if statuses & CONNECTED or (last_success and not statuses & ERROR):
            status = "connected"
        elif statuses & ERROR:
            status = "error"
        else:
            status = "not_connected"
        result.append({
            **platform,
            "status": status,
            "last_success_at": last_success,
            "data": sorted(kind for kind, state in seen if state.get("status") in CONNECTED),
            "priority": (order.index(platform["id"]) + 1) if isinstance(order, list) and platform["id"] in order else None,
        })
    return result


def build_view(profile_document: Any, sync_document: Any, lab_tests: list[dict[str, Any]],
               account: dict[str, Any] | None = None) -> dict[str, Any]:
    profile = {key: value for key, value in profile_payload(profile_document).items() if key in FIELDS}
    tests = [lab_test_view(item) for item in reversed(lab_tests or [])
             if isinstance(item, dict) and item.get("status") != "discarded"]
    return {
        "profile": profile,
        "updated_at": profile_document.get("updated_at") if isinstance(profile_document, dict) else None,
        "email": (account or {}).get("email"),
        "device_values": device_values(sync_document),
        "lab_tests": tests,
        "platforms": platforms(sync_document),
        "upcoming_platforms": [dict(item) for item in UPCOMING],
        "last_sync_at": sync_document.get("received_at") if isinstance(sync_document, dict) else None,
    }
