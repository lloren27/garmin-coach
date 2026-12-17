"""Effort-test (prueba de esfuerzo) reader for PDF and DOCX reports.

Used by the web upload (apps/bot, parse_lab_test_bytes: the file is read in memory and dropped)
and by the Telegram flow on the sync computer (apps/sync-local keeps an identical copy). Only the
extracted values and a short excerpt are stored. No LLM is involved, so a test costs nothing.

Reports differ a lot between labs, so values are looked for in this order:
1. tables (label | value rows, and VT1/VT2 columns such as the Skinner & McLellan table),
2. "label = value" pairs and values with units right after a label ("VT2 ... 152 lpm"),
3. the old line-based search, only for what is still missing.
"""
from __future__ import annotations

import io
import re
import unicodedata
from pathlib import Path
from typing import Any

MAX_UPLOAD_BYTES = 8 * 1024 * 1024

Table = list[list[str]]


def parse_lab_test(path: Path) -> dict[str, Any]:
    text, tables = extract_document(path)
    return build_result(text, tables)


def parse_lab_test_bytes(data: bytes, filename: str) -> dict[str, Any]:
    suffix = Path(filename or "").suffix.lower()
    if suffix == ".pdf" or data[:5] == b"%PDF-":
        text, tables = extract_pdf_text(io.BytesIO(data)), []
    elif suffix == ".docx" or data[:2] == b"PK":
        text, tables = extract_docx(io.BytesIO(data))
    else:
        raise ValueError("Solo se admiten pruebas de esfuerzo en PDF o DOCX")
    return build_result(text, tables)


def build_result(text: str, tables: list[Table] | None = None) -> dict[str, Any]:
    extracted = extract_metrics(text, tables)
    return {
        "extracted": extracted,
        "profile_update": build_profile_update(extracted),
        "notes": build_notes(text, extracted),
        "raw_excerpt": text[:2500],
    }


def extract_document(path: Path) -> tuple[str, list[Table]]:
    suffix = path.suffix.lower()
    if suffix == ".pdf":
        return extract_pdf_text(path), []
    if suffix == ".docx":
        return extract_docx(path)
    raise ValueError(f"Unsupported lab test document: {path.name}")


def extract_text(path: Path) -> str:
    return extract_document(path)[0]


def extract_pdf_text(path) -> str:
    from pypdf import PdfReader

    reader = PdfReader(path if not isinstance(path, Path) else str(path))
    parts = []
    for page in reader.pages:
        parts.append(page.extract_text() or "")
    return clean_text("\n".join(parts))


def extract_docx(path) -> tuple[str, list[Table]]:
    from docx import Document

    document = Document(path if not isinstance(path, Path) else str(path))
    parts = [paragraph.text for paragraph in document.paragraphs]
    tables: list[Table] = []
    for table in document.tables:
        rows = []
        for row in table.rows:
            cells = [cell.text for cell in row.cells]
            rows.append(cells)
            parts.append(" | ".join(cells))
        tables.append(rows)
    return clean_text("\n".join(parts)), tables


def extract_docx_text(path) -> str:
    return extract_docx(path)[0]


# --- metrics -------------------------------------------------------------------------------------

HR_UNIT = r"(?:lpm|ppm|pm|bpm|pulsaciones)"
POWER_UNIT = r"(?:w\b|wat|vatios)"
VT1_LABELS = ("umbral ventilatorio 1", "umbral aerobico", "primer umbral", "vt1")
VT2_LABELS = ("umbral ventilatorio 2", "umbral anaerobico", "segundo umbral", "vt2")


def extract_metrics(text: str, tables: list[Table] | None = None) -> dict[str, Any]:
    normalized = normalize(text)
    found: dict[str, Any] = {}

    def put(key: str, value: Any) -> None:
        if value not in (None, "") and key not in found:
            found[key] = value

    for key, value in _from_tables(tables or []).items():
        put(key, value)
    for key, value in _from_text(normalized).items():
        put(key, value)

    # Old line-based search, only for what the structured readers did not find.
    lines = [line.strip() for line in normalized.splitlines() if line.strip()]
    put("max_hr", find_metric(lines, ("fcmax", "fc maxima", "frecuencia cardiaca maxima", "hr max"), 120, 230))
    put("resting_hr", find_metric(lines, ("fc reposo", "frecuencia cardiaca reposo", "fc basal"), 30, 100))
    put("ftp", find_power(lines, ("ftp", "potencia funcional")))
    put("vt1_pace", find_pace(lines, VT1_LABELS))
    put("vt2_pace", find_pace(lines, VT2_LABELS))
    put("threshold_pace", found.get("vt2_pace") or find_pace(lines, ("ritmo umbral", "umbral lactato")))
    put("lactate_hr", found.get("vt2_hr"))
    if "vt1_hr" not in found and "vt2_hr" not in found:
        # Only trust the line search when each threshold sits on its own line.
        vt1 = find_metric([l for l in lines if not any(x in l for x in VT2_LABELS)], VT1_LABELS, 70, 190)
        vt2 = find_metric([l for l in lines if not any(x in l for x in VT1_LABELS)], VT2_LABELS, 90, 220)
        put("vt1_hr", vt1)
        put("vt2_hr", vt2)
        put("lactate_hr", vt2)

    return {key: value for key, value in found.items() if value not in (None, "")}


def _bounded(value: float | None, minimum: float, maximum: float, decimals: int = 0) -> float | int | None:
    if value is None or not minimum <= value <= maximum:
        return None
    return int(round(value)) if decimals == 0 else round(value, decimals)


def _num(text: str) -> float | None:
    try:
        return float(text.replace(",", "."))
    except (TypeError, ValueError):
        return None


def _first(pattern: str, text: str) -> float | None:
    match = re.search(pattern, text)
    return _num(match.group(1)) if match else None


def _from_tables(tables: list[Table]) -> dict[str, Any]:
    found: dict[str, Any] = {}

    def put(key: str, value: Any) -> None:
        if value is not None and key not in found:
            found[key] = value

    for table in tables:
        rows = [[normalize(cell).strip() for cell in row] for row in table]
        # "label | value" rows (parámetros máximos, recuperación, etc.).
        for row in rows:
            cells = [cell for index, cell in enumerate(row) if index == 0 or cell != row[index - 1]]
            if len(cells) < 2:
                continue
            label, value = cells[0], cells[1]
            number = _first(r"(\d+(?:[.,]\d+)?)", value)
            if "vo2" in label and ("ml" in label or "kg" in label):
                put("vo2max", _bounded(number, 25, 90, 1))
            elif re.fullmatch(r"fc\s*\(?(lpm|ppm)\)?|fc\s*pico.*|fcpico.*|fc\s*max(ima)?.*", label):
                put("max_hr", _bounded(number, 120, 230))
            elif "primer minuto" in label:
                put("hr_recovery_1min", _bounded(number, 40, 220))
            elif "tercer minuto" in label:
                put("hr_recovery_3min", _bounded(number, 40, 220))
            elif label.startswith("rer"):
                put("rer", _bounded(number, 0.7, 1.6, 2))
            elif re.search(r"\d\s*w\b", value) and any(x in label for x in ("potencia", "carga", "velocidad", "watios", "vatios")):
                put("max_power", _bounded(_first(r"(\d{2,4})\s*w\b", value), 100, 1000))
            elif label.startswith("frecuencia cardiaca") and len(cells) >= 4:
                zones = [re.sub(r"\s*/\s*$", "", cell).replace("pm", "").strip() for cell in cells[1:]]
                if all(re.search(r"\d", zone) for zone in zones):
                    found.setdefault("hr_zones", zones)
        # VT1 / VT2 columns (Skinner y McLellan and similar).
        for header_index, header in enumerate(rows[:2]):
            for col, title in enumerate(header):
                key = "vt1" if re.fullmatch(r"vt\s*1.*", title) else "vt2" if re.fullmatch(r"vt\s*2.*", title) else None
                if not key:
                    continue
                column = " ".join(row[col] for row in rows[header_index + 1:] if col < len(row))
                put(f"{key}_hr", _bounded(_first(rf"(\d{{2,3}})\s*{HR_UNIT}", column), 70, 220))
                put(f"{key}_power", _bounded(_first(rf"(\d{{2,3}})\s*{POWER_UNIT}", column), 50, 600))
        # "FCmáx = 171lpm", "Vmáx = 450w", "VO2máx = 54.0" in any cell.
        joined = " \n ".join(" ".join(row) for row in rows)
        for key, value in _equals(joined).items():
            put(key, value)
    return found


def _equals(text: str) -> dict[str, Any]:
    found: dict[str, Any] = {}
    value = _first(r"\bfc\s*max(?:ima)?\s*[=:]\s*(\d{3})", text)
    if value:
        found["max_hr"] = _bounded(value, 120, 230)
    value = _first(r"\b(?:vmax|pmax|potencia maxima|carga maxima|map)\s*[=:]?\s*(\d{3,4})\s*w\b", text)
    if value:
        found["max_power"] = _bounded(value, 100, 1000)
    value = _first(r"\bvo2\s*max\s*[=:]\s*(\d{2}(?:[.,]\d+)?)", text)
    if value:
        found["vo2max"] = _bounded(value, 25, 90, 1)
    return {key: value for key, value in found.items() if value is not None}


def _segment(text: str, labels: tuple[str, ...], stop: tuple[str, ...], size: int = 320) -> str:
    """Text right after the first label, cut where the other threshold starts."""
    positions = [text.find(label) for label in labels if label in text]
    if not positions:
        return ""
    start = min(positions)
    chunk = text[start:start + size]
    first_label = next(label for label in labels if text.find(label) == start)
    cut = [chunk.find(label, len(first_label)) for label in stop if chunk.find(label, len(first_label)) > 0]
    return chunk[:min(cut)] if cut else chunk


def _from_text(text: str) -> dict[str, Any]:
    found: dict[str, Any] = dict(_equals(text))

    def put(key: str, value: Any) -> None:
        if value is not None and key not in found:
            found[key] = value

    for key, labels, stop in (("vt1", VT1_LABELS, VT2_LABELS), ("vt2", VT2_LABELS, VT1_LABELS)):
        segment = _segment(text, labels, stop)
        put(f"{key}_hr", _bounded(_first(rf"(\d{{2,3}})\s*{HR_UNIT}", segment), 70, 220))
        put(f"{key}_power", _bounded(_first(rf"(\d{{2,3}})\s*{POWER_UNIT}", segment), 50, 600))

    put("max_hr", _bounded(_first(r"(?:frecuencia cardiaca maxima|fc\s*max(?:ima)?|fc\s*pico)[^0-9%(]{0,40}?(\d{3})(?!\s*%)", text), 120, 230))
    put("theoretical_max_hr", _bounded(_first(r"(?:fcmt|fc\s*max(?:ima)?\s*teorica|fcmax teorica)[^0-9]{0,15}(\d{3})", text), 150, 230))
    put("vo2max", _bounded(_first(r"(\d{2}(?:[.,]\d+)?)\s*ml\s*[·.\-/ ]*\s*kg", text), 25, 90, 1))
    put("ftp", _bounded(_first(rf"\b(?:ftp|potencia funcional)[^0-9]{{0,20}}(\d{{2,3}})\s*{POWER_UNIT}", text), 50, 600))
    put("weight_kg", _bounded(_first(r"\bpeso\s*[:=]?\s*(\d{2,3}(?:[.,]\d)?)", text), 35, 200, 1))
    height = _first(r"\b(?:talla|altura|estatura)\s*[:=]?\s*(\d[.,]\d{2}|\d{3})", text)
    if height is not None and height < 3:
        height *= 100
    put("height_cm", _bounded(height, 120, 230))
    put("age", _bounded(_first(r"\bedad\s*[:=]?\s*(\d{2})\b", text), 12, 90))
    sex = re.search(r"\bsexo\s*[:=]?\s*(varon|hombre|masculino|mujer|femenino)", text)
    if sex:
        put("sex", "mujer" if sex.group(1) in {"mujer", "femenino"} else "hombre")
    date = re.search(r"\bfecha\s*[:=]?\s*(\d{1,2})[/.-](\d{1,2})[/.-](\d{2,4})", text)
    if date:
        day, month, year = (int(part) for part in date.groups())
        year += 2000 if year < 100 else 0
        if 1 <= month <= 12 and 1 <= day <= 31:
            put("test_date", f"{year:04d}-{month:02d}-{day:02d}")
    put("resting_hr", _bounded(_first(rf"(?:fc\s*(?:en\s*)?reposo|fc\s*basal)[^0-9]{{0,20}}(\d{{2,3}})", text), 30, 100))
    return {key: value for key, value in found.items() if value is not None}


PROFILE_KEYS = ("max_hr", "resting_hr", "lactate_hr", "vt1_hr", "vt2_hr", "vo2max", "ftp", "vt1_power",
                "vt2_power", "max_power", "weight_kg", "height_cm", "sex")


def build_profile_update(extracted: dict[str, Any]) -> dict[str, Any]:
    update = {key: extracted[key] for key in PROFILE_KEYS if extracted.get(key) is not None}
    if extracted.get("threshold_pace"):
        update["running_threshold_pace"] = extracted["threshold_pace"]
    return update


ALERT_TERMS = ("no apto", "arritmia", "isquemia", "hipertension", "limitacion", "contraindicacion")
NEGATIONS = ("negativ", "sin ", "no se observa", "descart", "ausencia", "no hay", "no presenta")


def build_notes(text: str, extracted: dict[str, Any]) -> list[str]:
    normalized = normalize(text)
    notes = []
    if not any(key in extracted for key in ("max_hr", "vt1_hr", "vt2_hr", "vo2max", "ftp")):
        notes.append("No se detectaron métricas claras; revisa el informe e introduce los valores a mano.")
    alerts = []
    for term in ALERT_TERMS:
        for match in re.finditer(re.escape(term), normalized):
            before = normalized[max(0, match.start() - 60):match.start()]
            if not any(negation in before for negation in NEGATIONS):
                alerts.append(term)
    if alerts:
        notes.append("El informe parece incluir una alerta o limitación médica: respeta el criterio profesional antes de aplicar carga.")
    elif "extrasistole" in normalized:
        notes.append("El informe menciona extrasístoles; si no lo has hablado con tu médico, coméntaselo.")
    if "vt1_hr" in extracted and "vt2_hr" in extracted:
        notes.append("VT1 y VT2 detectados: se usarán como base para tus zonas de pulso.")
    elif "max_hr" in extracted:
        notes.append("Sin VT1/VT2 claros: las zonas se estimarán desde la FC máxima y la de reposo.")
    if extracted.get("theoretical_max_hr") and extracted.get("max_hr") and extracted["theoretical_max_hr"] > extracted["max_hr"]:
        notes.append(f"La FC máxima medida ({extracted['max_hr']}) es menor que la teórica ({extracted['theoretical_max_hr']}); "
                     "si en carrera o en bici has visto pulsos más altos, usa el mayor.")
    return notes


# --- line-based helpers (fallback) ---------------------------------------------------------------

def find_metric(lines: list[str], labels: tuple[str, ...], minimum: float, maximum: float) -> float | int | None:
    for line in matching_lines(lines, labels):
        for value in numbers(line):
            if minimum <= value <= maximum:
                return int(value) if value.is_integer() else round(value, 1)
    return None


def find_power(lines: list[str], labels: tuple[str, ...]) -> int | None:
    for line in matching_lines(lines, labels):
        if not any(token in line for token in (" w", "wat", "potencia", "ftp")):
            continue
        # A value written with its unit ("270 W") wins over other numbers on the line (e.g. "168 lpm").
        for match in re.finditer(r"(?<![\d.,])([0-9]{2,3})\s*(?:w\b|wat|vatios)", line):
            if 50 <= int(match.group(1)) <= 600:
                return int(match.group(1))
        for value in numbers(line):
            if 50 <= value <= 600:
                return int(value)
    return None


def find_pace(lines: list[str], labels: tuple[str, ...]) -> str | None:
    for line in matching_lines(lines, labels):
        match = re.search(r"\b([2-9]:[0-5][0-9])\b", line)
        if match:
            return match.group(1)
    return None


def matching_lines(lines: list[str], labels: tuple[str, ...]) -> list[str]:
    result = []
    for index, line in enumerate(lines):
        if any(label in line for label in labels):
            result.append(line)
            if index + 1 < len(lines):
                result.append(lines[index + 1])
    return result


def numbers(text: str) -> list[float]:
    values = []
    for match in re.finditer(r"(?<![:\d])([0-9]{1,3}(?:[,.][0-9]+)?)(?![:\d])", text):
        try:
            values.append(float(match.group(1).replace(",", ".")))
        except ValueError:
            pass
    return values


def normalize(value: str) -> str:
    normalized = unicodedata.normalize("NFKD", value.lower())
    ascii_text = "".join(char for char in normalized if not unicodedata.combining(char))
    ascii_text = ascii_text.replace("\r", "\n")
    return re.sub(r"[ \t]+", " ", ascii_text)


def clean_text(value: str) -> str:
    return re.sub(r"\n{3,}", "\n\n", value.replace("\x00", "")).strip()
