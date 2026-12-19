"""Strength rules for the goal planner (Stage 7).

Implements docs/superpowers/specs/2026-12-19-strength-training-rules.md (v2, with Carlos's review):
strength profile kept as attendance, declared experience and per-variant capacity; one rule for the
next load; phases as a ceiling with per-variant adaptation; exercises by pattern for the goal's sport;
a real time budget per session; optional jumps by type and response; placement in the week; limitations
without automatic clinical swaps; one reduction per week; and the checks on a generated week.

Nothing here is fixed for one athlete: exercises, loads and days come from the profile, the goal, the
equipment and the confirmed sets of whoever creates the plan. Age and sex change nothing.
Deterministic: no language model decides exercises, sets or loads.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from datetime import date, timedelta
import math
import re
from typing import Any, Iterable

# ---------------------------------------------------------------- profile values

LOAD_EXPERIENCE = ("ninguna", "algo", "habitual")
JUMP_EXPERIENCE = ("ninguna", "suaves", "habitual")
EQUIPMENT = ("peso_corporal", "bandas", "mancuernas", "barra", "maquinas", "cajon")
SESSION_MINUTES = (20, 30, 45)
LIMITATION_TYPES = ("resuelto", "sintomas", "restriccion")
ZONES = ("rodilla", "tobillo", "cadera", "lumbar", "hombro", "otra")
# Movements a person can name as provoking symptoms or restricted (tags on the library entries).
MOVEMENTS = {
    "sentadilla_profunda": "Sentadilla profunda",
    "zancada": "Zancada o sentadilla búlgara",
    "saltos": "Saltos",
    "peso_muerto": "Peso muerto o bisagra con carga",
    "carga_espalda": "Carga sobre la espalda (barra)",
    "gemelo_de_pie": "Gemelo de pie con peso",
    "por_encima_cabeza": "Brazos por encima de la cabeza",
    "excentrico": "Bajadas lentas (excéntricos)",
}
# Only to OMIT a block when a zone (without a named movement) provokes symptoms: never to substitute.
ZONE_PATTERNS = {
    "rodilla": {"knee", "jump", "eccentric"},
    "tobillo": {"calf", "jump"},
    "cadera": {"hip_lateral"},
    "lumbar": {"hinge", "hip_power"},
    "hombro": {"upper_push", "upper_pull"},
}

DEFAULT_MINUTES = 30
STALE_DAYS = 28          # no logged strength for 4 weeks: ask whether they kept training
NO_PROGRESS_DAYS = 14    # no confirmed session for 2 weeks: repeat the last tolerated weight
ADAPTATION_SESSIONS = 4  # confirmed sessions of a variant (with RIR and "la domino") before phase ranges
MAX_JUMP_PCT = 0.10      # a next available weight above +10 % is not forced
LOWER_UP, UPPER_UP = 0.05, 0.025

# ---------------------------------------------------------------- exercise library

@dataclass(frozen=True)
class Exercise:
    id: str
    name: str
    pattern: str                 # knee, hinge, calf, hip_lateral, core, upper_pull, upper_push, grip, hip_power, eccentric, jump
    equipment: tuple[str, ...]   # any of these is enough
    load: str                    # barbell, dumbbell, machine, bodyweight, band, kettlebell
    technique: str
    unilateral: bool = False
    tags: tuple[str, ...] = ()   # movements (MOVEMENTS keys)
    group: str = "personalizado"  # muscle group used by the strength log score (app/strength.py)
    aliases: tuple[str, ...] = ()
    hold: bool = False           # sets are seconds, not reps
    demand: int = 0              # jumps: 1 low, 2 medium, 3 high
    unit: str = "reps"           # jumps: contactos, saltos, por pierna
    bilateral_first: bool = True  # preferred as the bilateral principal

    @property
    def lower(self) -> bool:
        return self.pattern in {"knee", "hinge", "calf", "hip_lateral", "hip_power", "eccentric", "jump"}


E = Exercise
LIBRARY: dict[str, Exercise] = {e.id: e for e in (
    # knee dominant
    E("prensa", "Prensa", "knee", ("maquinas",), "machine",
      "Pies a la anchura de la cadera; baja hasta donde mantengas la lumbar apoyada.", group="cuadriceps/gluteo",
      aliases=("prensa", "leg press")),
    E("sentadilla", "Sentadilla con barra", "knee", ("barra",), "barbell",
      "Barra sobre la espalda, rodillas en la línea de los pies, tronco firme.",
      tags=("sentadilla_profunda", "carga_espalda"), group="cuadriceps/gluteo", aliases=("sentadilla", "squat")),
    E("sentadilla_goblet", "Sentadilla goblet", "knee", ("mancuernas",), "dumbbell",
      "Mancuerna o kettlebell pegada al pecho, codos dentro, baja controlado.",
      tags=("sentadilla_profunda",), group="cuadriceps/gluteo", aliases=("goblet", "sentadilla goblet")),
    E("zancada_split_squat", "Sentadilla búlgara", "knee", ("mancuernas", "peso_corporal"), "dumbbell",
      "Pie de atrás en un banco; la rodilla de delante sigue la línea del pie.", unilateral=True,
      tags=("zancada",), group="cuadriceps/gluteo", bilateral_first=False,
      aliases=("bulgara", "bulgaras", "split squat", "zancada", "zancadas", "sentadilla bulgara")),
    E("step_up", "Step-up con mancuernas", "knee", ("cajon",), "dumbbell",
      "Sube empujando con la pierna de arriba, sin impulsarte con la de abajo.", unilateral=True,
      group="cuadriceps/gluteo", bilateral_first=False, aliases=("step up", "step-up", "subida al cajon")),
    E("sentadilla_libre", "Sentadilla sin carga", "knee", ("peso_corporal",), "bodyweight",
      "Baja controlado en 2–3 s y sube con decisión.", tags=("sentadilla_profunda",), group="cuadriceps/gluteo",
      aliases=("sentadilla sin carga", "sentadilla libre", "air squat")),
    # hip hinge
    E("peso_muerto_rumano", "Peso muerto rumano con barra", "hinge", ("barra",), "barbell",
      "Cadera atrás, espalda neutra, barra pegada a las piernas; para al notar los isquios.",
      tags=("peso_muerto",), group="isquios/gluteo", aliases=("peso muerto rumano", "rumano", "rdl")),
    E("rdl_mancuernas", "Peso muerto rumano con mancuernas", "hinge", ("mancuernas",), "dumbbell",
      "Cadera atrás, espalda neutra, mancuernas cerca de las piernas.", tags=("peso_muerto",),
      group="isquios/gluteo", aliases=("rumano con mancuernas", "rdl mancuernas")),
    E("hip_thrust", "Hip thrust", "hinge", ("barra", "mancuernas"), "barbell",
      "Espalda apoyada en el banco, empuja con los talones y aprieta el glúteo arriba.", group="gluteo",
      aliases=("hip thrust", "puente gluteo", "puente gluteos")),
    E("puente_una_pierna", "Puente de glúteo a una pierna", "hinge", ("peso_corporal",), "bodyweight",
      "Cadera alta y nivelada, sin arquear la lumbar.", unilateral=True, group="gluteo",
      aliases=("puente a una pierna", "single leg bridge")),
    E("kettlebell_swing", "Kettlebell swing", "hip_power", ("mancuernas",), "kettlebell",
      "Bisagra balística: la cadera impulsa la pesa, los brazos solo la guían. Pies apoyados.",
      tags=("peso_muerto",), group="isquios/gluteo", aliases=("swing", "kettlebell swing")),
    # calf
    E("gemelo", "Elevación de talones de pie", "calf", ("peso_corporal", "mancuernas", "maquinas"), "dumbbell",
      "Rodilla estirada, sube hasta la punta y baja en 2–3 s.", tags=("gemelo_de_pie",), group="gemelo/soleo",
      aliases=("gemelo", "gemelos", "calf raise", "elevacion de talones")),
    E("soleo", "Sóleo sentado (rodilla flexionada)", "calf", ("mancuernas", "maquinas"), "dumbbell",
      "Sentado con peso sobre las rodillas, sube y baja lento.", group="gemelo/soleo", aliases=("soleo", "soleos")),
    # hip lateral and core
    E("abduccion_banda", "Abducción con banda (monster walk)", "hip_lateral", ("bandas",), "band",
      "Banda en las rodillas o tobillos, pasos laterales sin balancear el tronco.", group="gluteo",
      aliases=("monster walk", "abduccion con banda")),
    E("abduccion_suelo", "Abducción tumbado de lado", "hip_lateral", ("peso_corporal",), "bodyweight",
      "Pierna de arriba ligeramente atrás, sube sin rotar la cadera.", unilateral=True, group="gluteo",
      aliases=("abduccion tumbado", "abduccion")),
    E("pallof_press", "Pallof press", "core", ("bandas", "maquinas"), "band",
      "De lado a la banda, empuja al frente sin dejar que el tronco gire.", unilateral=True, group="core",
      aliases=("pallof", "pallof press")),
    E("plancha_lateral", "Plancha lateral", "core", ("peso_corporal",), "bodyweight",
      "Cuerpo en línea, cadera alta.", unilateral=True, hold=True, group="core",
      aliases=("plancha lateral", "side plank")),
    E("plancha", "Plancha frontal", "core", ("peso_corporal",), "bodyweight",
      "Glúteo apretado, sin hundir la lumbar.", hold=True, group="core", aliases=("plancha",)),
    E("bird_dog", "Bird dog", "core", ("peso_corporal",), "bodyweight",
      "Brazo y pierna contrarios, sin girar la cadera; 2 s arriba.", unilateral=True, group="core",
      aliases=("bird dog",)),
    E("dead_bug", "Dead bug", "core", ("peso_corporal",), "bodyweight",
      "Lumbar pegada al suelo mientras bajas brazo y pierna contrarios.", unilateral=True, group="core",
      aliases=("dead bug",)),
    # upper body and grip
    E("remo", "Remo con mancuerna a una mano", "upper_pull", ("mancuernas",), "dumbbell",
      "Apoyado en un banco, lleva el codo hacia la cadera.", unilateral=True, group="espalda", aliases=("remo",)),
    E("jalon", "Jalón al pecho", "upper_pull", ("maquinas",), "machine",
      "Pecho alto, lleva la barra a la clavícula.", group="espalda",
      aliases=("jalon", "jalon al pecho", "dominadas", "dominada")),
    E("remo_banda", "Remo con banda", "upper_pull", ("bandas",), "band",
      "Codos atrás y escápulas juntas.", group="espalda", aliases=("remo con banda",)),
    E("press_flexiones", "Flexiones", "upper_push", ("peso_corporal",), "bodyweight",
      "Cuerpo en línea; en plano inclinado si hace falta.", group="empuje",
      aliases=("flexiones", "flexion", "press banca", "press")),
    E("press_vertical", "Press de hombro con mancuernas", "upper_push", ("mancuernas",), "dumbbell",
      "Sin arquear la lumbar.", tags=("por_encima_cabeza",), group="empuje",
      aliases=("press vertical", "press militar", "hombro", "hombros")),
    E("farmer_carry", "Paseo del granjero", "grip", ("mancuernas",), "dumbbell",
      "Una mancuerna pesada en cada mano, camina erguido 30–40 m.", hold=True, group="core",
      aliases=("farmer", "farmer carry", "paseo del granjero")),
    # eccentric (trail descents)
    E("step_down", "Step-down lento", "eccentric", ("cajon", "peso_corporal"), "bodyweight",
      "Baja del escalón en 3–4 s con la rodilla alineada.", unilateral=True, tags=("excentrico",),
      group="cuadriceps/gluteo", aliases=("step down", "step-down")),
    # jumps
    E("pogo", "Saltos pogo", "jump", ("peso_corporal",), "bodyweight",
      "Saltitos rápidos con los tobillos, rodillas casi estiradas.", tags=("saltos",), demand=1, unit="contactos",
      group="gemelo/soleo", aliases=("pogo", "saltos pogo")),
    E("comba", "Comba", "jump", ("peso_corporal",), "bodyweight", "Saltos bajos y rítmicos.", tags=("saltos",),
      demand=1, unit="contactos", group="gemelo/soleo", aliases=("comba", "saltos de comba")),
    E("salto_cajon", "Saltos al cajón (subiendo)", "jump", ("cajon",), "bodyweight",
      "Salta, aterriza suave arriba y baja andando.", tags=("saltos",), demand=2, unit="saltos",
      group="cuadriceps/gluteo", aliases=("salto al cajon", "saltos al cajon", "box jump")),
    E("salto_vertical", "Salto vertical con contramovimiento", "jump", ("peso_corporal",), "bodyweight",
      "Baja rápido, salta alto y aterriza suave; pausa entre saltos.", tags=("saltos",), demand=2, unit="saltos",
      group="cuadriceps/gluteo", aliases=("salto vertical", "cmj")),
    E("multisaltos", "Multisaltos", "jump", ("peso_corporal",), "bodyweight",
      "Zancadas saltadas largas y elásticas en llano.", tags=("saltos",), demand=3, unit="por pierna",
      unilateral=True, group="cuadriceps/gluteo", aliases=("multisaltos", "bounding")),
)}
PATTERN_LABELS = {"knee": "pierna", "hinge": "cadera", "calf": "gemelo", "hip_lateral": "cadera lateral",
                  "core": "core", "upper_pull": "tracción", "upper_push": "empuje", "grip": "agarre",
                  "hip_power": "potencia de cadera", "eccentric": "excéntrico", "jump": "saltos"}
# Library preference per pattern (first available wins after the variants the person masters).
PREFERENCE = {
    "knee": ("prensa", "sentadilla", "sentadilla_goblet", "zancada_split_squat", "step_up", "sentadilla_libre"),
    "knee_uni": ("zancada_split_squat", "step_up", "prensa", "sentadilla_goblet", "sentadilla", "sentadilla_libre"),
    "hinge": ("peso_muerto_rumano", "rdl_mancuernas", "hip_thrust", "puente_una_pierna"),
    "hinge_glute": ("hip_thrust", "puente_una_pierna", "peso_muerto_rumano", "rdl_mancuernas"),
    "calf": ("gemelo", "soleo"),
    "soleus": ("soleo", "gemelo"),
    "hip_lateral": ("abduccion_banda", "abduccion_suelo"),
    "core": ("pallof_press", "plancha_lateral", "dead_bug", "plancha", "bird_dog"),
    "core_back": ("plancha", "bird_dog", "dead_bug", "plancha_lateral"),
    "upper_pull": ("jalon", "remo", "remo_banda"),
    "upper_push": ("press_flexiones", "press_vertical"),
    "grip": ("farmer_carry",),
    "eccentric": ("step_down",),
}
# Jump ladder: (exercise ids by preference, sets, count). Each step raises ONE dimension.
JUMP_LADDER = (
    (("pogo", "comba"), 2, 10),
    (("pogo", "comba"), 3, 10),
    (("salto_cajon", "salto_vertical"), 2, 5),
    (("salto_cajon", "salto_vertical"), 3, 5),
    (("multisaltos",), 2, 5),
    (("multisaltos",), 3, 5),
)
JUMP_CAP = {"run": 5, "bike": 3}
ALIASES = sorted(((alias, e.id) for e in LIBRARY.values() for alias in e.aliases), key=lambda x: -len(x[0]))


def match_exercise(text: str) -> Exercise | None:
    """Library exercise named in a log line (longest alias first)."""
    normalized = _normalize(text)
    for alias, exercise_id in ALIASES:
        if re.search(rf"(?<![a-z]){re.escape(alias)}(?![a-z])", normalized):
            return LIBRARY[exercise_id]
    return None


# ---------------------------------------------------------------- profile

@dataclass
class Limitation:
    type: str
    zone: str | None = None
    movement: str | None = None
    note: str = ""


@dataclass
class StrengthProfile:
    load_experience: str | None = None   # None = unknown
    jump_experience: str = "ninguna"
    equipment: tuple[str, ...] = ("peso_corporal",)
    dumbbells_kg: tuple[float, ...] = ()
    minutes: int = DEFAULT_MINUTES
    limitations: tuple[Limitation, ...] = ()
    same_day_ok: bool = False
    bike_handling: bool = False
    missing: tuple[str, ...] = ()


def parse_profile(profile: dict[str, Any] | None) -> StrengthProfile:
    profile = profile or {}
    missing = []
    experience = profile.get("strength_load_experience")
    if experience not in LOAD_EXPERIENCE:
        experience = None
        missing.append("experiencia con cargas")
    jumps = profile.get("strength_jump_experience")
    if jumps not in JUMP_EXPERIENCE:
        jumps = "ninguna"
    equipment = tuple(e for e in profile.get("strength_equipment") or () if e in EQUIPMENT)
    if not equipment:
        missing.append("material")
        equipment = ("peso_corporal",)
    elif "peso_corporal" not in equipment:
        equipment = equipment + ("peso_corporal",)
    dumbbells = tuple(sorted({float(v) for v in profile.get("strength_dumbbells_kg") or ()
                              if isinstance(v, (int, float)) and not isinstance(v, bool) and 0 < v <= 100}))
    minutes = profile.get("strength_session_minutes")
    if minutes not in SESSION_MINUTES:
        minutes = DEFAULT_MINUTES
    limitations = []
    for item in profile.get("strength_limitations") or ():
        if not isinstance(item, dict) or item.get("type") not in LIMITATION_TYPES:
            continue
        zone = item.get("zone") if item.get("zone") in ZONES else None
        movement = item.get("movement") if item.get("movement") in MOVEMENTS else None
        if zone is None and movement is None:
            continue
        limitations.append(Limitation(item["type"], zone, movement, str(item.get("note") or "")[:200]))
    return StrengthProfile(experience, jumps, equipment, dumbbells, minutes, tuple(limitations),
                           profile.get("strength_same_day_ok") is True, profile.get("strength_bike_handling") is True,
                           tuple(missing))


# ---------------------------------------------------------------- log: attendance and capacity

@dataclass
class SetRecord:
    day: date
    exercise_id: str
    weight: float | None
    reps: list[int]
    last_rir: float | None       # None = effort unknown
    rir_sets: list[float] | None
    per_hand: bool | None
    machine: str | None
    target: dict[str, Any] | None
    mastered: bool
    tolerated: bool | None


def _entry_rir(entry: dict[str, Any]) -> tuple[float | None, list[float] | None]:
    """RIR of the last set (and per set) when the log says which set it belongs to."""
    rir_sets = entry.get("rir_sets")
    if isinstance(rir_sets, list) and rir_sets and all(isinstance(v, (int, float)) for v in rir_sets):
        return float(rir_sets[-1]), [float(v) for v in rir_sets]
    reps = entry.get("reps") or []
    scope = entry.get("rir_scope")
    rir = entry.get("rir")
    if rir is None and entry.get("rpe") is not None and entry.get("rpe_scope", "set") == "set":
        rir = 10 - float(entry["rpe"])  # RPE of the set on the reps-in-reserve scale only
    if rir is None:
        return None, None
    if scope == "last" or len(reps) <= 1 or len(set(reps)) == 1:
        return float(rir), None
    return None, None  # "8/7/6, RIR 2": which set? effort unknown


def _session_day(session: dict[str, Any]) -> date | None:
    for key in ("plan_date", "completed_at", "started_at", "date"):
        value = session.get(key)
        if value:
            try:
                return date.fromisoformat(str(value)[:10])
            except ValueError:
                continue
    return None


@dataclass
class StrengthLog:
    attendance: list[date]
    records: dict[str, list[SetRecord]]
    last_logged: date | None
    feedback: list[tuple[date, dict[str, Any]]]
    lower_sets_by_week: dict[date, int]


def read_log(sessions: list[dict[str, Any]] | None, activities: list[dict[str, Any]] | None, today: date) -> StrengthLog:
    """Attendance (log + watches, one per day), confirmed sets per variant, feedback and weekly leg sets."""
    attendance: set[date] = set()
    records: dict[str, list[SetRecord]] = {}
    feedback = []
    lower_by_week: dict[date, int] = {}
    last_logged = None
    for session in sessions or []:
        if not isinstance(session, dict) or session.get("status", "completed") != "completed":
            continue
        day = _session_day(session)
        if day is None or day > today:
            continue
        attendance.add(day)
        last_logged = max(last_logged, day) if last_logged else day
        if isinstance(session.get("feedback"), dict):
            feedback.append((day, session["feedback"]))
        for entry in session.get("entries") or []:
            if not isinstance(entry, dict) or entry.get("confirmed") is False:
                continue
            exercise_id = entry.get("variant_id") or entry.get("exercise_id")
            if not exercise_id:
                found = match_exercise(str(entry.get("exercise_name") or ""))
                exercise_id = found.id if found else None
            if not exercise_id:
                continue
            reps = [int(r) for r in entry.get("reps") or [] if isinstance(r, (int, float))]
            last_rir, rir_sets = _entry_rir(entry)
            weight = entry.get("weight_kg")
            records.setdefault(exercise_id, []).append(SetRecord(
                day, exercise_id, float(weight) if isinstance(weight, (int, float)) else None, reps, last_rir,
                rir_sets, entry.get("per_hand") if isinstance(entry.get("per_hand"), bool) else None,
                entry.get("machine") or None, entry.get("target") if isinstance(entry.get("target"), dict) else None,
                entry.get("mastered") is True,
                entry.get("tolerated") if isinstance(entry.get("tolerated"), bool) else None))
            exercise = LIBRARY.get(exercise_id)
            if exercise and exercise.lower and exercise.pattern != "jump":
                week = day - timedelta(days=day.weekday())
                lower_by_week[week] = lower_by_week.get(week, 0) + max(len(reps), int(entry.get("sets") or 0))
    for activity in activities or []:
        if str(activity.get("sport") or "").lower() == "strength":
            try:
                day = date.fromisoformat(str(activity.get("date"))[:10])
            except ValueError:
                continue
            if day <= today:
                attendance.add(day)
    for items in records.values():
        items.sort(key=lambda r: r.day, reverse=True)
    return StrengthLog(sorted(attendance), records, last_logged, sorted(feedback, key=lambda f: f[0]), lower_by_week)


# ---------------------------------------------------------------- loads

def effective_load(exercise: Exercise, profile: StrengthProfile) -> str:
    """How this person loads the exercise with their equipment (a split squat without dumbbells is bodyweight)."""
    needs = {"barbell": "barra", "dumbbell": "mancuernas", "kettlebell": "mancuernas", "machine": "maquinas",
             "band": "bandas"}.get(exercise.load)
    if needs and needs not in profile.equipment:
        if exercise.id == "hip_thrust" and "mancuernas" in profile.equipment:
            return "dumbbell"
        if exercise.load == "band" and "maquinas" in profile.equipment:
            return "machine"  # the same movement on a cable machine
        return "bodyweight"
    return exercise.load


def available_weights(exercise: Exercise, profile: StrengthProfile) -> list[float] | None:
    """Weights the person can actually load for this exercise; None when it has no load."""
    load = effective_load(exercise, profile)
    if load == "barbell":
        return [20 + 2.5 * i for i in range(0, 121)]
    if load in {"dumbbell", "kettlebell"}:
        if profile.dumbbells_kg:
            return list(profile.dumbbells_kg)
        return [2.0 * i for i in range(1, 31)]
    if load == "machine":
        return [5.0 * i for i in range(1, 81)]
    return None


def _round_down(value: float, weights: list[float] | None) -> float:
    if not weights:
        return value
    lower = [w for w in weights if w <= value + 1e-9]
    return lower[-1] if lower else weights[0]


def e1rm(weight: float, reps: int, rir: float) -> float:
    return weight * (1 + (reps + rir) / 30)


def _fmt(value: float) -> str:
    return (f"{value:.1f}".rstrip("0").rstrip(".")).replace(".", ",")


@dataclass
class Prescription:
    sets: int
    reps: tuple[int, int] | None    # None for holds
    rir: tuple[int, int]
    rest_s: int
    hold_s: int | None = None


def _comparable(records: list[SetRecord]) -> list[SetRecord]:
    """Records of the same basis as the latest (per hand or total, same machine): nothing transfers."""
    if not records:
        return []
    head = records[0]
    return [r for r in records if r.per_hand == head.per_hand and r.machine == head.machine]


def _complete(record: SetRecord, low: int | None) -> bool:
    if not record.reps:
        return False
    target_low = (record.target or {}).get("reps_low") or low
    if target_low:
        return min(record.reps) >= int(target_low)
    return len(set(record.reps)) == 1


def _failed(record: SetRecord, rir_low: int) -> bool:
    target_rir = (record.target or {}).get("rir_low", rir_low)
    low = (record.target or {}).get("reps_low")
    missed = bool(low and record.reps and min(record.reps) < int(low))
    too_hard = record.last_rir is not None and record.last_rir <= float(target_rir) - 2
    return missed or too_hard or record.tolerated is False


SINGLE_IMPLEMENT = {"sentadilla_goblet"}


def span(pair, sep: str = "–") -> str:
    """«2» when a range is a single value, «8–12» otherwise."""
    low, high = pair[0], pair[1]
    return f"{_fmt(low)}" if low == high else f"{_fmt(low)}{sep}{_fmt(high)}"


def next_load(exercise: Exercise, rx: Prescription, log: StrengthLog, profile: StrengthProfile, today: date, *,
              hold: bool = False, allow_progress: bool = True) -> dict[str, Any]:
    """The single answer to «¿qué peso pongo hoy?» (spec 2)."""
    weights = available_weights(exercise, profile)
    load_kind = effective_load(exercise, profile)
    # One dumbbell held with both hands (goblet) is not a per-hand load.
    per_hand = load_kind == "dumbbell" and exercise.pattern not in {"grip"} and exercise.id not in SINGLE_IMPLEMENT
    if weights is None:
        return {"kg": None, "text": "banda" if load_kind == "band" else "peso corporal", "rule": "bodyweight"}
    records = [r for r in _comparable(log.records.get(exercise.id, [])) if r.weight]
    hand = " por mano" if per_hand else ""
    calibrate = {"kg": None, "rule": "calibrate", "per_hand": per_hand,
                 "text": f"elige un peso con el que terminarías cada serie con {rx.rir[0]}–{max(rx.rir[1], rx.rir[0] + 1)} repeticiones "
                         "de margen y anótalo"}
    if not records:
        return calibrate
    tolerated = [r for r in records if not _failed(r, rx.rir[0])]
    reference = tolerated[0] if tolerated else records[0]
    out = {"per_hand": records[0].per_hand if records[0].per_hand is not None else per_hand}
    hand = " por mano" if out["per_hand"] else ""

    def result(kg: float, rule: str, note: str = "") -> dict[str, Any]:
        return {**out, "kg": kg, "rule": rule, "text": f"{_fmt(kg)} kg{hand}" + (f" ({note})" if note else "")}

    last = records[0]
    # 1. keep or lower
    if _failed(last, rx.rir[0]):
        if len(records) >= 2 and _failed(records[1], rx.rir[0]):
            lower = [w for w in weights if w < last.weight] or [last.weight]
            kg = min(lower, key=lambda w: abs(w - last.weight * 0.95))
            return result(kg, "lower", "−5 %: dos sesiones duras seguidas")
        return result(reference.weight, "keep", "repite el último peso bien tolerado")
    if not allow_progress:
        return result(reference.weight, "keep", "repite el último peso bien tolerado")
    # 2. effort unknown
    if last.last_rir is None:
        return result(last.weight, "keep", "sin RIR anotado: repite y anota el margen")
    # range change: orient with the estimated 1RM from a recent reliable set
    target = last.target or {}
    if rx.reps and target.get("reps_high") and target.get("reps_high") != rx.reps[1]:
        recent = [r for r in records if r.last_rir is not None and r.last_rir <= 3 and (today - r.day).days <= 42]
        if recent:
            best = max(e1rm(r.weight, r.reps[-1], r.last_rir) for r in recent if r.reps)
            kg = _round_down(best / (1 + (rx.reps[1] + rx.rir[0]) / 30), weights)
            return result(kg, "range", "nuevo rango, orientado por tu 1RM estimado")
        return result(reference.weight, "keep", "nuevo rango: parte de aquí y ajusta al RIR")
    # 3. double progression
    high = rx.reps[1] if rx.reps else None
    last_two = records[:2]
    if (high and len(last_two) == 2
            and all(r.reps and min(r.reps) >= high and r.last_rir is not None and r.last_rir >= rx.rir[0]
                    for r in last_two)):
        current = last.weight
        up = LOWER_UP if exercise.lower else UPPER_UP
        within = [w for w in weights if current < w <= current * (1 + up) + 1e-9]
        if within:
            return result(within[-1], "up", "subes: completaste el rango dos veces")
        above = [w for w in weights if w > current]
        if above and (above[0] - current) / current <= MAX_JUMP_PCT:
            return result(above[0], "up", "subes: completaste el rango dos veces")
        return {**result(current, "within"), "progress": "una repetición más por serie o una serie más",
                "text": f"{_fmt(current)} kg{hand} (el siguiente peso sube más de un 10 %: haz una repetición más "
                        "por serie o una serie más)"}
    # 4. repeat
    return result(reference.weight, "keep")


# ---------------------------------------------------------------- context

@dataclass
class StrengthContext:
    sport: str                       # run or bike
    profile: StrengthProfile
    log: StrengthLog
    today: date
    category: str | None = None      # running category (5k … trail)
    bike_terrain: str | None = None  # road, gravel, mtb
    runs_per_week: int = 0
    pain: bool = False
    kept_training: bool | None = None
    stale: bool = False
    ask_kept_training: bool = False
    level_reasons: list[str] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)

    def capacity(self, exercise_id: str) -> list[SetRecord]:
        records = self.log.records.get(exercise_id, [])
        if self.stale and self.kept_training is not True:
            return []
        return records

    def adaptation(self, exercise_id: str) -> bool:
        """Adaptation prevails over the phase until the variant is known (spec 3)."""
        records = self.capacity(exercise_id)
        experience = self.profile.load_experience
        if not records:
            return experience != "habitual"
        if experience in {None, "ninguna"}:
            confirmed = {r.day for r in records if r.last_rir is not None}
            return len(confirmed) < ADAPTATION_SESSIONS or not any(r.mastered for r in records)
        return False


def context(*, sport: str, profile: dict[str, Any] | None, log_sessions: list[dict[str, Any]] | None,
            activities: list[dict[str, Any]] | None, today: date, category: str | None = None,
            goal_sports: Iterable[str] = (), runs_per_week: int = 0, pain: bool = False,
            kept_training: bool | None = None) -> StrengthContext:
    sprofile = parse_profile(profile)
    log = read_log(log_sessions, activities, today)
    sports = set(goal_sports)
    terrain = "gravel" if "gravel" in sports else "mtb" if "mtb" in sports else "road"
    ctx = StrengthContext(sport=sport, profile=sprofile, log=log, today=today, category=category,
                          bike_terrain=terrain if sport == "bike" else None, runs_per_week=runs_per_week, pain=pain,
                          kept_training=kept_training)
    if log.last_logged and (today - log.last_logged).days > STALE_DAYS:
        ctx.stale = True
        if kept_training is None:
            ctx.ask_kept_training = True
    return ctx  # a missing profile is shown in summary()["missing_profile"], not as a plan warning


# ---------------------------------------------------------------- phases and reductions

PHASE_CEILING = {"base": 2, "build": 2, "specific": 1, "taper": 1, "race": 0, "recovery": 1, "transition": 2}
PHASE_MAIN = {  # sets, reps low-high, RIR low-high, rest s
    "base": (3, 6, 10, 2, 3, 120),
    "build": (3, 4, 6, 2, 2, 150),
    "specific": (2, 4, 6, 2, 3, 150),
    "taper": (2, 3, 5, 3, 3, 150),
    "recovery": (3, 6, 10, 2, 3, 120),
    "transition": (3, 6, 10, 2, 3, 120),
}
ADAPT = Prescription(2, (10, 12), (3, 4), 90)
ACCESSORY = Prescription(2, (8, 12), (2, 3), 75)
CORE = Prescription(2, (8, 10), (2, 3), 45)
CORE_HOLD = Prescription(2, None, (2, 3), 45, hold_s=30)
REDUCTION_RANK = {"half_nojump": 3, "half": 2, "accessories": 1}


def sessions_for_week(ctx: StrengthContext, phase: str, setting: int, weeks_to_goal: int | None) -> int:
    ceiling = PHASE_CEILING.get(phase, 1)
    if phase == "taper" and weeks_to_goal != 2:
        ceiling = 0
    if phase == "specific" and setting >= 2:
        recent = [d for d in ctx.log.attendance if (ctx.today - d).days <= 28]
        if len(recent) >= 6:  # already tolerating two a week
            ceiling = 2
    if phase in {"transition"} and ctx.profile.load_experience == "habitual":
        ceiling = 3
    return max(0, min(setting, ceiling))


def week_reduction(ctx: StrengthContext, phase: str, level: str, level_reasons: list[str]) -> dict[str, Any] | None:
    """At most one reduction a week: the largest of the reasons, with the main cause (spec 8)."""
    options = []
    if level in {"controlled", "recovery"}:
        options.append(("half_nojump", "fatiga: " + (", ".join(level_reasons) or "el plan está en modo controlado")))
    if phase == "recovery":
        options.append(("half", "semana de recuperación"))
    recent_feedback = [f for d, f in ctx.log.feedback if (ctx.today - d).days <= 14
                       and (f.get("soreness_limits") or f.get("legs_heavy_key"))]
    if recent_feedback:
        options.append(("accessories", "nos dijiste que la fuerza te dejó las piernas cargadas"))
    this_week = ctx.today - timedelta(days=ctx.today.weekday())
    last_week = this_week - timedelta(days=7)
    last = ctx.log.lower_sets_by_week.get(last_week, 0)
    previous = sorted(ctx.log.lower_sets_by_week.get(last_week - timedelta(days=7 * i), 0) for i in range(1, 5))
    typical = previous[len(previous) // 2] if any(previous) else 0
    if typical and last > typical * 1.25 and _recovery_risk(last) >= 2:
        options.append(("accessories", f"la semana pasada hiciste {last} series de pierna, más de lo habitual ({typical})"))
    if not options:
        return None
    kind, cause = max(options, key=lambda o: REDUCTION_RANK[o[0]])
    return {"kind": kind, "cause": cause, "also": [c for k, c in options if c != cause]}


def _recovery_risk(lower_sets: int) -> int:
    """The same thresholds as app/strength.py strength_recovery_risk, used only as a signal."""
    return 2 if lower_sets >= 18 else 1 if lower_sets >= 10 else 0


def repeated_interference(ctx: StrengthContext) -> bool:
    hits = [d for d, f in ctx.log.feedback if (ctx.today - d).days <= 21 and f.get("legs_heavy_key")]
    return len(hits) >= 2


# ---------------------------------------------------------------- exercise choice

def blocked(exercise: Exercise, ctx: StrengthContext) -> str | None:
    """Why an exercise cannot go in the session (limitations, equipment), or None.

    A zone with symptoms (no movement named) omits its blocks, except a variant the person has already
    marked as tolerated. A named movement or a professional restriction is never offered.
    """
    if not set(exercise.equipment) & set(ctx.profile.equipment):
        return "material"
    for item in ctx.profile.limitations:
        if item.type == "resuelto":
            continue
        if item.movement and item.movement in exercise.tags:
            return "restricción" if item.type == "restriccion" else "síntomas"
        if item.movement is None and item.zone in ZONE_PATTERNS and exercise.pattern in ZONE_PATTERNS[item.zone]:
            if item.type == "restriccion":
                return "restricción"
            if not tolerated_known(exercise.id, ctx):
                return "síntomas"
    if ctx.pain and exercise.pattern == "jump":
        return "dolor"
    return None


def tolerated_known(exercise_id: str, ctx: StrengthContext) -> bool:
    return any(r.tolerated is True for r in ctx.log.records.get(exercise_id, []))


def choose(pattern_key: str, ctx: StrengthContext, used: set[str]) -> tuple[Exercise | None, str | None]:
    """The variant the person masters and tolerates first, then the library preference; and why not."""
    options = [LIBRARY[i] for i in PREFERENCE[pattern_key] if i not in used]
    reasons = []
    known = sorted((e for e in options if ctx.log.records.get(e.id)),
                   key=lambda e: ctx.log.records[e.id][0].day, reverse=True)
    for exercise in known + [e for e in options if e not in known]:
        why = blocked(exercise, ctx)
        if why:
            reasons.append(why)
            continue
        return exercise, None
    if "dolor" in reasons:
        return None, "dolor activo"
    if "síntomas" in reasons or "restricción" in reasons:
        return None, "molestias o restricción en ese movimiento"
    return None, "falta material"


def patterns_for(ctx: StrengthContext, focus: str) -> list[tuple[str, str]]:
    """(pattern key, role) by priority. Roles: main, main2, accessory, core, jump."""
    if ctx.sport == "bike":
        if focus == "B":
            out = [("knee_uni", "main"), ("hinge_glute", "main2"), ("upper_pull", "accessory")]
        else:
            out = [("knee", "main"), ("hinge", "main2"), ("core_back", "core"), ("upper_pull", "accessory")]
        if focus == "M":
            out = [("knee", "main"), ("hinge", "main2"), ("core_back", "core")]
        if ctx.bike_terrain in {"gravel", "mtb"} and ctx.profile.bike_handling:
            out.insert(2, ("grip", "accessory"))
        if ctx.runs_per_week >= 2:
            out.append(("calf", "accessory"))
        out.append(("jump", "jump"))
        return out
    calf = ("soleus" if focus == "B" else "calf", "accessory")
    if focus == "B":
        out = [("knee_uni", "main"), calf, ("jump", "jump"), ("hip_lateral", "accessory"), ("core", "core")]
    elif focus == "A":
        out = [("knee", "main"), calf, ("hinge", "accessory"), ("core", "core")]
    else:  # one session a week or maintenance: the most important of both
        out = [("knee", "main"), calf, ("jump", "jump"), ("hinge", "accessory"), ("core", "core")]
    if ctx.category == "trail":
        out.insert(2, ("eccentric", "accessory"))
    return out


# ---------------------------------------------------------------- jumps

def jump_step(ctx: StrengthContext, phase: str, reduction: dict[str, Any] | None,
              week_sessions: list[dict[str, Any]]) -> tuple[int | None, str | None]:
    """Ladder step for this week, or None and the reason (spec 5)."""
    done = [r for r in (ctx.log.records.get(i, []) for i in ("pogo", "comba", "salto_cajon", "salto_vertical",
                                                              "multisaltos")) for r in r]
    if ctx.profile.jump_experience == "ninguna" and not done:
        return None, "sin experiencia con saltos"
    if phase not in {"base", "build", "specific", "transition"}:
        return None, None
    if reduction and reduction["kind"] in {"half_nojump", "half"}:
        return None, reduction["cause"]
    if blocked(LIBRARY["pogo"], ctx):
        return None, "molestias, restricción o dolor"
    hills = [s for s in week_sessions if s.get("sport") == "running"
             and re.search(r"cuesta|subida|bajada|desnivel", f"{s.get('title')} {s.get('description')}", re.I)]
    if hills:
        return None, "esta semana ya hay cuestas o bajadas"
    cap = JUMP_CAP["bike" if ctx.sport == "bike" else "run"]
    if not done:
        start = 2 if ctx.profile.jump_experience == "habitual" else 0
        return min(start, cap), None
    done.sort(key=lambda r: r.day, reverse=True)
    last = done[0]
    step = next((i for i, (ids, sets, _count) in enumerate(JUMP_LADDER)
                 if last.exercise_id in ids and len(last.reps) >= sets), 0)
    fb = [f for d, f in ctx.log.feedback if d >= last.day]
    good = last.tolerated is not False and not any(f.get("soreness_limits") or f.get("legs_heavy_key") for f in fb)
    if good and phase != "specific":
        step += 1
    return min(step, cap), None


# ---------------------------------------------------------------- time budget and session

WARMUP_S = 300
APPROACH_S = 120
TRANSITION_S = 60
SECONDS_PER_REP = 4


def exercise_seconds(exercise: Exercise, rx: Prescription, main: bool, loaded: bool | None = None) -> int:
    sides = 2 if exercise.unilateral else 1
    if rx.hold_s:
        work = rx.hold_s * sides
    else:
        reps = rx.reps[1] if rx.reps else 10
        work = reps * SECONDS_PER_REP * sides + 10
    total = rx.sets * work + (rx.sets - 1) * rx.rest_s + TRANSITION_S
    if main and (loaded if loaded is not None else exercise.load not in {"bodyweight", "band"}):
        total += APPROACH_S
    return total


def _rx_for(role: str, exercise: Exercise, phase: str, ctx: StrengthContext, minutes: int) -> Prescription:
    if role in {"main", "main2"}:
        if ctx.adaptation(exercise.id):
            return ADAPT
        sets, low, high, rir_low, rir_high, rest = PHASE_MAIN.get(phase, PHASE_MAIN["base"])
        if role == "main" and phase == "build" and minutes >= 45:
            sets = 4
        if role == "main2":
            sets = max(2, sets - 1)
            rest = min(rest, 150)
        if effective_load(exercise, ctx.profile) in {"bodyweight", "band"}:
            # Without load the stimulus is muscular endurance, not maximal strength (spec 2).
            return Prescription(sets, (12, 15), (2, 3), 90)
        return Prescription(sets, (low, high), (rir_low, rir_high), rest)
    if role == "core":
        return CORE_HOLD if exercise.hold else CORE
    if exercise.hold:  # farmer's carry
        return Prescription(2, None, (2, 3), 75, hold_s=40)
    return Prescription(3 if minutes >= 45 and exercise.pattern == "calf" else 2, (8, 12), (2, 3), 75)


def _reduce(rx: Prescription, kind: str | None) -> Prescription:
    if kind in {"half", "half_nojump"}:
        return Prescription(max(1, math.ceil(rx.sets / 2)), rx.reps, (max(rx.rir[0], 3), 4), rx.rest_s, rx.hold_s)
    return rx


def build_session(ctx: StrengthContext, day: date, focus: str, phase: str, *, reduction: dict[str, Any] | None,
                  week_sessions: list[dict[str, Any]], no_legs: bool = False,
                  allow_progress: bool = True) -> dict[str, Any] | None:
    """One strength session that really fits in the person's minutes (spec 4)."""
    minutes = ctx.profile.minutes if not no_legs else min(ctx.profile.minutes, 20)
    budget = minutes * 60 - WARMUP_S
    plan = [("core", "core"), ("upper_pull", "accessory"), ("upper_push", "accessory")] if no_legs \
        else patterns_for(ctx, focus)
    used: set[str] = set()
    items, omitted = [], []
    jump = None
    jstep, jwhy = (None, None)
    if not no_legs:
        jstep, jwhy = jump_step(ctx, phase, reduction, week_sessions)
        if jstep is None and jwhy and any(p == "jump" for p, _ in plan):
            omitted.append(f"Sin saltos esta semana: {jwhy}.")
    eccentric_ok = phase in {"base", "transition"}
    for pattern, role in plan:
        if reduction and reduction["kind"] == "accessories" and role == "accessory":
            continue  # accessories go first
        if pattern == "jump":
            if jstep is None:
                continue
            ids, sets, count = JUMP_LADDER[jstep]
            exercise = next((LIBRARY[i] for i in ids if not blocked(LIBRARY[i], ctx)), None)
            if exercise is None:
                continue
            seconds = sets * (count * 2 + 20) + (sets - 1) * 60 + TRANSITION_S
            if seconds > budget:
                omitted.append("Sin saltos: no caben en el tiempo de la sesión.")
                continue
            budget -= seconds
            jump = {"exercise": exercise, "sets": sets, "count": count, "step": jstep}
            continue
        if pattern == "eccentric" and not eccentric_ok:
            continue  # without descent data, eccentric work only in base (spec 4)
        exercise, why = choose(pattern, ctx, used)
        if exercise is None:
            if role in {"main", "main2"} or pattern in {"calf", "knee", "knee_uni"}:
                omitted.append(f"Sin {PATTERN_LABELS.get(pattern.split('_')[0], pattern)}: {why}.")
            continue
        rx = _reduce(_rx_for(role, exercise, phase, ctx, minutes), reduction["kind"] if reduction else None)
        loaded = effective_load(exercise, ctx.profile) not in {"bodyweight", "band"}
        seconds = exercise_seconds(exercise, rx, role in {"main", "main2"}, loaded)
        if seconds > budget:
            if role == "main" and not items:
                rx = Prescription(max(1, rx.sets - 1), rx.reps, rx.rir, rx.rest_s, rx.hold_s)
                seconds = exercise_seconds(exercise, rx, True, loaded)
            if seconds > budget:
                continue  # accessories go before shortening the main lift's rests
        budget -= seconds
        used.add(exercise.id)
        load = next_load(exercise, rx, ctx.log, ctx.profile, ctx.today, allow_progress=allow_progress) \
            if not rx.hold_s else {"kg": None, "text": "peso corporal" if exercise.load == "bodyweight" else "", "rule": "hold"}
        items.append({"exercise": exercise, "rx": rx, "role": role, "load": load,
                      "adaptation": role in {"main", "main2"} and ctx.adaptation(exercise.id)})
    if not items and not jump:
        return None
    exercises = []
    if jump:
        e = jump["exercise"]
        exercises.append({"id": e.id, "name": e.name, "pattern": "jump", "role": "jump", "sets": jump["sets"],
                          "reps": [jump["count"], jump["count"]], "unit": e.unit, "rir": None, "rest_s": 60,
                          "load": None, "load_text": "", "technique": e.technique, "unilateral": e.unilateral,
                          "demand": e.demand, "jump_step": jump["step"]})
    for item in items:
        e, rx, load = item["exercise"], item["rx"], item["load"]
        exercises.append({
            "id": e.id, "name": e.name, "pattern": e.pattern, "role": item["role"], "sets": rx.sets,
            "reps": list(rx.reps) if rx.reps else None, "hold_s": rx.hold_s, "rir": list(rx.rir), "rest_s": rx.rest_s,
            "load": load.get("kg"), "per_hand": load.get("per_hand"), "load_text": load.get("text", ""),
            "load_rule": load.get("rule"), "technique": e.technique, "unilateral": e.unilateral,
            "adaptation": item["adaptation"],
        })
    used_s = minutes * 60 - budget
    duration = max(10, math.ceil(used_s / 60))
    main = next((x for x in exercises if x["role"] == "main"), None)
    second = next((x for x in exercises if x["role"] in {"main2", "accessory"} and x is not main), None)
    if no_legs:
        title = "Core y tren superior"
    elif phase in {"specific", "taper"}:
        title = "Fuerza de mantenimiento"
    elif main and main.get("adaptation"):
        title = f"Fuerza · adaptación ({main['name'].lower()})"
    else:
        label = f" {focus}" if focus in {"A", "B"} else ""
        title = f"Fuerza{label} · {main['name'].lower() if main else 'saltos'}" + (
            f" y {PATTERN_LABELS[second['pattern']]}" if second else "")
    lines = [_line(x) for x in exercises]
    description = f"Calienta 5 min con movilidad y una serie suave de los primeros ejercicios. " + " ".join(lines)
    if reduction:
        description += f" Semana más suave: {reduction['cause']}."
    if omitted:
        description += " " + " ".join(dict.fromkeys(omitted))
    return {
        "date": day.isoformat(), "sport": "strength", "session_type": "strength", "title": title,
        "description": description, "duration_min": duration, "intensity": "moderate", "optional": True,
        "status": "planned", "estimated_load": round(duration / 60 * 0.5 * 0.5 * 100),
        "recommended": phase in {"base", "build"},
        "strength": {"focus": "core" if no_legs else focus, "phase": phase, "exercises": exercises,
                     "omitted": list(dict.fromkeys(omitted)), "reduction": reduction, "minutes_available": minutes,
                     "no_legs": no_legs},
    }


def _line(item: dict[str, Any]) -> str:
    if item["role"] == "jump":
        return f"{item['name']}: {item['sets']}×{item['reps'][0]} {item['unit']}, descanso 1 min."
    volume = f"{item['sets']}×{item['hold_s']} s" if item.get("hold_s") else \
        f"{item['sets']}×{span(item['reps'])}"
    if item.get("unilateral"):
        volume += " por lado"
    rir = f", RIR {span(item['rir'])}" if item.get("rir") and not item.get("hold_s") else ""
    load = f", {item['load_text']}" if item.get("load_text") and item["load_text"] not in {"peso corporal", "banda"} else ""
    rest = item["rest_s"]
    rest_text = f"{rest // 60}:{rest % 60:02d}" if rest >= 60 else f"{rest} s"
    return f"{item['name']}: {volume}{rir}{load}, descanso {rest_text}."


# ---------------------------------------------------------------- placement

def margins(goals: list[dict[str, Any]], category: str | None) -> tuple[set[date], set[date]]:
    """Days with no leg strength before and after A/B goals (spec 3; conservative product values)."""
    before, after = set(), set()
    for goal in goals:
        when, priority = goal["date"], goal.get("priority", "A")
        minutes = goal.get("race_minutes") or 0
        long_b = priority == "B" and minutes > 240
        if priority == "A" or long_b:
            days = 5 if category in {"5k", "10k"} and priority == "A" else 7
        elif priority == "B":
            days = 3
        else:
            continue
        before |= {when - timedelta(days=i) for i in range(0, days + 1)}
        rest = {"5k": 3, "10k": 3, "half": 5, "marathon": 7, "trail": 7}.get(category or "", 4 if minutes > 240 else 2)
        after |= {when + timedelta(days=i) for i in range(1, rest + 1)}
    return before, after


def place(ctx: StrengthContext, count: int, *, train_days: list[date], quality_days: Iterable[date],
          long_day: date | None, events: dict[date, dict[str, Any]], goals: list[dict[str, Any]]) -> list[tuple[date, bool]]:
    """Strength days as (day, no_legs) following spec 6. Fewer than ``count`` when they do not fit."""
    if count <= 0:
        return []
    quality = set(quality_days)
    hard = quality | ({long_day} if long_day else set()) | {d for d, e in events.items() if e.get("priority") in {"A", "B"}}
    before, after = margins(goals, ctx.category)
    no_leg = set(events) | {d - timedelta(days=1) for d in hard} | before | after
    if repeated_interference(ctx):
        no_leg |= {d - timedelta(days=2) for d in quality}
    after_long = long_day + timedelta(days=1) if long_day else None
    easy = [d for d in train_days if d not in quality and d != long_day and d not in no_leg and d != after_long]
    same_day = [d for d in train_days if d in quality and d not in no_leg] if ctx.profile.same_day_ok else []

    def greedy(reserved: list[date]) -> list[tuple[date, bool]]:
        chosen: list[date] = []
        for day in easy + same_day:
            if len(chosen) >= count - len(reserved):
                break
            if all(abs((day - other).days) >= 2 for other in chosen + reserved):
                chosen.append(day)
        return [(d, False) for d in chosen] + [(d, True) for d in reserved]

    out = greedy([])
    core_ok = after_long in train_days and after_long not in events
    if len(out) < count and core_ok:
        # A short session without legs the day after the long one, if that fits more sessions (spec 6.4).
        legs = [d for d, _ in out]
        if all(abs((after_long - d).days) >= 2 for d in legs):
            out.append((after_long, True))
        else:
            alternative = greedy([after_long])
            if len(alternative) > len(out):
                out = alternative
    out = sorted(out)
    if len(out) < count:
        ctx.warnings.append(f"Solo cabe{'n' if len(out) != 1 else ''} {len(out)} sesión"
                            f"{'es' if len(out) != 1 else ''} de fuerza esta semana sin pisar tus sesiones clave "
                            "ni los días antes de una prueba.")
    return sorted(out)


def plan_week(ctx: StrengthContext, *, phase: str, level: str, level_reasons: list[str], setting: int,
              weeks_to_goal: int | None, train_days: list[date], quality_days: Iterable[date], long_day: date | None,
              events: dict[date, dict[str, Any]], goals: list[dict[str, Any]],
              week_sessions: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """The strength sessions of a 7-day window."""
    count = sessions_for_week(ctx, phase, setting, weeks_to_goal)
    if count == 0:
        return []
    reduction = week_reduction(ctx, phase, level, level_reasons)
    days = place(ctx, count, train_days=train_days, quality_days=quality_days, long_day=long_day, events=events,
                 goals=goals)
    leg_days = [d for d, no_legs in days if not no_legs]
    allow_progress = not (ctx.log.last_logged and (ctx.today - ctx.log.last_logged).days > NO_PROGRESS_DAYS)
    sessions = []
    for day, no_legs in days:
        if no_legs:
            focus = "core"
        elif len(leg_days) >= 2:
            focus = "A" if leg_days.index(day) % 2 == 0 else "B"
        else:
            focus = "M"
        session = build_session(ctx, day, focus, phase, reduction=reduction, week_sessions=week_sessions,
                                no_legs=no_legs, allow_progress=allow_progress)
        if session:
            sessions.append(session)
    return sessions


def summary(ctx: StrengthContext) -> dict[str, Any]:
    recent = [d for d in ctx.log.attendance if (ctx.today - d).days <= 28]
    return {
        "attendance_28d": len(recent),
        "load_experience": ctx.profile.load_experience,
        "jump_experience": ctx.profile.jump_experience,
        "minutes": ctx.profile.minutes,
        "known_variants": sorted(ctx.log.records),
        "ask_kept_training": ctx.ask_kept_training,
        "missing_profile": list(ctx.profile.missing),
    }


# ---------------------------------------------------------------- checks

def validate(sessions: list[dict[str, Any]], ctx: StrengthContext, *, goals: list[dict[str, Any]]) -> list[str]:
    """Problems of a generated week (warnings only; nothing is saved)."""
    problems = []
    strength = [s for s in sessions if s.get("sport") == "strength" and s.get("strength")]
    others = [s for s in sessions if s.get("sport") != "strength"]
    hard_days = {date.fromisoformat(s["date"]) for s in others
                 if s.get("session_type") not in {"easy", "recovery", "rest"} and s.get("intensity") != "easy"}
    before, after = margins(goals, ctx.category)
    days = sorted(date.fromisoformat(s["date"]) for s in strength)
    for a, b in zip(days, days[1:]):
        if (b - a).days < 2:
            problems.append(f"dos sesiones de fuerza con menos de 48 h ({a.isoformat()} y {b.isoformat()})")
    for session in strength:
        day = date.fromisoformat(session["date"])
        info = session["strength"]
        legs = [x for x in info["exercises"] if LIBRARY.get(x["id"]) and LIBRARY[x["id"]].lower]
        if legs and (day + timedelta(days=1)) in hard_days:
            problems.append(f"fuerza de pierna el día antes de una sesión clave ({day.isoformat()})")
        if legs and (day in before or day in after):
            problems.append(f"fuerza de pierna dentro del margen de una prueba ({day.isoformat()})")
        for item in info["exercises"]:
            exercise = LIBRARY.get(item["id"])
            if exercise is None:
                continue
            why = blocked(exercise, ctx)
            if why:
                problems.append(f"{exercise.name} no encaja ({why})")
            if exercise.pattern == "jump" and ctx.profile.jump_experience == "ninguna" and not any(
                    ctx.log.records.get(i) for i in ("pogo", "comba", "salto_cajon", "salto_vertical", "multisaltos")):
                problems.append("saltos sin experiencia previa")
            if item.get("load") and item.get("load_rule") == "up":
                history = _comparable(ctx.log.records.get(exercise.id, []))
                if history and history[0].weight and (item["load"] - history[0].weight) / history[0].weight > MAX_JUMP_PCT:
                    problems.append(f"{exercise.name}: la carga sube más de un 10 %")
        if session["duration_min"] > info["minutes_available"]:
            problems.append(f"la sesión del {day.isoformat()} no cabe en {info['minutes_available']} min")
    reductions = {json_key(s["strength"].get("reduction")) for s in strength if s["strength"].get("reduction")}
    if len(reductions) > 1:
        problems.append("más de una reducción de fuerza en la misma semana")
    return problems


def json_key(value: Any) -> str:
    return repr(sorted(value.items())) if isinstance(value, dict) else repr(value)


def _normalize(value: str) -> str:
    import unicodedata
    decomposed = unicodedata.normalize("NFKD", str(value).lower())
    ascii_value = "".join(c for c in decomposed if unicodedata.category(c) != "Mn")
    return re.sub(r"\s+", " ", ascii_value).strip()
