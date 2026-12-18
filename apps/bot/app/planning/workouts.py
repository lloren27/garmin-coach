"""Structured cycling workouts: steps, indoor/outdoor equivalence and export files.

A planned cycling session (see goal_planner.week_sessions) only has a title, a description and a
duration. This module turns it into structured steps in % of FTP, so that it can be drawn as a small
profile and exported to training platforms:

- ZWO: Zwift (custom workouts folder), MyWhoosh and intervals.icu;
- FIT workout: Garmin (copy to the device or upload through intervals.icu / Garmin Connect);
- MRC: intervals.icu, TrainerRoad, Rouvy and most ERG apps.

Targets are % of FTP, so each app applies the athlete's own FTP. Deterministic: no language model.

Indoor (rodillo) and outdoor (exterior) are two valid versions of the same session with the same
estimated load. Outdoors about 20 % of the time goes without pedalling (descents, junctions, bends);
on the trainer you pedal all the time. So the steady endurance time is 20 % shorter indoors while the
interval block (work and recoveries) stays the same.
"""
from __future__ import annotations

import re
import struct
import time
from typing import Any
from xml.sax.saxutils import escape, quoteattr

ENVIRONMENTS = ("outdoor", "indoor")
INDOOR_ENDURANCE_FACTOR = 0.8
INDOOR_LONG_WARNING_MIN = 180
FORMATS = ("zwo", "fit", "mrc")
EXPORTABLE_TYPES = {"easy", "long", "quality", "ftp_test", "openers"}

EASY, ENDURANCE, RECOVERY = 0.65, 0.68, 0.55


# ---------------------------------------------------------------- steps

def _step(kind: str, seconds: float, low: float, high: float | None = None, label: str = "") -> dict[str, Any]:
    return {"kind": kind, "duration_s": int(round(seconds)), "low": round(low, 3),
            "high": round(high if high is not None else low, 3), "label": label}


def _repeat(count: int, on_s: float, on: float, off_s: float, off: float, label: str) -> dict[str, Any]:
    return {"repeat": count, "steps": [_step("interval", on_s, on, label=label),
                                       _step("recovery", off_s, off, label="Recuperación")]}


def _block_seconds(block: dict[str, Any]) -> int:
    if "repeat" in block:
        return block["repeat"] * sum(s["duration_s"] for s in block["steps"])
    return block["duration_s"]


def exportable(session: dict[str, Any]) -> bool:
    return session.get("sport") == "cycling" and session.get("session_type") != "race" \
        and bool(session.get("duration_min"))


def _design(session: dict[str, Any]) -> dict[str, Any]:
    """Warm-up, main set, filler intensity and cool-down for a session, from its type and title."""
    kind = session.get("session_type") or ""
    title = (session.get("title") or "").lower()
    text = (session.get("description") or "").lower()
    design: dict[str, Any] = {"warmup": 600, "cooldown": 300, "main": [], "filler": EASY, "main_first": True}
    surges = "120 %" in text or "muy fuertes" in text
    if kind == "easy":
        return design
    if kind == "long":
        design.update(warmup=900, cooldown=600, filler=ENDURANCE)
        if "última hora" in text:
            design.update(main=[_step("steady", 35 * 60, 0.83, label="Ritmo de final de carrera")], main_first=False)
        elif "tempo" in title or "específico" in title or "bloques de 20 min" in text:
            design.update(main=[_repeat(3, 20 * 60, 0.80, 10 * 60, ENDURANCE, "Tempo")], main_first=None)
        return design
    if kind == "openers":
        design.update(main=[_repeat(3, 60, 0.90, 180, 0.60, "Aceleración a ritmo de carrera")])
        return design
    if kind == "ftp_test":
        design.update(warmup=0, cooldown=600, main=[
            _step("warmup", 11 * 60, 0.50, 0.70, "Calentamiento"),
            _repeat(3, 60, 1.00, 120, 0.60, "Aceleración"),
            _step("steady", 5 * 60, 1.05, label="5 min fuertes"),
            _step("recovery", 10 * 60, RECOVERY, label="Suave"),
            _step("freeride", 20 * 60, 1.00, label="Test: 20 min a tope"),
        ])
        return design
    if kind == "quality":
        design.update(warmup=900, cooldown=600)
        if "vo2" in title:
            main = [_repeat(5, 4 * 60, 1.12, 4 * 60, RECOVERY, "VO2máx")]
        elif "recordatorio" in title:
            main = [_repeat(3, 5 * 60, 0.95, 5 * 60, RECOVERY, "Umbral")]
        elif "umbral" in title:
            main = [_repeat(3, 12 * 60, 0.95, 5 * 60, RECOVERY, "Umbral")]
        elif "tempo" in title:
            main = [_repeat(3, 12 * 60, 0.82, 5 * 60, RECOVERY, "Tempo")]
        elif "subida" in title and "específico" in title:
            main = [_repeat(3, 20 * 60, 0.91, 5 * 60, RECOVERY, "Sweet spot en subida")]
        elif "específico" in title:
            main = [_repeat(4, 10 * 60, 0.91, 5 * 60, RECOVERY, "Ritmo de carrera")]
        else:
            main = [_step("steady", 30 * 60, 0.80, label="Bloque principal")]
        if surges:
            main.append(_repeat(6, 30, 1.20, 90, EASY, "Cambio de ritmo"))
        design["main"] = main
        return design
    intensity = str(session.get("intensity") or "").lower()
    design["filler"] = {"moderate": ENDURANCE, "hard": 0.75}.get(intensity, EASY)
    return design


def _fit_main(main: list[dict[str, Any]], available: int) -> list[dict[str, Any]]:
    """Shorten recoveries (down to 3 min) when the main set does not fit in the session."""
    total = sum(_block_seconds(b) for b in main)
    if total <= available:
        return main
    if len(main) > 1 and main[-1].get("steps", [{}])[0].get("label") == "Cambio de ritmo":
        # The 30 s surges are an extra: without room they are done freely inside the blocks.
        return _fit_main(main[:-1], available)
    fitted = []
    for block in main:
        if total > available and "repeat" in block and block["steps"][1]["duration_s"] > 180:
            excess = total - available
            off = block["steps"][1]
            cut = min(off["duration_s"] - 180, -(-excess // block["repeat"]))
            off = {**off, "duration_s": off["duration_s"] - cut}
            total -= cut * block["repeat"]
            block = {**block, "steps": [block["steps"][0], off]}
        fitted.append(block)
    return fitted


def fixed_seconds(session: dict[str, Any]) -> int:
    """Seconds of the main set: the part that is the same indoors and outdoors."""
    return sum(_block_seconds(b) for b in _design(session)["main"])


def steps(session: dict[str, Any], minutes: float | None = None) -> list[dict[str, Any]]:
    """Structured steps (blocks, with repeats) filling ``minutes`` (default: the session duration)."""
    design = _design(session)
    total = int(round((minutes if minutes is not None else session.get("duration_min") or 0) * 60))
    warmup, cooldown = design["warmup"], design["cooldown"]
    main = design["main"]
    if main:
        min_edges = (min(warmup, 480) + min(cooldown, 240))
        main = _fit_main(main, max(0, total - min_edges))
    used = sum(_block_seconds(b) for b in main)
    room = total - used
    if room < warmup + cooldown:  # shorten the cool-down first (down to 4 min), then the warm-up
        deficit = warmup + cooldown - max(0, room)
        cut = min(deficit, max(0, cooldown - 240))
        cooldown, deficit = cooldown - cut, deficit - cut
        cut = min(deficit, max(0, warmup - 300))
        warmup, deficit = warmup - cut, deficit - cut
        if deficit:  # very short session: keep the proportion
            scale = max(0, room) / (warmup + cooldown) if warmup + cooldown else 0.0
            warmup, cooldown = int(warmup * scale), int(cooldown * scale)
    filler = max(0, total - used - warmup - cooldown)
    blocks: list[dict[str, Any]] = []
    if warmup:
        blocks.append(_step("warmup", warmup, 0.45, design["filler"], "Calentamiento"))
    steady = lambda seconds: _step("steady", seconds, design["filler"], label="Zona 2" if design["filler"] >= ENDURANCE else "Suave")  # noqa: E731
    if design["main_first"] is None and filler:  # main set in the middle of a long ride
        blocks.append(steady(filler // 2))
        blocks.extend(main)
        blocks.append(steady(filler - filler // 2))
    elif design["main_first"]:
        blocks.extend(main)
        if filler:
            blocks.append(steady(filler))
    else:
        if filler:
            blocks.append(steady(filler))
        blocks.extend(main)
    if cooldown:
        blocks.append(_step("cooldown", cooldown, design["filler"] - 0.05, 0.40, "Vuelta a la calma"))
    return [b for b in blocks if _block_seconds(b) > 0]


def flatten(blocks: list[dict[str, Any]]) -> list[dict[str, Any]]:
    flat = []
    for block in blocks:
        for _ in range(block.get("repeat", 1)):
            flat.extend(block["steps"] if "repeat" in block else [block])
    return flat


def zone(low: float, high: float) -> str:
    mid = (low + high) / 2
    for name, top in (("z1", 0.60), ("z2", 0.76), ("z3", 0.88), ("z4", 1.05), ("z5", 1.20)):
        if mid < top:
            return name
    return "z6"


# ---------------------------------------------------------------- indoor / outdoor

def outdoor_minutes(session: dict[str, Any]) -> int:
    if session.get("environment") == "indoor" and session.get("outdoor_duration_min"):
        return int(session["outdoor_duration_min"])
    return int(session.get("duration_min") or 0)


def indoor_minutes(session: dict[str, Any]) -> int:
    """Same load on the trainer: the main set stays, the steady time is 20 % shorter."""
    outdoor = outdoor_minutes(session)
    fixed = min(fixed_seconds(session) / 60, outdoor)
    if session.get("session_type") == "ftp_test":
        return outdoor
    return int(round(fixed + (outdoor - fixed) * INDOOR_ENDURANCE_FACTOR))


def variants(session: dict[str, Any]) -> dict[str, Any]:
    outdoor = outdoor_minutes(session)
    indoor = indoor_minutes(session)
    load = session.get("estimated_load")
    result = {
        "outdoor": {"duration_min": outdoor, "estimated_load": load},
        "indoor": {"duration_min": indoor, "estimated_load": load,
                   "note": "En rodillo, modo ERG con el fichero. Se pedalea todo el tiempo, así que el tiempo "
                           "suave es un 20 % más corto con la misma carga; las series no cambian."},
    }
    if indoor > INDOOR_LONG_WARNING_MIN:
        result["indoor"]["warning"] = (f"Más de {INDOOR_LONG_WARNING_MIN // 60} h en rodillo es duro: si puedes, "
                                       "hazlo en exterior o divídelo en dos sesiones el mismo día.")
    return result


def environment(session: dict[str, Any]) -> str:
    value = session.get("environment")
    return value if value in ENVIRONMENTS else "outdoor"


def minutes_for(session: dict[str, Any], env: str | None = None) -> int:
    env = env or environment(session)
    return indoor_minutes(session) if env == "indoor" else outdoor_minutes(session)


def apply_environment(document: dict[str, Any], env: str) -> dict[str, Any]:
    """Session document with ``env`` selected. Load and the rest of the session do not change."""
    if env not in ENVIRONMENTS:
        raise ValueError("environment must be outdoor or indoor")
    updated = dict(document)
    outdoor = outdoor_minutes(document)
    updated["outdoor_duration_min"] = outdoor
    updated["environment"] = env
    updated["duration_min"] = outdoor if env == "outdoor" else indoor_minutes({**document, "duration_min": outdoor,
                                                                               "environment": "outdoor"})
    return updated


def view(session: dict[str, Any], ftp: float | None = None) -> dict[str, Any] | None:
    """What the web needs: both versions, the selected one, and the profile of the selected one."""
    if not exportable(session):
        return None
    env = environment(session)
    blocks = steps(session, minutes_for(session, env))
    profile, start = [], 0
    for item in flatten(blocks):
        profile.append({"start_s": start, "duration_s": item["duration_s"], "low": item["low"], "high": item["high"],
                        "kind": item["kind"], "zone": "free" if item["kind"] == "freeride" else zone(item["low"], item["high"]),
                        "label": item["label"]})
        start += item["duration_s"]
    return {"environment": env, "variants": variants(session), "profile": profile, "total_s": start,
            "ftp": round(ftp) if ftp else None, "formats": list(FORMATS)}


# ---------------------------------------------------------------- export files

def file_name(session: dict[str, Any], fmt: str) -> str:
    title = re.sub(r"[^A-Za-z0-9]+", "-", _ascii(session.get("title") or "entreno")).strip("-").lower() or "entreno"
    return f"{session.get('date', 'sesion')}-{title}.{fmt}"


def _ascii(text: str) -> str:
    import unicodedata
    return unicodedata.normalize("NFKD", text).encode("ascii", "ignore").decode()


def _workout_name(session: dict[str, Any], env: str) -> str:
    return f"{session.get('title') or 'Entreno'} ({'rodillo' if env == 'indoor' else 'exterior'})"


def to_zwo(session: dict[str, Any], env: str | None = None) -> bytes:
    env = env or environment(session)
    rows = []
    for block in steps(session, minutes_for(session, env)):
        if "repeat" in block:
            on, off = block["steps"]
            rows.append(f'    <IntervalsT Repeat="{block["repeat"]}" OnDuration="{on["duration_s"]}" '
                        f'OffDuration="{off["duration_s"]}" OnPower="{on["low"]:.2f}" OffPower="{off["low"]:.2f}"/>')
        elif block["kind"] == "freeride":
            rows.append(f'    <FreeRide Duration="{block["duration_s"]}" FlatRoad="1"/>')
        elif block["kind"] in {"warmup", "cooldown"}:
            tag = "Warmup" if block["kind"] == "warmup" else "Cooldown"
            rows.append(f'    <{tag} Duration="{block["duration_s"]}" PowerLow="{block["low"]:.2f}" '
                        f'PowerHigh="{block["high"]:.2f}"/>')
        else:
            rows.append(f'    <SteadyState Duration="{block["duration_s"]}" Power="{block["low"]:.2f}"/>')
    xml = ("<workout_file>\n  <author>trAIner</author>\n"
           f"  <name>{escape(_workout_name(session, env))}</name>\n"
           f"  <description>{escape(session.get('description') or '')}</description>\n"
           "  <sportType>bike</sportType>\n  <tags>\n    <tag name=" + quoteattr("trAIner") + "/>\n  </tags>\n"
           "  <workout>\n" + "\n".join(rows) + "\n  </workout>\n</workout_file>\n")
    return xml.encode("utf-8")


def to_mrc(session: dict[str, Any], env: str | None = None) -> bytes:
    env = env or environment(session)
    lines = ["[COURSE HEADER]", "VERSION = 2", "UNITS = ENGLISH",
             f"DESCRIPTION = {_ascii(session.get('description') or '')[:200]}",
             f"FILE NAME = {_ascii(_workout_name(session, env))}", "MINUTES PERCENT", "[END COURSE HEADER]",
             "[COURSE DATA]"]
    start = 0
    for item in flatten(steps(session, minutes_for(session, env))):
        end = start + item["duration_s"]
        lines.append(f"{start / 60:.2f}\t{round(item['low'] * 100)}")
        lines.append(f"{end / 60:.2f}\t{round(item['high'] * 100)}")
        start = end
    lines += ["[END COURSE DATA]", ""]
    return "\r\n".join(lines).encode("ascii")


# FIT workout file (FIT protocol 2.0). Power targets 0–1000 are % of FTP for Garmin devices.

_FIT_EPOCH = 631065600
_CRC_TABLE = (0x0000, 0xCC01, 0xD801, 0x1400, 0xF001, 0x3C00, 0x2800, 0xE401,
              0xA001, 0x6C00, 0x7800, 0xB401, 0x5000, 0x9C01, 0x8801, 0x4400)


def fit_crc(data: bytes, crc: int = 0) -> int:
    for byte in data:
        tmp = _CRC_TABLE[crc & 0xF]
        crc = (crc >> 4) & 0x0FFF
        crc = crc ^ tmp ^ _CRC_TABLE[byte & 0xF]
        tmp = _CRC_TABLE[crc & 0xF]
        crc = (crc >> 4) & 0x0FFF
        crc = crc ^ tmp ^ _CRC_TABLE[(byte >> 4) & 0xF]
    return crc


def _fit_string(text: str, size: int) -> bytes:
    raw = text.encode("utf-8")[:size - 1]
    while True:  # do not cut a multi-byte character in half
        try:
            raw.decode("utf-8")
            break
        except UnicodeDecodeError:
            raw = raw[:-1]
    return raw + b"\x00" * (size - len(raw))


class _FitWriter:
    def __init__(self) -> None:
        self.records = bytearray()

    def define(self, local: int, global_num: int, fields: list[tuple[int, int, int]]) -> None:
        self.records += struct.pack("<BBBHB", 0x40 | local, 0, 0, global_num, len(fields))
        for number, size, base in fields:
            self.records += struct.pack("<BBB", number, size, base)

    def data(self, local: int, payload: bytes) -> None:
        self.records += bytes([local]) + payload

    def file(self) -> bytes:
        header = struct.pack("<BBHI4s", 14, 0x20, 2132, len(self.records), b".FIT")
        header += struct.pack("<H", fit_crc(header))
        body = header + bytes(self.records)
        return body + struct.pack("<H", fit_crc(body))


_INTENSITY = {"warmup": 2, "cooldown": 3, "recovery": 1}
_STEP_FIELDS = [(254, 2, 0x84), (0, 32, 0x07), (1, 1, 0x00), (2, 4, 0x86), (3, 1, 0x00), (4, 4, 0x86),
                (5, 4, 0x86), (6, 4, 0x86), (7, 1, 0x00)]


def to_fit(session: dict[str, Any], env: str | None = None, *, now: float | None = None) -> bytes:
    env = env or environment(session)
    fit_steps: list[tuple] = []

    def add(item: dict[str, Any]) -> None:
        low, high = round(item["low"] * 100), round(item["high"] * 100)
        if low > high:
            low, high = high, low
        if item["kind"] == "freeride":
            target_type, low, high = 2, 0, 0  # open target
        else:
            target_type = 4  # power, custom range in % FTP
            if low == high:
                low, high = max(0, low - 3), high + 3
        fit_steps.append((len(fit_steps), item["label"] or "Paso", 0, item["duration_s"] * 1000, target_type, 0,
                          low, high, _INTENSITY.get(item["kind"], 0)))

    for block in steps(session, minutes_for(session, env)):
        if "repeat" in block:
            first = len(fit_steps)
            for item in block["steps"]:
                add(item)
            # repeat_until_steps_cmplt: back to ``first`` until the block was done ``repeat`` times
            fit_steps.append((len(fit_steps), "Repetir", 6, first, 2, block["repeat"], 0, 0, 0))
        else:
            add(block)

    writer = _FitWriter()
    created = int((now if now is not None else time.time()) - _FIT_EPOCH)
    writer.define(0, 0, [(0, 1, 0x00), (1, 2, 0x84), (2, 2, 0x84), (3, 4, 0x8C), (4, 4, 0x86)])
    writer.data(0, struct.pack("<BHHII", 5, 255, 0, created & 0xFFFFFFFF, created & 0xFFFFFFFF))
    writer.define(1, 26, [(4, 1, 0x00), (11, 1, 0x00), (6, 2, 0x84), (8, 40, 0x07)])
    writer.data(1, struct.pack("<BBH", 2, 6 if env == "indoor" else 0, len(fit_steps))
                + _fit_string(_workout_name(session, env), 40))
    writer.define(2, 27, _STEP_FIELDS)
    for index, name, d_type, d_value, t_type, t_value, low, high, intensity in fit_steps:
        writer.data(2, struct.pack("<H", index) + _fit_string(name, 32)
                    + struct.pack("<BIBIIIB", d_type, d_value, t_type, t_value, low, high, intensity))
    return writer.file()


CONTENT_TYPES = {"zwo": "application/xml", "fit": "application/vnd.ant.fit", "mrc": "text/plain"}


def export(session: dict[str, Any], fmt: str, env: str | None = None) -> bytes:
    if fmt not in FORMATS:
        raise ValueError("format must be zwo, fit or mrc")
    if env is not None and env not in ENVIRONMENTS:
        raise ValueError("environment must be outdoor or indoor")
    if not exportable(session):
        raise ValueError("this session cannot be exported")
    return {"zwo": to_zwo, "fit": to_fit, "mrc": to_mrc}[fmt](session, env)
