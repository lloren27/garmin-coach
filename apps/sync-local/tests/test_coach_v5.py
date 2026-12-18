import json
import unittest
from datetime import date, datetime, timedelta
from zoneinfo import ZoneInfo

from garmin_sync.coach_analytics import (
    baseline,
    best_power_windows,
    compare_with_similar,
    load_summary,
    recovery_status,
    wellness_metrics,
    wellness_series,
)
from garmin_sync.coach_v5 import (
    V5Failure,
    build_messages,
    build_packet,
    detect_sport,
    format_problems,
    is_lap_question,
    is_change_request,
    parse_power_samples,
    run_coach_v5,
    ungrounded_numbers,
    unsupported_claims,
    wants_power_curve,
)

MADRID = ZoneInfo("Europe/Madrid")
NOW = datetime(2026, 12, 10, 0, 15, tzinfo=MADRID)


def ride(day: date, *, minutes=90, hr=140, np=200, avg=180, maxp=650, load=120, km=45.0, source="garmin",
         ident=None):
    return {
        "id": ident or f"1{day.strftime('%Y%m%d')}",
        "source": source, "date": day.isoformat(), "started_at": f"{day.isoformat()}T18:00:00",
        "name": "Ciclismo", "sport": "cycling", "km": km, "duration_s": minutes * 60,
        "avg_hr": hr, "max_hr": hr + 30, "avg_power": avg, "normalized_power": np, "max_power": maxp,
        "training_load": load, "avg_speed_kmh": round(km / (minutes / 60), 1),
    }


def run(day: date, *, minutes=50, hr=150, km=10.0, load=80):
    return {
        "id": f"2{day.strftime('%Y%m%d')}", "source": "garmin", "date": day.isoformat(),
        "started_at": f"{day.isoformat()}T08:00:00", "name": "Carrera", "sport": "running",
        "km": km, "duration_s": minutes * 60, "avg_hr": hr, "max_hr": hr + 20, "training_load": load,
    }


def wellness_view(day: date, *, rhr=50, sleep=420, score=75, stress=30, garmin_score=None):
    effective = {
        "date": day.isoformat(),
        "resting_hr": {"value": rhr, "source": "zepp"},
        "sleep": {"total_minutes": sleep, "score": garmin_score if garmin_score is not None else score,
                  "start": f"{day.isoformat()}T00:00:00+01:00", "end": f"{day.isoformat()}T07:00:00+01:00"},
        "stress": {"avg": stress, "source": "zepp"},
    }
    return {"effective": effective}


def context(days_of_history=20, **overrides):
    target = date(2026, 12, 9)
    activities = [ride(target, np=215, hr=138, maxp=720)]
    for offset in (3, 6, 10, 14, 20):
        activities.append(ride(target - timedelta(days=offset), np=200, hr=142))
    activities.append(run(target - timedelta(days=1)))
    history = []
    for offset in range(days_of_history, 0, -1):
        day = target - timedelta(days=offset)
        history.append({"generated_at": f"{day.isoformat()}T09:00:00+01:00",
                        "wellness": {"schema_version": 2, **wellness_view(day, rhr=50 + offset % 3)}})
    current = {"schema_version": 2, **wellness_view(target, rhr=56, sleep=330, stress=45),
               "history": {target.isoformat(): wellness_view(target, rhr=56, sleep=330, stress=45)}}
    ctx = {
        "sync": {"payload": {"summary": {"activities": activities}, "wellness": current,
                             "physiology": {"cycling_ftp": {"ftp": 250}}}},
        "history": history,
        "training_plan": {"sessions": [{"date": "2026-12-09", "sport": "cycling", "title": "Z2 90 min"}]},
    }
    ctx.update(overrides)
    return ctx


class AnalyticsTests(unittest.TestCase):
    def test_invalid_garmin_sleep_score_is_dropped(self):
        metrics = wellness_metrics(wellness_view(date(2026, 12, 9), garmin_score=0))
        self.assertNotIn("sleep_score", metrics)
        self.assertEqual(metrics["resting_hr"], 50)

    def test_baseline_requires_history(self):
        self.assertEqual(baseline([50, 51], 55)["status"], "insufficient_history")
        result = baseline([50, 51, 50, 52, 49, 50, 51, 50], 56)
        self.assertEqual(result["position"], "above")
        self.assertEqual(result["median"], 50)

    def test_recovery_detects_worse_than_usual(self):
        ctx = context()
        series = wellness_series(ctx["history"], ctx["sync"]["payload"]["wellness"], date(2026, 12, 9))
        status = recovery_status(series, date(2026, 12, 9))
        self.assertEqual(status["overall"], "worse_than_usual")
        self.assertEqual(status["metrics"]["resting_hr"]["position"], "above")

    def test_recovery_not_assessable_with_short_history(self):
        ctx = context(days_of_history=3)
        series = wellness_series(ctx["history"], ctx["sync"]["payload"]["wellness"], date(2026, 12, 9))
        self.assertEqual(recovery_status(series, date(2026, 12, 9))["overall"], "not_assessable")

    def test_similar_session_comparison(self):
        activities = context()["sync"]["payload"]["summary"]["activities"]
        result = compare_with_similar(activities[0], activities, 250)
        self.assertEqual(result["own_sessions_compared"], 5)
        self.assertEqual(result["normalized_power_w"]["delta_pct"], 7.5)
        self.assertGreater(result["watts_per_beat"]["delta_pct"], 0)

    def test_load_ratio(self):
        activities = context()["sync"]["payload"]["summary"]["activities"]
        load = load_summary(activities, date(2026, 12, 9))
        self.assertIn("acute_chronic_ratio", load)
        self.assertEqual(load["by_sport"]["cycling"]["sessions_7d"], 3)

    def test_best_power_windows_constant_and_peak(self):
        samples = [(t, 200.0) for t in range(0, 3600)]
        samples[600:1800] = [(t, 300.0) for t in range(600, 1800)]
        best = best_power_windows(samples)
        self.assertEqual(best["20min"], 300)
        self.assertEqual(best["60min"], 233)
        self.assertEqual(best["5min"], 300)

    def test_best_power_treats_long_gaps_as_zero(self):
        samples = [(0, 300.0), (1, 300.0), (600, 300.0), (601, 300.0)]
        self.assertLess(best_power_windows(samples, windows=(300,))["5min"], 10)

    def test_parse_power_samples(self):
        details = {"metricDescriptors": [{"key": "sumElapsedDuration", "metricsIndex": 0},
                                         {"key": "directPower", "metricsIndex": 1}],
                   "activityDetailMetrics": [{"metrics": [10.0, 200]}, {"metrics": [11.0, 210]},
                                             {"metrics": [12.0, None]}]}
        self.assertEqual(parse_power_samples(details), [(0.0, 200.0), (1.0, 210.0)])


class QuestionTests(unittest.TestCase):
    def test_sport_detection(self):
        self.assertEqual(detect_sport("Analiza mi entrenamiento de ciclismo del 9 de diciembre."), "cycling")
        self.assertEqual(detect_sport("Cual ha sido el parcial más rapido en mi carrera de hoy"), "running")
        self.assertEqual(detect_sport("la carrera de gravel de hoy"), "cycling")
        self.assertIsNone(detect_sport("que tal fue mi entreno de hoy"))

    def test_power_curve_and_change_detection(self):
        self.assertTrue(wants_power_curve("quiero mi potencia maxima sostenida durante 20 minutos"))
        self.assertFalse(wants_power_curve("Cual ha sido mi potencia maxima en el entreno de ayer"))
        self.assertTrue(is_change_request("cambia la sesion del jueves del plan"))
        self.assertFalse(is_change_request("que tal fue mi entreno de hoy"))
        self.assertTrue(is_lap_question("Cual ha sido el parcial más rapido en mi carrera de hoy"))
        self.assertFalse(is_lap_question("Analiza mi entrenamiento de ciclismo del 9 de diciembre."))


class PacketTests(unittest.TestCase):
    def test_yesterday_max_power_is_in_packet(self):
        packet = build_packet("Cual ha sido mi potencia maxima en el entreno de ayer", context(), now=NOW)
        self.assertEqual(packet["question_scope"]["dates"], ["2026-12-09"])
        self.assertEqual(packet["activities"][0]["max_power_w"], 720)
        self.assertEqual(packet["activities"][0]["intensity_factor"], 0.86)
        self.assertEqual(packet["plan_sessions"][0]["title"], "Z2 90 min")

    def test_power_curve_without_provider_is_reported(self):
        packet = build_packet("En mi actividad ciclista del 9 de Diciembre, potencia maxima sostenida 20 minutos",
                              context(), now=NOW)
        self.assertEqual(packet["best_power"], [])
        self.assertTrue(any("segundo a segundo" in note for note in packet["data_notes"]))

    def test_power_curve_with_provider(self):
        class Provider:
            def get_power_samples(self, activity_id, *, timeout_seconds):
                self.asked = activity_id
                return [(t, 260.0 if t < 1500 else 150.0) for t in range(0, 5400)]
        provider = Provider()
        packet = build_packet("potencia sostenida 20 minutos del 9 de diciembre en bici", context(), now=NOW,
                              power_provider=provider)
        self.assertEqual(provider.asked, "120261209")
        self.assertEqual(packet["best_power"][0]["best_mean_power_w"]["20min"], 260)

    def test_no_date_uses_latest_activity_of_sport(self):
        packet = build_packet("Cual ha sido el parcial más rapido en mi carrera", context(), now=NOW)
        self.assertEqual(packet["question_scope"]["dates"], ["2026-12-08"])
        self.assertEqual(packet["activities"][0]["sport"], "running")


def structured(direct, *, interpretation="Comparado con tus sesiones similares fue una sesión normal para ti.",
               conclusion="Sesión correcta.", recommendation="Mañana rodaje suave y descanso activo.", score=""):
    return {"direct_answer": direct, "interpretation": interpretation, "score": score,
            "conclusion": conclusion, "recommendation": recommendation, "confidence": "media",
            "missing_data": []}


def fake_model(answers):
    calls = []

    def call(messages, timeout, schema):
        calls.append(messages)
        return {"message": {"content": json.dumps(answers[len(calls) - 1], ensure_ascii=False)}}
    call.calls = calls
    return call


class RunTests(unittest.TestCase):
    def test_grounding_accepts_packet_numbers_and_rejects_invented(self):
        packet = build_packet("Analiza mi entrenamiento de ciclismo del 9 de diciembre.", context(), now=NOW)
        good = "El 9 de diciembre hiciste 90 minutos con 215 W normalizados, un 7,5 % más que tus sesiones similares."
        self.assertEqual(ungrounded_numbers(good, packet, ""), [])
        self.assertEqual(ungrounded_numbers("Tu FTP real es 287 W.", packet, ""), ["287"])
        self.assertEqual(ungrounded_numbers("Rodaste 1 h 30 min a 4:35 min/km.", packet, ""), ["4:35"])

    def test_successful_answer(self):
        model = fake_model([structured("Ayer moviste 215 W normalizados en 90 minutos.")])
        result = run_coach_v5("Analiza mi entrenamiento de ayer", context(), now=NOW, model_call=model)
        self.assertIn("215 W", result.answer)
        self.assertIn("Conclusión: Sesión correcta.", result.answer)
        self.assertIn("Recomendación: Mañana rodaje suave", result.answer)
        self.assertEqual(result.structured_output["engine"], "v5")
        self.assertEqual(len(model.calls), 1)
        self.assertIn("PAQUETE", model.calls[0][1]["content"])

    def test_retry_after_ungrounded_numbers(self):
        model = fake_model([
            structured("Ayer moviste 812 W normalizados, un récord personal claro."),
            structured("Ayer moviste 215 W normalizados."),
        ])
        result = run_coach_v5("Analiza mi entrenamiento de ayer", context(), now=NOW, model_call=model)
        self.assertIn("215", result.answer)
        self.assertIn("812", model.calls[1][-1]["content"])

    def test_fails_after_two_ungrounded_answers_without_activity(self):
        bad = structured("Ayer moviste 812 W normalizados, un récord personal claro.")
        ctx = context()
        ctx["sync"]["payload"]["summary"]["activities"] = []
        with self.assertRaises(V5Failure) as caught:
            run_coach_v5("Analiza mi entrenamiento de ayer", ctx, now=NOW, model_call=fake_model([bad, bad]))
        self.assertEqual(caught.exception.code, "UNGROUNDED_CONTENT")

    def test_invented_lap_and_companions_are_rejected(self):
        packet = build_packet("Cual ha sido el parcial más rapido en mi carrera", context(), now=NOW)
        self.assertTrue(any("NO contiene parciales" in note for note in packet["data_notes"]))
        self.assertTrue(unsupported_claims("El parcial más rápido fue el último kilómetro.", packet))
        self.assertEqual(unsupported_claims("No tengo los parciales de esta carrera.", packet), [])
        self.assertTrue(unsupported_claims("Fuiste más rápido que tus compañeros.", packet))

    def test_missing_max_power_is_noted(self):
        ctx = context()
        for activity in ctx["sync"]["payload"]["summary"]["activities"]:
            activity.pop("max_power", None)
        packet = build_packet("Cual ha sido mi potencia maxima en el entreno de ayer", ctx, now=NOW)
        self.assertTrue(any("max_hr es pulso" in note for note in packet["data_notes"]))

    def test_persisted_daily_wellness_builds_baseline(self):
        ctx = context(days_of_history=0)
        ctx["wellness_days"] = {
            (date(2026, 12, 9) - timedelta(days=offset)).isoformat():
                wellness_view(date(2026, 12, 9) - timedelta(days=offset))["effective"]
            for offset in range(1, 15)}
        packet = build_packet("que tal fue mi entreno del 9 de diciembre", ctx, now=NOW)
        self.assertEqual(packet["recovery"]["overall"], "worse_than_usual")

    def test_snapshot_rows_with_payload_are_read(self):
        ctx = context(days_of_history=0)
        ctx["history"] = [{"received_at": f"{(date(2026, 12, 9) - timedelta(days=o)).isoformat()}T09:00:00+00:00",
                           "payload": {"wellness": {"schema_version": 2,
                                                    **wellness_view(date(2026, 12, 9) - timedelta(days=o))}}}
                          for o in range(1, 10)]
        packet = build_packet("que tal fue mi entreno del 9 de diciembre", ctx, now=NOW)
        self.assertNotEqual(packet["recovery"]["overall"], "not_assessable")

    def test_salvage_drops_only_bad_sentences(self):
        bad = structured("Ayer moviste 215 W normalizados.",
                         interpretation="Fue un 7,5 % más que tus sesiones parecidas. Eso supone un 40 % más de fatiga.")
        result = run_coach_v5("Analiza mi entrenamiento de ayer", context(), now=NOW,
                              model_call=fake_model([bad, bad]))
        self.assertNotIn("40 %", result.answer)
        self.assertIn("7,5 %", result.answer)
        self.assertEqual(result.event["validation"], "pruned_after_retry")

    def test_simple_metric_questions_use_templates_without_model(self):
        model = fake_model([])
        result = run_coach_v5("Cual ha sido mi potencia maxima en el entreno de ayer", context(), now=NOW,
                              model_call=model)
        self.assertIn("potencia máxima", result.answer)
        self.assertIn("720 W", result.answer)
        self.assertEqual(model.calls, [])
        lap = run_coach_v5("Cual ha sido el parcial más rapido en mi carrera", context(), now=NOW, model_call=model)
        self.assertIn("No tengo los parciales", lap.answer)
        self.assertIn("min/km", lap.answer)
        self.assertEqual(model.calls, [])

    def test_twenty_minute_power_template(self):
        class Provider:
            def get_power_samples(self, activity_id, *, timeout_seconds):
                return [(t, 260.0 if t < 1500 else 150.0) for t in range(0, 5400)]
        result = run_coach_v5("En mi actividad ciclista del 9 de Diciembre, potencia maxima sostenida durante 20 minutos",
                              context(), now=NOW, model_call=fake_model([]), power_provider=Provider())
        self.assertIn("20 minutos", result.answer)
        self.assertIn("260 W", result.answer)

    def test_rounded_packet_numbers_are_accepted(self):
        packet = build_packet("Analiza mi entrenamiento de ciclismo del 9 de diciembre.", context(), now=NOW)
        packet["load"]["acute_chronic_ratio"] = 0.86
        packet["extra"] = {"delta_pct": 70.6}
        self.assertEqual(ungrounded_numbers("La carga fue un 70 % menor.", packet, ""), [])
        self.assertEqual(ungrounded_numbers("El ratio es 86.", packet, ""), ["86"])

    def test_unrequested_score_is_dropped(self):
        model = fake_model([structured("Ayer moviste 215 W normalizados.", score="4 de 5: sesión dura.")])
        result = run_coach_v5("Analiza mi entrenamiento de ayer", context(), now=NOW, model_call=model)
        self.assertNotIn("4 de 5", result.answer)
        self.assertIn('deja "score" vacío', model.calls[0][1]["content"])
        week = build_messages("¿Como seria una semana posterior óptima? puntúa del 1 al 5",
                              build_packet("que tal hoy", context(), now=NOW))
        self.assertIn("7 días", week[1]["content"])
        self.assertNotIn('deja "score" vacío', week[1]["content"])

    def test_lap_template_names_non_garmin_source(self):
        ctx = context()
        ctx["sync"]["payload"]["summary"]["activities"][-1]["source"] = "strava"
        result = run_coach_v5("Cual ha sido el parcial más rapido en mi carrera", ctx, now=NOW,
                              model_call=fake_model([]))
        self.assertIn("Strava", result.answer)
        self.assertNotIn("V4", result.answer)

    def test_missing_max_power_offers_best_minute(self):
        class Provider:
            def get_power_samples(self, activity_id, *, timeout_seconds):
                return [(t, 400.0 if t < 60 else 150.0) for t in range(0, 5400)]
        ctx = context()
        for activity in ctx["sync"]["payload"]["summary"]["activities"]:
            activity.pop("max_power", None)
        result = run_coach_v5("Cual ha sido mi potencia maxima en el entreno de ayer", ctx, now=NOW,
                              model_call=fake_model([]), power_provider=Provider())
        self.assertIn("mejor minuto fue de 400 W", result.answer)

    def test_assessment_labels_and_coherence(self):
        packet = build_packet("Analiza mi entrenamiento de ciclismo del 9 de diciembre.", context(), now=NOW)
        labels = packet["assessment"]
        self.assertIn(labels["session_cost"], {"low", "moderate", "high", "very_high"})
        packet["assessment"] = {**labels, "session_cost": "low", "recommended_focus": "continue_normal_training"}
        self.assertTrue(unsupported_claims("Fue una sesión muy exigente.", packet))
        self.assertTrue(unsupported_claims("Haz descanso total mañana.", packet))
        self.assertEqual(unsupported_claims("Fue una sesión suave; sigue normal.", packet), [])

    def test_week_plan_must_have_seven_days(self):
        q = "¿Como seria una semana posterior óptima para recuperarme?"
        self.assertTrue(format_problems(q, "Lunes descanso. Martes suave."))
        self.assertEqual(format_problems(q, "Lunes a. Martes b. Miércoles c. Jueves d. Viernes e. Sábado f. Domingo g."), [])
        self.assertEqual(format_problems("analiza hoy", "Mañana suave."), [])

    def test_model_failure_on_analysis_uses_assessment_template(self):
        bad = structured("Ayer moviste 812 W normalizados.", conclusion="Récord de 999 W.")
        result = run_coach_v5("Analiza mi entrenamiento de ayer", context(), now=NOW, model_call=fake_model([bad, bad]))
        self.assertEqual(result.event["validation"], "factual_fallback")
        self.assertIn("Valoración de tu salida en bici", result.answer)
        self.assertEqual(ungrounded_numbers(result.answer, build_packet("Analiza mi entrenamiento de ayer", context(), now=NOW), ""), [])

    def test_verdict_labels(self):
        activities = context()["sync"]["payload"]["summary"]["activities"]
        verdict = compare_with_similar(activities[0], activities, 250)["verdict"]
        self.assertEqual(verdict["intensity_vs_own"], "higher")
        self.assertEqual(verdict["efficiency_vs_own"], "better")

    def test_plan_change_is_not_handled(self):
        with self.assertRaises(V5Failure) as caught:
            run_coach_v5("cambia la sesion de mañana del plan", context(), now=NOW, model_call=fake_model([]))
        self.assertEqual(caught.exception.code, "PLAN_CHANGE_REQUEST")

    def test_model_error_becomes_failure(self):
        def broken(messages, timeout, schema):
            raise TimeoutError("slow")
        with self.assertRaises(V5Failure) as caught:
            run_coach_v5("que tal fue mi entreno de hoy", context(), now=NOW, model_call=broken)
        self.assertEqual(caught.exception.code, "MODEL_ERROR_TimeoutError")


class EvalFiveFixesTest(unittest.TestCase):
    def _packet(self):
        return {
            "question_scope": {"dates": ["2026-12-14"]},
            "activities": [{"name": "Rodaje", "sport": "running", "date": "2026-12-14", "training_load": 80,
                            "comparison_with_similar_sessions": {
                                "training_load": {"delta_pct": 12.5, "own_median": 71}}}],
            "load": {"acute_chronic_ratio": 1.1},
            "assessment": {"session_cost": "moderate", "effort_score_1_5": 3, "week_load": "usual",
                           "recommended_focus": "continue_normal_training"},
        }

    def test_fallback_spacing_score_and_week(self):
        from garmin_sync.coach_v5 import assessment_answer
        text = assessment_answer(self._packet(), "Puntúa el esfuerzo de 1 a 5 y dame la semana siguiente")
        self.assertIn("La carga es un 12,5 %", text)
        self.assertNotIn("cargaes", text)
        self.assertIn("3 de 5", text)
        self.assertEqual(format_problems("la semana siguiente", text), [])
        self.assertIn("rodaje", text)

    def test_suggested_durations_are_grounded(self):
        self.assertEqual(ungrounded_numbers("Martes: bici suave 45 min. Jueves 30-60 minutos.",
                                            self._packet(), ""), [])
        self.assertEqual(ungrounded_numbers("Hiciste 87 vatios.", self._packet(), ""), ["87"])

    def test_easy_days_in_recommendation_do_not_contradict_hard_session(self):
        packet = self._packet()
        packet["assessment"]["session_cost"] = "high"
        text = "Fue una sesión exigente. Recomendación: Martes: bici muy suave 45 min."
        self.assertEqual(unsupported_claims(text, packet), [])
        self.assertTrue(unsupported_claims("Fue una sesión muy suave. Recomendación: descansa.", packet))

    def test_effort_score_follows_session_cost(self):
        from garmin_sync.coach_v5 import assessment_labels
        labels = assessment_labels({"session_intensity": "moderate",
                                    "comparison_with_similar_sessions": {"verdict": {"load_vs_own": "similar"}}}, {})
        self.assertEqual(labels["session_cost"], "moderate")
        self.assertEqual(labels["effort_score_1_5"], 3)

    def test_reminders_for_performance_scores_and_strengths(self):
        packet = self._packet() | {"best_power": [{"date": "2026-12-14", "best_mean_power_w": {"300": 250}}]}
        content = build_messages("Analízala como analista: notas de 0 a 10, puntos fuertes y a mejorar",
                                 packet)[1]["content"]
        self.assertIn("best_power", content.split("RECUERDA")[1])
        self.assertIn("effort_score_1_5", content.split("RECUERDA")[1])
        self.assertIn("puntos fuertes", content.split("RECUERDA")[1])


if __name__ == "__main__":
    unittest.main()


class GoalPlanContextTests(unittest.TestCase):
    """The coach reads the saved goal plan: phase, week load and adherence."""

    def plan(self):
        # NOW is Thursday 2026-12-10 (week of Monday 2026-12-07).
        return {
            "objective": "Castellon Gravel race (21/02/2027)", "start_date": "2026-12-07", "end_date": "2026-12-13",
            "goal_plan": {"readiness": "normal", "macro": [
                {"week_start": "2026-12-07", "phase": "build", "label": "Construcción", "target_load": 450,
                 "goal": "Castellon Gravel race", "weeks_to_goal": 10, "events": []},
                {"week_start": "2026-12-14", "phase": "build", "label": "Construcción", "target_load": 480,
                 "goal": "Castellon Gravel race", "weeks_to_goal": 9, "events": []},
                {"week_start": "2027-02-15", "phase": "race", "label": "Semana de carrera", "target_load": 300,
                 "events": [{"name": "Castellon Gravel race", "date": "2027-02-21", "priority": "A"}]}]},
            "sessions": [
                {"date": "2026-12-09", "sport": "cycling", "title": "Umbral", "duration_min": 75, "status": "planned"},
                {"date": "2026-12-08", "sport": "running", "title": "Rodaje", "duration_min": 40, "status": "planned"},
                {"date": "2026-12-11", "sport": "cycling", "title": "Z2", "duration_min": 90, "status": "planned"},
            ],
        }

    def test_packet_has_phase_load_and_adherence(self):
        packet = build_packet("¿Cómo voy con el plan?", context(training_plan=self.plan()), now=NOW)
        self.assertEqual(packet["question_scope"]["kind"], "planning")
        status = packet["goal_plan"]
        self.assertEqual(status["this_week"]["phase"], "Construcción")
        self.assertEqual(status["this_week"]["target_load"], 450)
        # Ride on 9 Dec (120) + run on 8 Dec (80) are in the week.
        self.assertEqual(status["this_week"]["load_done_so_far"], 200)
        self.assertEqual([s["title"] for s in status["sessions_done"]], ["Rodaje", "Umbral"])
        self.assertEqual(status["sessions_missed"], [])
        self.assertEqual(status["adherence"], "on_track")
        self.assertEqual(status["next_sessions"][0]["title"], "Z2")
        self.assertEqual(status["next_goal_race"]["name"], "Castellon Gravel race")
        self.assertIn("goal_plan", build_messages("¿Cómo voy con el plan?", packet)[-1]["content"])

    def test_missed_session_and_no_goal_plan(self):
        plan = self.plan()
        plan["sessions"][1]["date"] = "2026-12-07"  # nothing was done on Monday
        status = build_packet("¿Qué toca hoy?", context(training_plan=plan), now=NOW)["goal_plan"]
        self.assertEqual([s["title"] for s in status["sessions_missed"]], ["Rodaje"])
        self.assertEqual(status["adherence"], "slightly_behind")
        self.assertNotIn("goal_plan", build_packet("¿Qué toca hoy?", context(), now=NOW))


class GarminLapsTests(unittest.TestCase):
    class Provider:
        def __init__(self):
            self.calls = []

        def get_power_samples(self, activity_id, *, timeout_seconds):
            return []

        def get_laps(self, activity_id, *, timeout_seconds):
            self.calls.append(activity_id)
            laps = []
            for index, (seconds, hr) in enumerate([(300, 140), (290, 145), (310, 150)], start=1):
                laps.append({"lapIndex": index, "distance": 1000.0, "duration": float(seconds),
                             "movingDuration": float(seconds), "elapsedDuration": float(seconds),
                             "averageSpeed": 1000.0 / seconds, "averageHR": hr})
            laps.append({"lapIndex": 4, "distance": 500.0, "duration": 140.0, "movingDuration": 140.0,
                         "elapsedDuration": 140.0, "averageSpeed": 500 / 140, "averageHR": 152})
            return {"distance": 3500.0, "lapCount": 4}, {"lapDTOs": laps}

    def test_fastest_km_comes_from_garmin_laps(self):
        provider = self.Provider()
        question = "Cual fue mi kilometro más rapido corriendo el 8 de diciembre"
        packet = build_packet(question, context(), now=NOW, power_provider=provider)
        self.assertEqual(provider.calls, ["220261208"])
        laps = packet["laps"][0]
        self.assertEqual(laps["fastest_full_lap"], 2)
        self.assertEqual(laps["laps"][1]["pace_min_km"], "4:50")
        self.assertEqual(laps["slowest_full_lap"], 3)  # the short last lap does not count
        from garmin_sync.coach_v5 import factual_answer
        answer = factual_answer(question, packet)
        self.assertIn("la vuelta 2 (1 km en 4:50): 4:50 min/km, 145 ppm", answer)
        self.assertNotIn("No tengo los parciales", answer)

    def test_without_provider_says_laps_are_missing(self):
        packet = build_packet("Cual fue mi kilometro más rapido en la carrera de ayer", context(), now=NOW)
        self.assertNotIn("laps", packet)
