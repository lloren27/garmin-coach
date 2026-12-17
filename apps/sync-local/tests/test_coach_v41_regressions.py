"""Regression tests for the Coach V4.1 failures found in the first local evaluation (a25a666).

Each case reproduces the model output observed for P04, P05, P06, P07, A01, A03 and A04
with the real model, and checks the corrected contract without relaxing validation.
"""
import copy
import json
import subprocess
import sys
import unittest
from pathlib import Path

from garmin_sync import ai_worker
from garmin_sync.coach_v4 import V4Failure, _sensor_lap_rank, is_v4_eligible, run_coach_v4

from test_coach_v4 import JOB, NOW, FakeProvider, candidate, model_response as _model_response


def model_response(tool="fastest_lap", **overrides):
    """The real model leaves sport=null; Python derives the sport from the question."""
    return _model_response(tool, **{"sport": None, **overrides})

FIXTURES = Path(__file__).parent / "fixtures" / "coach_v4_garmin_splits_synthetic.json"


def cycling_case():
    return json.loads(FIXTURES.read_text(encoding="utf-8"))["activities"][1]


def cycling_candidate(reference="activity-cycle-synthetic-001", started_at="2026-12-14T09:00:00+01:00"):
    case = cycling_case()
    return {
        "activity_ref": reference, "date": "2026-12-14", "started_at": started_at,
        "sport": "cycling", "has_conflict": False,
        "summary": {"distance_km": 20.0, "duration_s": 2750, "avg_hr": 126},
        "source_records": case["activity"]["source_records"],
    }


def cycling_provider(mutate_lap=None):
    case = cycling_case()
    response = copy.deepcopy(case["response"])
    if mutate_lap:
        mutate_lap(response["lapDTOs"][0])
    return FakeProvider({"summary": case["summary"], "splits": response})


class V41RegressionTests(unittest.TestCase):
    def run_v4(self, question, response, *, activities=None, provider=None):
        calls, fetched = [], []

        def model_call(messages, timeout, schema):
            calls.append(messages)
            return response(len(calls)) if callable(response) else response

        def fetch(job_id, start, end, sport, timeout):
            fetched.append((start, end, sport))
            return {"activities": [candidate()] if activities is None else activities, "truncated": False}

        provider = provider or FakeProvider()
        result = run_coach_v4(
            JOB["id"], question, JOB, model_call=model_call, fetch_activities=fetch,
            splits_provider=provider, now=NOW, threshold_seconds=150,
        )
        return result, calls, fetched, provider

    def assert_rejected(self, question, response, code, **kwargs):
        with self.assertRaises(V4Failure) as raised:
            self.run_v4(question, response, **kwargs)
        self.assertEqual(raised.exception.code, code)
        trace = raised.exception.event["evaluation_trace"]
        self.assertEqual(trace["argument_validation"], f"rejected:{code}")
        self.assertIn("model_arguments", trace)
        return raised.exception.event

    # P04: distance named in a lap question.
    def test_lap_distance_is_reported_when_requested(self):
        question = "¿Qué distancia recorrí en la segunda vuelta de carrera de ayer?"
        result, *_ = self.run_v4(question, model_response(
            "lap_detail", lap_index=2, requested_metrics=["distance"]))
        self.assertEqual(result.status, "completed")
        self.assertTrue(result.answer.startswith("Vuelta 2 — distancia 1000 m."))

    def test_lap_distance_omitted_by_model_is_still_rejected(self):
        question = "¿Qué distancia recorrí en la segunda vuelta de carrera de ayer?"
        event = self.assert_rejected(question, model_response("lap_detail", lap_index=2),
                                     "METRIC_ARGUMENT_MISMATCH")
        self.assertEqual(event["evaluation_trace"]["derived_from_question"]["requested_metrics"], ["distance"])

    # P05: speed was not representable, so the model chose an unrelated metric.
    def test_lap_speed_is_a_supported_metric(self):
        question = "¿Qué velocidad media tuvo la primera vuelta de bici del 14 de diciembre?"
        response = model_response("lap_detail", temporal_expression="14 de diciembre",
                                  lap_index=1, requested_metrics=["speed"])
        result, *_ = self.run_v4(question, response, activities=[cycling_candidate()],
                                 provider=cycling_provider())
        self.assertEqual(result.status, "completed")
        self.assertIn("velocidad media 25.71 km/h calculado a partir de distancia y duración", result.answer)

    def test_wrong_metric_for_speed_is_rejected(self):
        question = "¿Qué velocidad media tuvo la primera vuelta de bici del 14 de diciembre?"
        self.assert_rejected(question, model_response(
            "lap_detail", temporal_expression="14 de diciembre", lap_index=1, requested_metrics=["avg_hr"],
        ), "METRIC_ARGUMENT_MISMATCH", activities=[cycling_candidate()])

    def test_lap_pace_requires_pace_metric(self):
        question = "¿Cuál fue el ritmo de la tercera vuelta de carrera de ayer?"
        result, *_ = self.run_v4(question, model_response("lap_detail", lap_index=3, requested_metrics=["pace"]))
        self.assertIn("ritmo medio 5:20/km calculado", result.answer)
        self.assert_rejected(question, model_response("lap_detail", lap_index=3), "METRIC_ARGUMENT_MISMATCH")

    # A03: a generic detail request names no metric.
    def test_generic_activity_detail_requires_no_metrics(self):
        question = "Dame el detalle de la actividad de bicicleta del 14 de diciembre de 2026."
        self.assert_rejected(question, model_response(
            "activity_detail", temporal_expression="14 de diciembre de 2026", requested_metrics=["duration"],
        ), "METRIC_ARGUMENT_MISMATCH", activities=[cycling_candidate()])
        result, *_ = self.run_v4(question, model_response(
            "activity_detail", temporal_expression="14 de diciembre de 2026",
        ), activities=[cycling_candidate()])
        self.assertEqual(result.status, "completed")
        self.assertIn("20 km", result.answer)
        self.assertIn("2750 s", result.answer)
        self.assertNotIn("potencia", result.answer)

    def test_activity_speed_and_absent_power_are_explicit(self):
        question = "¿Qué velocidad y qué potencia media tuvo mi bici del 14 de diciembre?"
        result, *_ = self.run_v4(question, model_response(
            "activity_detail", temporal_expression="14 de diciembre", requested_metrics=["speed", "avg_power"],
        ), activities=[cycling_candidate()])
        self.assertIn("velocidad media 26.18 km/h (calculada a partir de distancia y duración)", result.answer)
        self.assertIn("No disponible en el registro de esta actividad: potencia media.", result.answer)

    # A04: an activity ordinal leaked into lap_index; the start time had no field.
    def test_activity_ordinal_is_not_a_lap_index(self):
        question = "¿Cuál fue la vuelta más rápida de la segunda carrera de ayer, la que empezó a las 18:00?"
        self.assert_rejected(question, model_response("fastest_lap", lap_index=2, activity_start_time="18:00"),
                             "UNEXPECTED_LAP_INDEX")

    def test_start_time_selects_activity_without_second_model_call(self):
        question = "¿Cuál fue la vuelta más rápida de la segunda carrera de ayer, la que empezó a las 18:00?"
        morning = candidate("activity-run-morning")
        evening = {**candidate("activity-run-synthetic-001"), "started_at": "2026-12-14T18:00:00+01:00"}
        result, calls, _fetched, provider = self.run_v4(
            question, model_response("fastest_lap", activity_start_time="18:00"), activities=[evening, morning])
        self.assertEqual(result.status, "completed")
        self.assertEqual(len(calls), 1)
        self.assertEqual(provider.activity["activity_ref"], "activity-run-synthetic-001")
        self.assertEqual(result.event["evaluation_trace"]["validated_arguments"]["activity_start_time"], "18:00")

    def test_start_time_must_match_question(self):
        question = "¿Cuál fue la vuelta más rápida de la carrera de ayer que empezó a las 18:00?"
        self.assert_rejected(question, model_response("fastest_lap", activity_start_time="19:00"),
                             "START_TIME_ARGUMENT_MISMATCH")
        self.assert_rejected(question, model_response("fastest_lap", activity_start_time="tarde"),
                             "START_TIME_ARGUMENT_INVALID")

    def test_start_time_without_matching_activity_is_no_data(self):
        question = "¿Cuál fue la vuelta más rápida de la carrera de ayer que empezó a las 21:30?"
        result, _calls, _fetched, provider = self.run_v4(
            question, model_response("fastest_lap", activity_start_time="21:30"))
        self.assertEqual(result.status, "no_data")
        self.assertIn("que empezara a las 21:30", result.answer)
        self.assertEqual(provider.calls, 0)

    # Independent I01/I12: same-day activities told apart by part of day.
    def test_part_of_day_selects_same_day_activity_without_model_selection(self):
        morning = {**candidate("activity-run-synthetic-001"), "started_at": "2026-12-14T07:10:00+01:00"}
        evening = {**candidate("activity-run-evening"), "started_at": "2026-12-14T19:45:00+01:00"}
        for question, expected in (
            ("¿Cuánto midió la segunda vuelta de mi carrera de ayer por la mañana?", "activity-run-synthetic-001"),
            ("Enséñame la segunda vuelta de la carrera de la tarde de ayer.", "activity-run-evening"),
        ):
            with self.subTest(question):
                metrics = ["distance"] if "midió" in question else []
                result, calls, _fetched, provider = self.run_v4(
                    question, model_response("lap_detail", lap_index=2, requested_metrics=metrics),
                    activities=[evening, morning])
                self.assertEqual(result.status, "completed")
                self.assertEqual(len(calls), 1)
                self.assertEqual(provider.activity["activity_ref"], expected)

    def test_part_of_day_without_match_is_no_data(self):
        morning = {**candidate("activity-run-synthetic-001"), "started_at": "2026-12-14T07:10:00+01:00"}
        other = {**candidate("activity-run-late-morning"), "started_at": "2026-12-14T11:00:00+01:00"}
        result, calls, _fetched, provider = self.run_v4(
            "¿Cuál fue la vuelta más rápida de la carrera de ayer por la noche?", model_response("fastest_lap"),
            activities=[morning, other])
        self.assertEqual(result.status, "no_data")
        self.assertIn("de carrera por la noche el 14/12/2026", result.answer)
        self.assertEqual(provider.calls, 0)

    # P06: no activity for the authorized owner.
    def test_no_owner_activity_is_explicit_no_data_not_error(self):
        question = "¿Cuál fue la vuelta más rápida de la carrera del 13 de diciembre?"
        for tool in ("fastest_lap", "slowest_lap", "lap_detail", "list_laps", "activity_detail",
                     "garmin_best_by_distance", "search_activities"):
            extra = {"lap_index": 2} if tool == "lap_detail" else {}
            if tool == "garmin_best_by_distance":
                question_for_tool = "¿Cuál es la mejor marca Garmin de 5 km de la carrera del 13 de diciembre?"
                extra = {"distance_m": 5000}
            elif tool == "lap_detail":
                question_for_tool = "Enséñame la segunda vuelta de la carrera del 13 de diciembre."
            elif tool == "slowest_lap":
                question_for_tool = "¿Cuál fue la vuelta más lenta de la carrera del 13 de diciembre?"
            else:
                question_for_tool = question
            with self.subTest(tool=tool):
                result, _calls, fetched, provider = self.run_v4(
                    question_for_tool,
                    model_response(tool, temporal_expression="13 de diciembre", **extra),
                    activities=[],
                )
                self.assertEqual(result.status, "no_data")
                self.assertTrue(result.answer.startswith("No encuentro ninguna actividad tuya de carrera el 13/12/2026"))
                self.assertEqual(provider.calls, 0)
                self.assertEqual(len(fetched), 1)

    # P07: a requested metric that is absent, null, zero or invalid.
    def test_absent_lap_power_is_named(self):
        question = "¿Qué potencia media tuve en la primera vuelta de bici del 14 de diciembre?"
        response = model_response("lap_detail", temporal_expression="14 de diciembre",
                                  lap_index=1, requested_metrics=["avg_power"])
        cases = {
            "absent": (lambda lap: lap.pop("averagePower"), "potencia media: Garmin no proporciona este dato"),
            "null": (lambda lap: lap.__setitem__("averagePower", None), "potencia media: Garmin no proporciona este dato"),
            "zero": (lambda lap: lap.__setitem__("averagePower", 0), "potencia media 0 W"),
            "invalid": (lambda lap: lap.__setitem__("averagePower", -5), "potencia media: Garmin envía un valor no válido"),
            "present": (None, "potencia media 150 W"),
        }
        for name, (mutate, expected) in cases.items():
            with self.subTest(name):
                result, *_ = self.run_v4(question, response, activities=[cycling_candidate()],
                                         provider=cycling_provider(mutate))
                self.assertEqual(result.status, "completed")
                self.assertTrue(result.answer.startswith(f"Vuelta 1 — {expected}"), result.answer)

    def test_metric_retrieval_error_is_technical_fallback_not_absence(self):
        question = "¿Qué potencia media tuve en la primera vuelta de bici del 14 de diciembre?"
        with self.assertRaises(V4Failure) as raised:
            self.run_v4(question, model_response(
                "lap_detail", temporal_expression="14 de diciembre", lap_index=1, requested_metrics=["avg_power"],
            ), activities=[cycling_candidate()], provider=FakeProvider(error=TimeoutError("slow")))
        self.assertEqual(raised.exception.code, "GARMIN_PROVIDER_TIMEOUT")

    # A01: plural forms were outside the scope gate.
    def test_plural_activity_queries_are_eligible(self):
        for question in ("Busca mis actividades de ciclismo del 18 de diciembre de 2026.",
                         "¿Qué salidas de bici hice ayer?", "Compara los ritmos de las vueltas de ayer."):
            with self.subTest(question):
                self.assertTrue(is_v4_eligible(question))
        self.assertFalse(is_v4_eligible("Cambia el plan de actividades de esta semana."))

    # Independent J04: a part of day inside temporal_expression must not add tomorrow.
    def test_part_of_day_in_temporal_expression_keeps_the_date(self):
        morning = {**candidate("activity-run-synthetic-001"), "started_at": "2026-12-14T07:10:00+01:00"}
        evening = {**candidate("activity-run-evening"), "started_at": "2026-12-14T19:45:00+01:00"}
        question = "Dime el ritmo de la vuelta 2 de la carrera de ayer de la mañana."
        result, _calls, fetched, provider = self.run_v4(question, model_response(
            "lap_detail", temporal_expression="ayer de la mañana", lap_index=2, requested_metrics=["pace"],
        ), activities=[evening, morning])
        self.assertEqual(result.status, "completed")
        self.assertEqual(fetched[0][:2], (NOW.date().replace(day=14), NOW.date()))
        self.assertEqual(provider.activity["activity_ref"], "activity-run-synthetic-001")

    def test_part_of_day_alone_is_not_a_date(self):
        result, _calls, fetched, _provider = self.run_v4(
            "¿Cuál fue la vuelta más rápida de la carrera de la mañana?",
            model_response(temporal_expression="de la mañana"))
        self.assertEqual(result.status, "clarification")
        self.assertEqual(fetched, [])

    # Independent J09: plural listing requests without "actividades".
    def test_plural_listing_requests_are_eligible_but_general_questions_are_not(self):
        self.assertTrue(is_v4_eligible("Busca mis carreras del 6 de diciembre."))
        self.assertTrue(is_v4_eligible("Muéstrame las salidas de bici de la semana pasada."))
        self.assertFalse(is_v4_eligible("¿Cómo fue mi carrera de ayer?"))
        self.assertFalse(is_v4_eligible("¿Qué tal van mis carreras esta semana?"))

    # Independent K08: "cuánto duró" names the lap duration for both deterministic rules.
    def test_spoken_duration_requires_and_accepts_all_durations(self):
        question = "¿Cuánto duró la primera vuelta de la carrera de ayer?"
        result, *_ = self.run_v4(question, model_response(
            "lap_detail", lap_index=1, requested_metrics=["duration"], include_all_durations=True))
        self.assertEqual(result.status, "completed")
        self.assertIn("duración: duration 310 s, movingDuration 300 s, elapsedDuration 320 s", result.answer)
        self.assert_rejected(question, model_response("lap_detail", lap_index=1, requested_metrics=["duration"]),
                             "DURATION_DETAIL_FLAG_MISSING")

    # Independent K10: a speed ranking must not answer a heart-rate ranking.
    def test_ranking_tool_must_be_asked_for(self):
        self.assert_rejected("¿Qué vuelta de la carrera de ayer tuvo más desnivel?", model_response("fastest_lap"),
                             "RANKING_TOOL_NOT_SUPPORTED_BY_QUESTION")
        self.assert_rejected("¿Cuál fue la vuelta más rápida de la carrera de ayer?", model_response("slowest_lap"),
                             "RANKING_TOOL_NOT_SUPPORTED_BY_QUESTION")
        for question, tool in (("¿Cuál fue mi mejor vuelta en la carrera de ayer?", "fastest_lap"),
                               ("¿Qué parcial fue el más lento de la carrera de ayer?", "slowest_lap")):
            with self.subTest(question):
                result, *_ = self.run_v4(question, model_response(tool))
                self.assertEqual(result.status, "completed")

    def test_heart_rate_lap_ranking_is_unavailable_without_model_call(self):
        result, calls, fetched, provider = self.run_v4(
            "¿Qué vuelta tuvo el pulso más alto en la carrera de ayer por la mañana?", model_response("fastest_lap"))
        self.assertEqual(result.status, "capability_unavailable")
        self.assertIn("no por pulso", result.answer)
        self.assertEqual((calls, fetched, provider.calls), ([], [], 0))

    def test_lap_counts_are_not_start_times(self):
        result, *_ = self.run_v4("¿Cuál fue la más rápida de las 6 vueltas de la carrera de ayer?",
                                 model_response("fastest_lap"))
        self.assertEqual(result.status, "completed")
        self.assertEqual(result.event["evaluation_trace"]["derived_from_question"]["activity_start_time"], [])

    # Independent L10: the written time is authoritative even if the model omits it.
    def test_omitted_start_time_is_taken_from_question(self):
        early = {**candidate("activity-run-synthetic-001"), "started_at": "2026-12-14T07:00:00+01:00"}
        late = {**candidate("activity-run-late"), "started_at": "2026-12-14T21:30:00+01:00"}
        for suffix in ("a las 7:00?", "a las 7.", "a las 7:00: dímelo."):
            with self.subTest(suffix):
                result, calls, *_ = self.run_v4(
                    "¿Cuál fue la vuelta más rápida de la carrera de ayer " + suffix,
                    model_response("fastest_lap"), activities=[early, late])
                self.assertEqual(result.status, "completed")
                self.assertEqual(len(calls), 1)
                self.assertEqual(result.event["evaluation_trace"]["validated_arguments"]["activity_start_time"], "07:00")

    def test_model_cannot_invent_start_time(self):
        self.assert_rejected("¿Cuál fue la vuelta más rápida de la carrera de ayer?",
                             model_response("fastest_lap", activity_start_time="07:00"),
                             "START_TIME_ARGUMENT_MISMATCH")

    # Independent L04: last and second-to-last laps are resolved from the lap list.
    def test_relative_lap_is_resolved_by_python(self):
        for question, index in (("¿Qué distancia tuvo la última vuelta de la carrera de ayer?", 3),
                                ("¿Qué distancia tuvo la penúltima vuelta de la carrera de ayer?", 2)):
            with self.subTest(question):
                result, *_ = self.run_v4(question, model_response("lap_detail", requested_metrics=["distance"]))
                self.assertEqual(result.event["evaluation_trace"]["resolved_lap_index"], index)
                self.assertIn(f"Vuelta {index}", result.answer)
        self.assert_rejected("Dame la última vuelta de la carrera de ayer.",
                             model_response("lap_detail", lap_index=1), "LAP_INDEX_ARGUMENT_MISMATCH")

    def test_last_activity_is_not_a_last_lap(self):
        result, *_ = self.run_v4("Dame la segunda vuelta de mi última carrera de ayer.",
                                 model_response("lap_detail", lap_index=2))
        self.assertIn("Vuelta 2", result.answer)

    # Independent L11: sensor lap rankings are declared unavailable without a model call.
    def test_sensor_lap_rankings_are_unavailable(self):
        for question, word in (
            ("¿Qué vuelta tuvo más potencia en la bici de ayer?", "potencia"),
            ("¿Cuál fue el parcial de mayor potencia de la carrera de ayer?", "potencia"),
            ("Dime la vuelta con menos pulso de la bici de ayer.", "pulso"),
            ("¿En qué vuelta de la carrera de ayer tuve las pulsaciones más altas?", "pulso"),
        ):
            with self.subTest(question):
                result, calls, fetched, provider = self.run_v4(question, model_response("fastest_lap"))
                self.assertEqual(result.status, "capability_unavailable")
                self.assertIn(word, result.answer)
                self.assertEqual((calls, fetched, provider.calls), ([], [], 0))

    def test_sensor_values_are_not_mistaken_for_rankings(self):
        for question in ("¿Qué potencia máxima tuve en la vuelta 2 de la carrera de ayer?",
                         "¿Cuál fue mi potencia máxima en la carrera de ayer?",
                         "¿Qué potencia media tuve en la vuelta más rápida de la carrera de ayer?"):
            with self.subTest(question):
                self.assertIsNone(_sensor_lap_rank(question))

    # Evaluator trace stays out of production logs.
    def test_evaluation_trace_is_not_emitted_in_production_log(self):
        result, *_ = self.run_v4("¿Cuál fue la vuelta más rápida de carrera ayer?", model_response())
        trace = result.event["evaluation_trace"]
        self.assertEqual(trace["argument_validation"], "accepted")
        self.assertEqual(trace["derived_from_question"]["sport"], "running")
        emitted = []
        original_print = ai_worker.print if hasattr(ai_worker, "print") else print
        try:
            ai_worker.print = lambda value: emitted.append(value)
            ai_worker._emit_coach_v4_event({**result.event, "job": {"text": "secret question"}})
        finally:
            if original_print is print:
                del ai_worker.print
            else:
                ai_worker.print = original_print
        self.assertNotIn("evaluation_trace", emitted[0])
        self.assertNotIn("secret question", emitted[0])


class WorkerImportTests(unittest.TestCase):
    def test_worker_imports_without_postgres_driver(self):
        """The Mac worker venv has no psycopg; importing the worker must not require it."""
        code = ("import sys; sys.modules['psycopg'] = None; "
                "import garmin_sync.ai_worker; print('ok')")
        completed = subprocess.run(
            [sys.executable, "-c", code], cwd=Path(__file__).resolve().parents[1],
            capture_output=True, text=True, timeout=60,
        )
        self.assertEqual(completed.returncode, 0, completed.stderr[-2000:])
        self.assertIn("ok", completed.stdout)


if __name__ == "__main__":
    unittest.main()
