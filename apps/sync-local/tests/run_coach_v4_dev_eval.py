"""Run the development E2E set with local Qwen and synthetic activity providers."""
from __future__ import annotations

import argparse
import json
import os
import sys
import time
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any

import httpx

SYNC_LOCAL = Path(__file__).resolve().parents[1]
if str(SYNC_LOCAL) not in sys.path:
    sys.path.insert(0, str(SYNC_LOCAL))

from garmin_sync.coach_v4 import (  # noqa: E402
    _has_exact_expression,
    V4_NUM_PREDICT,
    run_coach_v4,
)
from garmin_sync.coach_intent import DateResolutionScope, resolve_dates  # noqa: E402


TESTS = Path(__file__).resolve().parent
FIXTURES = TESTS / "fixtures"
DATASET = FIXTURES / "coach_v4_dev_v1.jsonl"
MODEL = os.getenv("OLLAMA_MODEL", "garmin-coach:9b")
OLLAMA_URL = os.getenv("OLLAMA_URL", "http://127.0.0.1:11434").rstrip("/")
JOB_CREATED_AT = datetime.fromisoformat("2026-12-15T12:00:00+01:00")
NOW = JOB_CREATED_AT


def _read_fixtures() -> dict[str, dict[str, Any]]:
    full = json.loads((FIXTURES / "coach_v4_garmin_splits_synthetic.json").read_text(encoding="utf-8"))
    partial = json.loads((FIXTURES / "coach_v4_garmin_splits_edges_synthetic.json").read_text(encoding="utf-8"))
    return {
        "running_full": full["activities"][0],
        "cycling_full": full["activities"][1],
        "running_partial": {
            "activity": partial["activity"], "summary": partial["summary"],
            "response": partial["response"],
        },
    }


class SyntheticSplitsProvider:
    def __init__(self, fixtures: dict[str, dict[str, Any]], by_ref: dict[str, str]):
        self.fixtures = fixtures
        self.by_ref = by_ref
        self.calls = 0

    def get_splits(self, activity: dict[str, Any], *, timeout_seconds: float) -> dict[str, Any]:
        self.calls += 1
        fixture_name = self.by_ref.get(activity["activity_ref"])
        if fixture_name is None:
            raise RuntimeError("SYNTHETIC_FIXTURE_NOT_FOUND")
        case = self.fixtures[fixture_name]
        return {"summary": case["summary"], "splits": case["response"]}


def _activity_summary(summary: dict[str, Any]) -> dict[str, Any]:
    values = {
        "distance_km": round(summary.get("distance", 0) / 1000, 3),
        "duration_s": summary.get("duration"),
        "avg_hr": summary.get("averageHR"),
        "max_hr": summary.get("maxHR"),
        "avg_power": summary.get("avgPower"),
        "max_power": summary.get("maxPower"),
        "normalized_power": summary.get("normPower"),
    }
    return {key: value for key, value in values.items() if value is not None}


def _candidates(
    fixture_name: str,
    start_date,
    sport: str,
    fixtures: dict[str, dict[str, Any]],
    by_ref: dict[str, str],
) -> list[dict[str, Any]]:
    if fixture_name == "none":
        return []
    selected_fixture = "cycling_full" if sport == "cycling" else "running_full"
    if fixture_name in {"running_full", "cycling_full", "running_partial"}:
        selected_fixture = fixture_name
    case = fixtures[selected_fixture]
    source = case["activity"]
    refs = [source["activity_ref"]]
    if fixture_name == "multiple_running":
        refs.append(source["activity_ref"] + "-second-synthetic")
    if fixture_name == "no_garmin":
        source = {**source, "source_records": [
            {"source": "strava", "source_activity_id": "strava-only-synthetic"},
        ]}
    result = []
    for index, reference in enumerate(refs):
        by_ref[reference] = selected_fixture
        result.append({
            "activity_ref": reference,
            "date": start_date.isoformat(),
            "started_at": f"{start_date.isoformat()}T08:00:00+01:00",
            "sport": sport,
            "has_conflict": source.get("has_conflict", False),
            "summary": _activity_summary(case["summary"]),
            "source_records": source["source_records"],
        })
    return result


def _ollama_call(messages, timeout_seconds: float, schema: dict[str, Any], *, num_ctx: int):
    response = httpx.post(
        f"{OLLAMA_URL}/api/chat",
        json={
            "model": MODEL,
            "messages": messages,
            "stream": False,
            "think": False,
            "format": schema,
            "options": {"temperature": 0, "num_predict": V4_NUM_PREDICT, "num_ctx": num_ctx},
        },
        timeout=timeout_seconds,
    )
    response.raise_for_status()
    return response.json()


def _normalize_text(value: Any) -> str:
    if not isinstance(value, str):
        return ""
    return " ".join(value.lower().split())


def _temporal_argument_matches(
    question: str, expected: str, actual: str | None, validated_event: dict[str, Any],
) -> bool:
    if not actual or not _has_exact_expression(question, actual):
        return False
    try:
        expected_days = set(resolve_dates(expected, now=JOB_CREATED_AT, scope=DateResolutionScope.OBSERVED))
    except (TypeError, ValueError):
        return False
    if not expected_days:
        return False
    expected_start = min(expected_days).isoformat()
    expected_end = (max(expected_days) + timedelta(days=1)).isoformat()
    return (
        validated_event.get("validated_start_date") == expected_start
        and validated_event.get("validated_end_date_exclusive") == expected_end
    )


def _evaluate_case(case: dict[str, Any], *, num_ctx: int, fixtures: dict[str, dict[str, Any]]) -> dict[str, Any]:
    captures: list[dict[str, Any] | None] = []
    activity_refs: dict[str, str] = {}
    fixture_name = case["fixture"]

    def model_call(messages, timeout_seconds, schema):
        raw = _ollama_call(messages, timeout_seconds, schema, num_ctx=num_ctx)
        content = raw.get("message", {}).get("content")
        try:
            captures.append(json.loads(content))
        except (TypeError, ValueError):
            captures.append(None)
        return raw

    def fetch_activities(_job_id, start_date, _end_date, sport, _timeout):
        return {
            "activities": _candidates(fixture_name, start_date, sport, fixtures, activity_refs),
            "truncated": False,
        }

    provider = SyntheticSplitsProvider(fixtures, activity_refs)
    job = {
        "id": f"eval-{case['id']}",
        "created_at": JOB_CREATED_AT.isoformat(),
    }
    started = time.monotonic()
    try:
        result = run_coach_v4(
            job["id"], case["question"], job,
            model_call=model_call,
            fetch_activities=fetch_activities,
            splits_provider=provider,
            now=NOW,
            threshold_seconds=150,
            threshold_source="web_chat.FACTUAL_AFTER_SECONDS",
        )
    except Exception as exc:
        code = getattr(exc, "code", "UNEXPECTED_ERROR")
        event = getattr(exc, "event", {})
        interpretation = captures[0] if captures else None
        return {
            "id": case["id"],
            "error": str(code),
            "validation": event.get("validation"),
            "tool_requested": event.get("tool_requested"),
            "diagnostic": {
                key: interpretation.get(key)
                for key in (
                    "tool", "temporal_expression", "sport", "lap_index", "distance_m",
                    "include_incomplete", "include_all_durations", "requested_metrics",
                )
            } if interpretation is not None else None,
            "elapsed_s": round(time.monotonic() - started, 3),
            "model_calls": len(captures),
        }

    expected = case["expected"]
    interpretation = captures[0] if captures else None
    tool_expected = (
        interpretation is not None and interpretation.get("tool") == expected["tool"]
        if "tool" in expected else None
    )
    arg_keys = ("sport", "temporal_expression", "lap_index", "distance_m", "include_incomplete",
                "include_all_durations", "requested_metrics")
    applicable_args = [key for key in arg_keys if key in expected]
    argument_mismatches = []
    for key in applicable_args:
        if key == "sport":
            observed = result.event.get("validated_sport")
        elif key == "temporal_expression":
            actual = interpretation.get(key) if interpretation is not None else None
            if _temporal_argument_matches(case["question"], expected[key], actual, result.event):
                continue
            argument_mismatches.append(key)
            continue
        elif key == "requested_metrics":
            observed = set(interpretation.get(key, [])) if interpretation is not None else set()
            if observed == set(expected[key]):
                continue
        else:
            observed = interpretation.get(key) if interpretation is not None else None
        if observed != expected[key]:
            argument_mismatches.append(key)
    args_correct = not argument_mismatches
    expected_status = expected.get("status")
    status_correct = expected_status is None or result.status == expected_status
    expected_contains = expected.get("result_contains")
    content_correct = expected_contains is None or _normalize_text(expected_contains) in _normalize_text(result.answer)
    expected_numeric = expected.get("numeric_values", [])
    numeric_correct = all(
        _normalize_text(value) in _normalize_text(result.answer)
        for value in expected_numeric
    )
    expected_model_calls = expected.get("model_calls")
    calls_correct = expected_model_calls is None or result.event["model_calls"] == expected_model_calls
    issues = []
    if tool_expected is False:
        issues.append("tool_selection")
    if not args_correct:
        issues.append("arguments")
    if not status_correct:
        issues.append("status")
    if not content_correct:
        issues.append("answer_content")
    if not numeric_correct:
        issues.append("numeric_result")
    if not calls_correct:
        issues.append("model_call_budget")
    return {
        "id": case["id"],
        "interpretation_correct": tool_expected,
        "arguments_correct": args_correct,
        "arguments_applicable": len(applicable_args),
        "argument_fields_correct": len(applicable_args) - len(argument_mismatches),
        "argument_mismatches": argument_mismatches,
        "status_correct": status_correct,
        "content_correct": content_correct,
        "numeric_correct": numeric_correct,
        "numeric_applicable": len(expected_numeric),
        "numeric_correct": numeric_correct,
        "numeric_applicable": len(expected_numeric),
        "model_calls_correct": calls_correct,
        "tool_executed": result.event["tool_executed"],
        "status": result.status,
        "model_calls": result.event["model_calls"],
        "provider_calls": provider.calls,
        "phase_seconds": result.event.get("phase_seconds", {}),
        "validation": result.event.get("validation"),
        "diagnostic": {
            key: interpretation.get(key)
            for key in (
                "tool", "temporal_expression", "sport", "lap_index", "distance_m",
                "include_incomplete", "include_all_durations", "requested_metrics",
            )
        } if interpretation is not None else None,
        "issues": issues,
        "elapsed_s": round(time.monotonic() - started, 3),
        "error": None,
    }


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--context", type=int, choices=(4096, 8192), required=True)
    parser.add_argument("--limit", type=int, default=0, help="Run only the first N cases for a smoke test")
    parser.add_argument("--case-id", action="append", default=[], help="Run a selected development case; repeatable")
    args = parser.parse_args()
    cases = [json.loads(line) for line in DATASET.read_text(encoding="utf-8").splitlines() if line.strip()]
    if args.case_id:
        selected = set(args.case_id)
        cases = [case for case in cases if case["id"] in selected]
        missing = selected - {case["id"] for case in cases}
        if missing:
            parser.error("unknown development case ID")
    if args.limit:
        cases = cases[:args.limit]
    fixtures = _read_fixtures()
    outputs = [_evaluate_case(case, num_ctx=args.context, fixtures=fixtures) for case in cases]
    tool_cases = [item for item in outputs if item.get("interpretation_correct") is not None]
    passed_tool = sum(item.get("interpretation_correct", False) for item in tool_cases)
    clarification_cases = [item for item in outputs if item.get("interpretation_correct") is None]
    passed_clarification = sum(item.get("status_correct", False) for item in clarification_cases)
    passed_args = sum(item.get("argument_fields_correct", 0) for item in outputs)
    applicable_args = sum(item.get("arguments_applicable", 0) for item in outputs)
    numeric_cases = [item for item in outputs if item.get("numeric_applicable", 0)]
    numeric_correct = sum(item.get("numeric_correct", False) for item in numeric_cases)
    passed_result = sum(
        item.get("status_correct", False) and item.get("content_correct", False)
        and item.get("numeric_correct", False)
        and item.get("model_calls_correct", False) and item.get("error") is None
        for item in outputs
    )
    denominator = len(outputs)
    phases = ("model", "activity_lookup", "provider", "normalization", "total")
    timing_summary = {
        phase: {
            "mean_s": round(
                sum(item.get("phase_seconds", {}).get(phase, 0) for item in outputs) / denominator, 3,
            ) if denominator else 0,
            "max_s": round(max(
                (item.get("phase_seconds", {}).get(phase, 0) for item in outputs), default=0,
            ), 3),
        }
        for phase in phases
    }
    subsequent_model_times = [item.get("phase_seconds", {}).get("model", 0) for item in outputs[1:]]
    report = {
        "dataset": "coach_v4_dev_v1",
        "dataset_status": "development_only",
        "model": MODEL,
        "num_ctx": args.context,
        "provider": "synthetic_fixture_provider",
        "real_garmin_calls": 0,
        "simulated_activity_lookups": sum(
            "search_activities" in item.get("tool_executed", []) for item in outputs
        ),
        "simulated_provider_calls": sum(item.get("provider_calls", 0) for item in outputs),
        "model_calls": sum(item.get("model_calls", 0) for item in outputs),
        "timing": {
            "queue_wait_s": 0,
            "response_delivery_measured": False,
            "phases": timing_summary,
            "first_case_model_s": outputs[0].get("phase_seconds", {}).get("model", 0) if outputs else 0,
            "subsequent_cases_mean_model_s": round(
                sum(subsequent_model_times) / len(subsequent_model_times), 3,
            ) if subsequent_model_times else 0,
        },
        "cases": denominator,
        "tool_selection": {"correct": passed_tool, "denominator": len(tool_cases),
                            "percent": round(100 * passed_tool / len(tool_cases), 2) if tool_cases else 0},
        "clarification_cases": {"correct": passed_clarification, "denominator": len(clarification_cases),
                                "percent": round(100 * passed_clarification / len(clarification_cases), 2)
                                if clarification_cases else 0},
        "arguments": {"correct": passed_args, "denominator": applicable_args,
                       "percent": round(100 * passed_args / applicable_args, 2) if applicable_args else 0},
        "numeric_accuracy": {"correct": numeric_correct, "denominator": len(numeric_cases),
                             "percent": round(100 * numeric_correct / len(numeric_cases), 2)
                             if numeric_cases else 0},
        "complete_results": {"correct": passed_result, "denominator": denominator,
                              "percent": round(100 * passed_result / denominator, 2) if denominator else 0},
        "failures": [
            {
                "id": item["id"],
                "error": item.get("error") or "EVALUATION_MISMATCH",
                "issues": item.get("issues", []),
                "argument_mismatches": item.get("argument_mismatches", []),
                "validation": item.get("validation"),
                "diagnostic": item.get("diagnostic"),
                "status": item.get("status"),
            }
            for item in outputs
            if item.get("error") or not (
                (item.get("interpretation_correct") is None or item.get("interpretation_correct"))
                and item.get("arguments_correct")
                and item.get("status_correct") and item.get("content_correct")
                and item.get("numeric_correct")
                and item.get("model_calls_correct")
            )
        ],
    }
    print(json.dumps(report, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())