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
        self.assertEqual(zones[1], {"zone": "Z2 resistencia", "from_w": 166, "to_w": 225})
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


class EvalSevenFixesTest(unittest.TestCase):
    def test_ratio_ignores_sports_without_load(self):
        acts = []
        for offset in range(28):
            day = (TODAY - timedelta(days=offset)).isoformat()
            acts.append({"local_date": day, "sport": "running", "duration_s": 2400})
            if offset % 3 == 0:
                acts.append({"local_date": day, "sport": "cycling", "duration_s": 3600,
                             "training_load": 200 if offset < 7 else 80})
        load = load_summary(acts, TODAY)
        self.assertEqual(load["sports_without_load"], ["running"])
        self.assertGreater(load["acute_chronic_ratio"], 1.5)

    def test_zones_are_contiguous(self):
        zones = power_zones(329)
        for before, after in zip(zones, zones[1:]):
            self.assertEqual(after["from_w"], before["to_w"] + 1)

    def test_fallback_by_kind(self):
        from garmin_sync.coach_v5 import fallback_answer
        now = datetime(2026, 12, 17, 11, 0, tzinfo=MADRID)
        question = "Si esta semana solo pudiera entrenar cuatro días, ¿cómo los distribuirías? No modifiques mi plan."
        text = fallback_answer(question, build_packet(question, _context(), now=now))
        self.assertIn("Con 4 días", text)
        self.assertIn("No cambio tu plan guardado", text)
        question = "¿Puedes calcular mi FTP actual y mis zonas de entrenamiento?"
        text = fallback_answer(question, build_packet(question, _context(), now=now))
        self.assertIn("300 W", text)
        self.assertIn("Z2 resistencia: 166-225 W", text)

    def test_wellness_template_when_little_data(self):
        from garmin_sync.coach_v5 import needs_wellness_template, wellness_answer
        now = datetime(2026, 12, 17, 11, 0, tzinfo=MADRID)
        question = "¿Cómo he dormido durante los últimos siete días comparado con las últimas cuatro semanas?"
        packet = build_packet(question, _context(), now=now)
        self.assertTrue(needs_wellness_template(packet, question))
        self.assertIn("días de datos de bienestar", wellness_answer(packet, question))

    def test_claims_without_numbers(self):
        packet = {"assessment": {"week_load": "below_usual"}, "recovery": {"overall": "not_assessable"},
                  "question_scope": {"kind": "activity"}}
        self.assertTrue(unsupported_claims("La carga semanal es mucho más alta que tu promedio.", packet))
        self.assertTrue(unsupported_claims("Tu pulso en reposo está dentro de tu rango habitual.", packet))
        self.assertTrue(unsupported_claims("El ritmo fue estable sin caída de rendimiento.", packet))
        self.assertTrue(unsupported_claims("Mantuviste 120 vatios por latido.", packet))
        self.assertTrue(unsupported_claims("El atleta reporta cansancio.", packet))

    def test_races_are_remembered(self):
        from garmin_sync.coach_v5 import races_to_remember
        now = datetime(2026, 12, 17, 11, 0, tzinfo=MADRID)
        first = build_packet("Tengo la Castellón Gravel Race el 21 de febrero de 2027. ¿Qué priorizo?", _context(), now=now)
        saved = races_to_remember(first)
        context = {**_context(), "saved_races": saved}
        second = build_packet("El 14 de marzo de 2027 tengo la Millars UCI Gran Fondo. ¿Cómo preparo ambas carreras?",
                              context, now=now)
        names = [r["name"] for r in second["athlete"]["races"] if r["status"] == "upcoming"]
        self.assertEqual(len(names), 2)


class EvalEightFixesTest(unittest.TestCase):
    def test_ftp_reference_in_analysis_is_not_ftp_question(self):
        from garmin_sync.coach_v5 import is_ftp_question
        self.assertFalse(is_ftp_question("Evalúa la actividad de hoy. Datos: potencia, FC, FTP actual 329 W."))
        self.assertTrue(is_ftp_question("¿Puedes calcular mi FTP actual y mis zonas de entrenamiento?"))

    def test_known_load_is_a_lower_bound(self):
        acts = [{"local_date": (TODAY - timedelta(days=d)).isoformat(), "sport": "cycling", "duration_s": 3600,
                 "training_load": 60} for d in range(8, 28, 4)]
        acts += [{"local_date": TODAY.isoformat(), "sport": "cycling", "duration_s": 20000, "training_load": 326},
                 {"local_date": (TODAY - timedelta(days=1)).isoformat(), "sport": "cycling", "duration_s": 3600},
                 {"local_date": (TODAY - timedelta(days=2)).isoformat(), "sport": "cycling", "duration_s": 3600}]
        load = load_summary(acts, TODAY)
        self.assertEqual(load["load_trend"], "well_above_usual")
        self.assertIn("acute_chronic_ratio_min", load)

    def test_more_unbacked_claims(self):
        packet = {"question_scope": {"kind": "activity"}, "wellness_trend": {"days_with_data": 4},
                  "load": {"ctl": 5, "load_note": "x"}}
        for text in ("El rendimiento cayó en la segunda mitad.", "Mantuviste un esfuerzo bastante constante.",
                     "Tu bienestar muestra una tendencia negativa.", "Tienes una base aeróbica sólida.",
                     "Tu carga actual es baja.", "Debes proponer una semana tipo."):
            self.assertTrue(unsupported_claims(text, packet), text)

    def test_weeks_between_races(self):
        races = race_calendar("", {"saved_races": [{"name": "Castellón", "date": "2027-02-21"},
                                                   {"name": "Millars", "date": "2027-03-14"}]}, TODAY)
        self.assertEqual(races[-1]["weeks_after_previous"], 3)


class EvalNineFixesTest(unittest.TestCase):
    def test_race_vs_target(self):
        from garmin_sync.coach_v5 import race_vs_target
        out = race_vs_target({"duration_min": 223.2, "pace": "5:16 min/km"}, {"target": "3:40:00", "target_pace": "5:13/km"})
        self.assertEqual(out["vs_target_pace"], "3 s/km más lento que el objetivo")
        self.assertTrue(out["vs_target_time"].startswith("3 min"))

    def test_halves_question_uses_template(self):
        from garmin_sync.coach_v5 import is_lap_question
        self.assertTrue(is_lap_question("¿Qué diferencias hubo entre la primera y la segunda mitad?"))

    def test_race_gap_and_wellness_adjectives(self):
        packet = {"athlete": {"races": [{"name": "Millars", "date": "2027-03-14", "weeks_after_previous": 3,
                                         "previous_race": "Castellón"}]},
                  "wellness_trend": {"days_with_data": 4}, "question_scope": {"kind": "planning"}}
        self.assertTrue(unsupported_claims("Hay una semana de diferencia entre ambas.", packet))
        self.assertTrue(unsupported_claims("Tu bienestar es preocupante.", packet))
        self.assertEqual(unsupported_claims("Hay tres semanas de diferencia entre ambas.", packet), [])


if __name__ == "__main__":
    unittest.main()


class EvalTenFixesTest(unittest.TestCase):
    def test_trend_direction_is_checked(self):
        packet = {"history": {"efficiency_trend": {"cycling": {"direction": "worse"}}}, "question_scope": {"kind": "history"}}
        self.assertTrue(unsupported_claims("Tu eficiencia ha mejorado un 13,1 % en bici.", packet))
        self.assertEqual(unsupported_claims("Tu eficiencia en bici ha empeorado un 13,1 %.", packet), [])
        self.assertTrue(unsupported_claims("La VFC subió un 5 %, señal de fatiga.", {}))

    def test_relation_computed_in_code(self):
        from garmin_sync.coach_v5 import load_wellness_relation, relation_answer
        weekly, series = [], {}
        for i in range(8):
            start = date(2026, 10, 19) + timedelta(days=7 * i)
            weekly.append({"week_start": start.isoformat(), "load": 500 if i in (2, 5) else 200})
            for d in range(7):
                series[start + timedelta(days=d)] = {"resting_hr": 50 if i in (2, 5) else 45, "hrv_ms": 50}
        relation = load_wellness_relation(weekly, series)
        self.assertEqual(relation["metrics"]["resting_hr"]["difference"], 5.0)
        text = relation_answer({"history": {"load_wellness_relation": relation}})
        self.assertIn("empeoró: pulso en reposo", text)
        self.assertIn("no demuestra causa", text)


class IntervalsSourceTest(unittest.TestCase):
    def test_rolling_ftp_and_load_source(self):
        context = _context()
        context["sync"]["payload"]["summary"]["activities"][0]["rolling_ftp"] = 262
        context["sync"]["payload"]["wellness"] = {"effective": {"ctl": {"value": 63.3, "source": "intervals"},
                                                                "atl": {"value": 57.9, "source": "intervals"},
                                                                "tsb": {"value": 5.4, "source": "intervals"}}}
        now = datetime(2026, 12, 17, 11, 0, tzinfo=MADRID)
        packet = build_packet("¿Puedes calcular mi FTP actual y mis zonas de entrenamiento?", context, now=now)
        self.assertEqual(packet["athlete"]["ftp_w"], 262)
        self.assertEqual(packet["athlete"]["garmin_registered_ftp_w"], 300)
        self.assertEqual((packet["load"]["ctl"], packet["load"]["atl_ctl_tsb_source"]), (63.3, "intervals"))
        from garmin_sync.coach_v5 import ftp_answer
        self.assertIn("262 W, según intervals.icu", ftp_answer(packet))


if __name__ == "__main__":
    unittest.main()
