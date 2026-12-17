import json
import unittest
from datetime import date, datetime, timedelta
from zoneinfo import ZoneInfo

from garmin_sync.coach_analytics import history_summary, load_summary
from garmin_sync.coach_v5 import (
    assessment_labels,
    build_messages,
    build_packet,
    format_problems,
    history_answer,
    power_zones,
    question_kind,
    race_calendar,
    reports_fatigue,
    tsb_meaning,
    unsupported_claims,
)

MADRID = ZoneInfo("Europe/Madrid")
TODAY = date(2026, 12, 17)


def _activities():
    items = []
    for offset in range(0, 120, 2):
        day = TODAY - timedelta(days=offset)
        ride = offset % 4 == 0
        items.append({
            "id": f"a{offset}", "local_date": day.isoformat(), "name": "Salida" if ride else "Rodaje",
            "sport": "cycling" if ride else "running", "source": "garmin",
            "duration_s": 5400 if ride else 2700, "km": 45 if ride else 8.5,
            "avg_hr": 135 - offset // 30, "normalized_power": 200 + (120 - offset) // 10 if ride else None,
            "training_load": 90 + (40 if 30 <= offset < 37 else 0) if offset > 1 else None,
        })
    return items


def _context():
    return {"sync": {"payload": {"summary": {"activities": _activities()},
                        "physiology": {"cycling_ftp": {"ftp": 300}},
                        "race": {"name": "Maraton de Malaga", "date": "2026-11-08", "target_pace": "5:13/km"}}},
            "history": []}


class QuestionKindTest(unittest.TestCase):
    def test_kinds(self):
        self.assertEqual(question_kind("Analiza mi entrenamiento de ciclismo del 9 de diciembre."), "activity")
        self.assertEqual(question_kind("que tal fue mi entreno de hoy"), "activity")
        self.assertEqual(question_kind("¿Cuántas horas he entrenado durante los últimos 30 días?"), "history")
        self.assertEqual(question_kind("¿Cómo he dormido durante los últimos siete días?"), "wellness")
        self.assertEqual(question_kind("Tengo la Castellón Gravel Race el 21 de febrero de 2027. ¿Qué debería priorizar para llegar bien preparado?"), "planning")
        self.assertEqual(question_kind("Estoy cansado. ¿Debería realizar el entrenamiento que tengo previsto hoy?"), "planning")


class RacesAndFatigueTest(unittest.TestCase):
    def test_race_calendar_marks_past_and_reads_question(self):
        races = race_calendar("Tengo la Castellón Gravel Race el 21 de febrero de 2027.", _context(), TODAY)
        by_name = {r["name"]: r for r in races}
        self.assertEqual(by_name["Maraton de Malaga"]["status"], "past")
        gravel = by_name["castellon gravel race"]
        self.assertEqual((gravel["status"], gravel["days_until"]), ("upcoming", 66))

    def test_fatigue_forces_recovery(self):
        self.assertTrue(reports_fatigue("Estoy bastante cansado y llevo varios días durmiendo mal"))
        labels = assessment_labels({"session_intensity": "easy"}, {"load_trend": "below_usual"}, fatigue_reported=True)
        self.assertEqual(labels["recommended_focus"], "recovery_with_easy_activity")
        packet = {"athlete": {"reports_fatigue_or_poor_sleep": True}, "assessment": labels}
        self.assertTrue(unsupported_claims("Sí, puedes realizar el entrenamiento previsto.", packet))

    def test_marathon_is_very_costly(self):
        labels = assessment_labels({"sport": "running", "distance_km": 42.2, "duration_min": 222,
                                    "session_intensity": "moderate"}, {})
        self.assertEqual(labels["session_cost"], "very_high")
        self.assertEqual(labels["effort_score_1_5"], 5)

    def test_past_race_cannot_be_upcoming(self):
        packet = {"athlete": {"races": race_calendar("", _context(), TODAY)}}
        self.assertTrue(unsupported_claims("Con la carrera de Málaga en menos de un mes, prioriza volumen.", packet))


class LoadAndZonesTest(unittest.TestCase):
    def test_ratio_skipped_when_recent_loads_missing(self):
        acts = [{"local_date": TODAY.isoformat(), "sport": "cycling", "duration_s": 3600},
                {"local_date": (TODAY - timedelta(days=10)).isoformat(), "sport": "cycling",
                 "duration_s": 3600, "training_load": 80}]
        load = load_summary(acts, TODAY)
        self.assertNotIn("acute_chronic_ratio", load)
        self.assertIn("load_note", load)

    def test_zones_and_tsb(self):
        zones = power_zones(300)
        self.assertEqual(zones[1], {"zone": "Z2 resistencia", "from_w": 168, "to_w": 225})
        self.assertIn("fatiga", tsb_meaning(-4) or "")


class HistoryTest(unittest.TestCase):
    def test_history_summary(self):
        summary = history_summary(_activities(), TODAY, 90, None, 300)
        self.assertEqual(summary["totals"]["cycling"]["sessions"], 23)
        self.assertIn("hours", summary["change_pct_vs_previous"]["running"])
        self.assertEqual(summary["peak_week"]["week_start"], "2026-11-09")
        self.assertIn("criterion", summary["best_sessions"]["cycling"])

    def test_history_packet_does_not_anchor_on_last_activity(self):
        now = datetime(2026, 12, 17, 11, 0, tzinfo=MADRID)
        packet = build_packet("¿Cuál ha sido mi semana de mayor carga en los últimos tres meses?", _context(), now=now)
        self.assertEqual(packet["question_scope"]["kind"], "history")
        self.assertFalse(packet.get("activities"))
        self.assertIn("peak_week", packet["history"])
        content = build_messages("¿Cuál ha sido mi semana de mayor carga?", packet)[1]["content"]
        self.assertLess(len(content), 24000)
        self.assertIn("Semana de más carga", history_answer(packet))

    def test_planning_packet(self):
        now = datetime(2026, 12, 17, 11, 0, tzinfo=MADRID)
        question = "Si esta semana solo pudiera entrenar cuatro días, ¿cómo los distribuirías? No modifiques mi plan."
        packet = build_packet(question, _context(), now=now)
        self.assertEqual(packet["question_scope"]["kind"], "planning")
        self.assertIn("exactamente cuatro días", build_messages(question, packet)[1]["content"])

    def test_wellness_question_does_not_need_a_week(self):
        self.assertEqual(format_problems("¿Cómo he dormido durante los últimos siete días?", "Duerme más."), [])


if __name__ == "__main__":
    unittest.main()
