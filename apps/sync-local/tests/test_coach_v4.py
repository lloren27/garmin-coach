"""Synthetic provider and model-contract tests for the V4 router."""
import copy
import json
import unittest
from datetime import datetime, timedelta
from pathlib import Path
from types import SimpleNamespace
from zoneinfo import ZoneInfo

import httpx

from garmin_sync.coach_v4 import (
    V4Failure,
    calculate_v4_budget,
    can_v3_answer_completely,
    is_v4_eligible,
    run_coach_v4,
)


FIXTURE = Path(__file__).parent / "fixtures" / "coach_v4_garmin_splits_synthetic.json"
MADRID = ZoneInfo("Europe/Madrid")
NOW = datetime(2026, 12, 15, 12, 1, tzinfo=MADRID)
JOB = {"id": "job-synthetic", "created_at": "2026-12-15T12:00:00+01:00"}
QUESTION = "¿Cuál fue la vuelta más rápida de carrera ayer?"


def load_run():
    return json.loads(FIXTURE.read_text(encoding="utf-8"))["activities"][0]


def model_response(tool="fastest_lap", **overrides):
    value = {
        "tool": tool,
        "temporal_expression": "ayer",
        "sport": "running",
        "activity_ref": None,
        "lap_index": None,
        "distance_m": None,
        "include_incomplete": False,
        "include_all_durations": False,
        "requested_metrics": [],
    }
    value.update(overrides)
    return {"message": {"content": json.dumps(value, ensure_ascii=False)}}


class FakeProvider:
    def __init__(self, response=None, error=None):
        self.response = response or {
            "summary": load_run()["summary"],
            "splits": load_run()["response"],
        }
        self.error = error
        self.calls = 0

    def get_splits(self, activity, *, timeout_seconds):
        self.calls += 1
        self.activity = activity
        self.timeout_seconds = timeout_seconds
        if self.error:
            raise self.error
        return copy.deepcopy(self.response)


def candidate(reference="activity-run-synthetic-001"):
    case = load_run()
    return {
        "activity_ref": reference,
        "date": "2026-12-14",
        "started_at": "2026-12-14T08:00:00+01:00",
        "sport": "running",
        "has_conflict": False,
        "summary": {"distance_km": 3.0, "duration_s": 930, "avg_hr": 139, "max_hr": 158},
        "source_records": case["activity"]["source_records"],
    }


class CoachV4Tests(unittest.TestCase):
    def run_v4(self, *, question=QUESTION, response=None, activities=None, provider=None, created_at=None):
        calls = []

        def model_call(messages, timeout, schema):
            calls.append((messages, timeout, schema))
            if isinstance(response, Exception):
                raise response
            if callable(response):
                return response(len(calls), messages, timeout, schema)
            return response or model_response()

        fetched = []

        def fetch(job_id, start, end, sport, timeout):
            fetched.append((job_id, start, end, sport, timeout))
            return {"activities": activities if activities is not None else [candidate()], "truncated": False}

        provider = provider or FakeProvider()
        job = {**JOB, "created_at": created_at or JOB["created_at"]}
        result = run_coach_v4(
            job["id"], question, job, model_call=model_call, fetch_activities=fetch,
            splits_provider=provider, now=NOW, threshold_seconds=150,
        )
        return result, calls, fetched, provider

    def test_budget_uses_real_job_age_and_reserves_explicit_phases(self):
        created = NOW - timedelta(seconds=60)
        budget = calculate_v4_budget(created, NOW, threshold_seconds=150)
        self.assertEqual(budget.job_age_seconds, 60)
        self.assertEqual(budget.remaining_deadline_seconds, 90)
        self.assertEqual(budget.total_execution_seconds, 75)
        self.assertEqual(budget.inference_seconds, 45)
        fresh = calculate_v4_budget(NOW, NOW, threshold_seconds=150)
        self.assertEqual(fresh.total_execution_seconds, 135)
        self.assertEqual(fresh.inference_seconds, 45)
        late = calculate_v4_budget(NOW - timedelta(seconds=105), NOW, threshold_seconds=150)
        self.assertFalse(late.can_run)
        self.assertEqual(late.inference_seconds, 0)

    def test_runs_model_lookup_and_synthetic_provider_then_formats_python_result(self):
        result, calls, fetched, provider = self.run_v4()
        self.assertEqual(result.status, "completed")
        self.assertIn("vuelta 2", result.answer.lower())
        self.assertEqual(result.event["model_calls"], 1)
        self.assertEqual(len(fetched), 1)
        self.assertEqual(provider.calls, 1)
        self.assertEqual(result.event["tool_executed"], ["search_activities", "get_garmin_splits", "fastest_lap"])
        self.assertEqual(fetched[0][1:4], (datetime(2026, 12, 14).date(), datetime(2026, 12, 15).date(), "running"))

    def test_multiple_candidates_are_selected_only_from_authorized_refs(self):
        other = candidate("activity-run-synthetic-002")

        def responses(call_number, *_args):
            if call_number == 1:
                return model_response()
            return {"message": {"content": json.dumps({
                "activity_ref": "activity-run-synthetic-002", "needs_clarification": False,
            })}}

        result, calls, _fetched, provider = self.run_v4(
            response=responses, activities=[candidate(), other],
        )
        self.assertEqual(result.status, "completed")
        self.assertEqual(len(calls), 2)
        self.assertEqual(provider.activity["activity_ref"], "activity-run-synthetic-002")

    def test_untrusted_activity_reference_is_rejected_before_backend_lookup(self):
        # Invalid references are checked before any API or provider call.
        calls = []
        with self.assertRaises(V4Failure) as raised:
            run_coach_v4(
                JOB["id"], QUESTION, JOB,
                model_call=lambda *_args: model_response(activity_ref="arbitrary-garmin-id"),
                fetch_activities=lambda *_args: calls.append("called"),
                splits_provider=FakeProvider(), now=NOW, threshold_seconds=150,
            )
        self.assertEqual(raised.exception.code, "UNTRUSTED_ACTIVITY_REFERENCE")
        self.assertEqual(calls, [])

    def test_hallucinated_iso_date_returns_clarification_without_lookup(self):
        result, _calls, fetched, _provider = self.run_v4(
            response=model_response(temporal_expression="2026-12-14"),
        )
        self.assertEqual(result.status, "clarification")
        self.assertIn("fecha", result.answer.lower())
        self.assertEqual(fetched, [])

    def test_insufficient_budget_skips_inference_and_provider(self):
        created_at = (NOW - timedelta(seconds=105)).isoformat()
        result, calls, fetched, provider = self.run_v4(created_at=created_at)
        self.assertEqual(result.status, "skipped")
        self.assertEqual(calls, [])
        self.assertEqual(fetched, [])
        self.assertEqual(provider.calls, 0)

    def test_timeout_and_malformed_json_are_technical_fallbacks(self):
        with self.assertRaises(V4Failure) as timeout:
            self.run_v4(response=httpx.TimeoutException("private error"))
        self.assertEqual(timeout.exception.code, "MODEL_TIMEOUT")
        with self.assertRaises(V4Failure) as malformed:
            self.run_v4(response={"message": {"content": "not json"}})
        self.assertEqual(malformed.exception.code, "MODEL_JSON_INVALID")
        with self.assertRaises(V4Failure) as unavailable:
            self.run_v4(response=httpx.ConnectError("connection refused"))
        self.assertEqual(unavailable.exception.code, "MODEL_UNAVAILABLE")

    def test_unknown_tool_schema_is_rejected_without_fetch_or_provider_calls(self):
        bad_tool = model_response(tool="execute_sql")
        with self.assertRaises(V4Failure) as raised:
            self.run_v4(response=bad_tool)
        self.assertEqual(raised.exception.code, "MODEL_JSON_INVALID")

    def test_cross_activity_aggregation_and_ranking_are_not_silently_substituted(self):
        for question, status in (
            ("¿Qué distancia suman las actividades de bicicleta de ayer?", "capability_unavailable"),
            ("Tengo dos carreras ayer; ¿cuál tuvo la vuelta más rápida?", "clarification"),
        ):
            with self.subTest(question=question):
                result, calls, fetched, provider = self.run_v4(question=question)
                self.assertEqual(result.status, status)
                self.assertEqual(calls, [])
                self.assertEqual(fetched, [])
                self.assertEqual(provider.calls, 0)

    def test_missing_or_conflicted_garmin_identity_never_calls_provider(self):
        no_garmin = candidate()
        no_garmin["source_records"] = [{"source": "strava", "source_activity_id": "strava-only"}]
        result, _calls, _fetched, provider = self.run_v4(activities=[no_garmin])
        self.assertEqual(result.status, "identity_unavailable")
        self.assertEqual(provider.calls, 0)
        conflict = candidate()
        conflict["has_conflict"] = True
        result, _calls, _fetched, provider = self.run_v4(activities=[conflict])
        self.assertEqual(result.status, "identity_conflict")
        self.assertEqual(provider.calls, 0)

    def test_provider_error_has_safe_code_and_is_not_retried(self):
        provider = FakeProvider(error=RuntimeError("GARMIN_PROVIDER_DISABLED"))
        with self.assertRaises(V4Failure) as raised:
            self.run_v4(provider=provider)
        self.assertEqual(raised.exception.code, "GARMIN_PROVIDER_DISABLED")
        self.assertEqual(provider.calls, 1)
        self.assertNotIn("GARMIN_PROVIDER_DISABLED", str(raised.exception.event.get("question", "")))

    def test_v3_completion_requires_structured_metric_evidence_and_v4_scope_is_bounded(self):
        result = SimpleNamespace(
            source="deterministic",
            structured_output={
                "response_type": "information",
                "decisions": [{"action": "answer"}],
                "evidence": [{
                    "source": "garmin", "date": "2026-12-14",
                    "fact": "ACTIVITY_METRIC_VALUE: pulso máximo 158 lpm",
                }],
            },
        )
        question = "¿Cuál fue el pulso máximo de la carrera ayer?"
        self.assertTrue(can_v3_answer_completely(question, result, now=NOW))
        result.structured_output["evidence"] = []
        self.assertFalse(can_v3_answer_completely(question, result, now=NOW))
        self.assertFalse(can_v3_answer_completely(QUESTION, result, now=NOW))
        self.assertTrue(is_v4_eligible(QUESTION))
        self.assertFalse(is_v4_eligible("¿Qué plan semanal de carrera me recomiendas?"))

    def test_garmin_best_by_distance_is_separate_from_registered_laps(self):
        question = "¿Cuál es la mejor marca Garmin de 1 km corriendo ayer?"
        result, _calls, _fetched, _provider = self.run_v4(
            question=question,
            response=model_response(tool="garmin_best_by_distance", distance_m=1000),
        )
        self.assertEqual(result.status, "completed")
        self.assertIn("mejor marca por distancia", result.answer)
        self.assertIn("no corresponde necesariamente a una vuelta registrada", result.answer)

    def test_continuous_segment_is_not_inferred_from_laps(self):
        question = "¿Cuál fue el tramo continuo más rápido de carrera ayer?"
        result, calls, fetched, provider = self.run_v4(question=question)
        self.assertEqual(result.status, "capability_unavailable")
        self.assertEqual(calls, [])
        self.assertEqual(fetched, [])
        self.assertEqual(provider.calls, 0)

    def test_model_cannot_supply_a_different_distance_than_the_question(self):
        with self.assertRaises(V4Failure) as raised:
            self.run_v4(
                question="¿Cuál es la mejor marca Garmin de 1 km corriendo ayer?",
                response=model_response(tool="garmin_best_by_distance", distance_m=5000),
            )
        self.assertEqual(raised.exception.code, "DISTANCE_ARGUMENT_MISMATCH")

    def test_individual_lap_can_report_all_original_durations_separately(self):
        question = "¿Qué diferencia hay entre duration, movingDuration y elapsedDuration de la primera vuelta de carrera ayer?"
        result, _calls, _fetched, _provider = self.run_v4(
            question=question,
            response=model_response(
                tool="lap_detail", lap_index=1, include_all_durations=True,
                requested_metrics=["duration"],
            ),
        )
        self.assertEqual(result.status, "completed")
        self.assertIn("duration 310 s", result.answer)
        self.assertIn("movingDuration 300 s", result.answer)
        self.assertIn("elapsedDuration 320 s", result.answer)


if __name__ == "__main__":
    unittest.main()