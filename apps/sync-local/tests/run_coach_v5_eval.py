"""Run coach V5 on real questions against the local Ollama model. Read-only.

Usage on the Mac, from apps/sync-local with the worker's .env loaded:

    python -m tests.run_coach_v5_eval                      # live context (GET /status and /history)
    python -m tests.run_coach_v5_eval --context ctx.json   # saved context {"sync": ..., "history": [...]}
    python -m tests.run_coach_v5_eval --packets-only       # no model calls, just the analysis packets

It never completes jobs, writes to the backend or changes the plan. Each question is
answered as of its original `asked_at`, so "hoy" and "ayer" resolve as they did then.
Results go to tests/results/coach_v5_eval_<timestamp>.json and .md (git-ignored).
"""
from __future__ import annotations

import argparse
import json
import os
import sys
import time
from datetime import datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from garmin_sync.coach_v5 import (  # noqa: E402
    GarminActivityDetailsProvider,
    V5Failure,
    build_messages,
    build_packet,
    model_call_from_ollama,
    races_to_remember,
    run_coach_v5,
)

QUESTIONS = ROOT / "tests" / "fixtures" / "coach_v5_real_questions.json"
RESULTS = ROOT / "tests" / "results"


def live_context(history_limit: int = 28) -> dict:
    from garmin_sync.ai_worker import get_json

    context = {"sync": get_json("/status").get("sync") or {},
               "history": get_json(f"/history?limit={history_limit}").get("history") or []}
    try:
        context["wellness_days"] = get_json("/wellness/history?limit=60").get("wellness_days") or {}
    except Exception as exc:  # older backend without the endpoint
        print(f"Sin /wellness/history ({type(exc).__name__}); línea base solo con instantáneas.")
    return context


def add_intervals(context: dict, today) -> dict:
    """Simulate a sync with intervals.icu locally: needs the provider layer (PR 3) and INTERVALS_ICU_API_KEY."""
    from datetime import timedelta

    from garmin_sync.activity_merge import merge_by_order
    from garmin_sync.intervals_icu_provider import IntervalsIcuProvider
    from garmin_sync.provider_registry import activity_order, load_order, wellness_order, wellness_policy
    from garmin_sync.wellness_resolver import resolve_wellness

    provider = IntervalsIcuProvider(os.environ.get("INTERVALS_ICU_API_KEY", ""))
    if not provider.enabled:
        raise SystemExit("Falta INTERVALS_ICU_API_KEY")
    activities, status = provider.fetch_activities(today - timedelta(days=120), today)
    days = [today - timedelta(days=offset) for offset in range(60, -1, -1)]
    wellness, wellness_status = provider.fetch_wellness(days)
    print(f"intervals.icu: {len(activities)} actividades ({status.get('status')}), "
          f"{len(wellness)} días de bienestar ({wellness_status.get('status')})")
    payload = context.setdefault("sync", {}).setdefault("payload", {})
    summary = payload.setdefault("summary", {})
    batches: dict = {}
    for item in summary.get("activities") or []:
        batches.setdefault(item.get("source") or "garmin", []).append(item)
    batches["intervals"] = activities
    summary["activities"] = merge_by_order(batches, activity_order())
    policy = wellness_policy(wellness_order(), load_order())
    daily = dict(context.get("wellness_days") or {})
    for day_text, values in wellness.items():
        resolved = resolve_wellness({}, {}, day_text, others={"intervals": values}, policy=policy)
        previous = daily.get(day_text) or {}
        previous = previous.get("effective", previous) if isinstance(previous, dict) else {}
        daily[day_text] = {**resolved, **{k: v for k, v in previous.items() if k not in resolved}}
    context["wellness_days"] = daily
    current = (payload.get("wellness") or {}).get("effective")
    today_text = today.isoformat()
    if isinstance(current, dict) and today_text in wellness:
        for key in ("atl", "ctl", "tsb"):
            if key in daily[today_text]:
                current[key] = daily[today_text][key]
    return context


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--context", type=Path)
    parser.add_argument("--questions", type=Path, default=QUESTIONS)
    parser.add_argument("--only", help="Run only the question with this id")
    parser.add_argument("--packets-only", action="store_true")
    parser.add_argument("--intervals", action="store_true",
                        help="Añade actividades y bienestar de intervals.icu (necesita la rama de proveedores)")
    parser.add_argument("--history-limit", type=int, default=28, help="History snapshots to fetch (use 120 for 90-day questions)")
    parser.add_argument("--budget", type=float, default=float(os.getenv("COACH_V5_BUDGET_SECONDS", "100")))
    args = parser.parse_args()

    context = json.loads(args.context.read_text()) if args.context else live_context(args.history_limit)
    if args.intervals:
        context = add_intervals(context, datetime.now().date())
    questions = json.loads(args.questions.read_text(encoding="utf-8"))
    if args.only:
        questions = [q for q in questions if q["id"] == args.only]
    provider = GarminActivityDetailsProvider()
    provider = provider if provider.enabled else None

    from garmin_sync.ai_worker import COACH_V5_NUM_CTX, COACH_V5_NUM_PREDICT, OLLAMA_MODEL, ollama_generate

    model_call = model_call_from_ollama(ollama_generate, num_ctx=COACH_V5_NUM_CTX, num_predict=COACH_V5_NUM_PREDICT)
    results = []
    remembered: list[dict] = []  # races named in earlier questions, as the worker keeps them between jobs
    for item in questions:
        asked_at = datetime.fromisoformat(item["asked_at"])
        started = time.monotonic()
        record = {"id": item["id"], "question": item["question"], "expect": item.get("expect")}
        try:
            if args.packets_only:
                packet = build_packet(item["question"], context, now=asked_at, power_provider=provider)
                record["packet"] = packet
                record["prompt_chars"] = sum(len(m["content"]) for m in build_messages(item["question"], packet))
            else:
                result = run_coach_v5(item["question"], {**context, "saved_races": remembered}, now=asked_at,
                                      model_call=model_call, power_provider=provider, budget_seconds=args.budget)
                for race in races_to_remember(result.structured_output.get("packet") or {}):
                    if all(r["date"] != race["date"] for r in remembered):
                        remembered.append(race)
                record.update(status="answered", answer=result.answer,
                              confidence=result.structured_output.get("confidence"),
                              missing_data=result.structured_output.get("missing_data"), event=result.event,
                              packet=result.structured_output.get("packet"))
        except V5Failure as exc:
            record.update(status="fallback", reason=exc.code, event=exc.event)
        record["seconds"] = round(time.monotonic() - started, 1)
        results.append(record)
        print(f"[{record.get('status', 'packet')}] {item['id']} {record['seconds']} s", flush=True)

    RESULTS.mkdir(exist_ok=True)
    stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
    json_path = RESULTS / f"coach_v5_eval_{stamp}.json"
    json_path.write_text(json.dumps({"model": OLLAMA_MODEL, "results": results}, ensure_ascii=False, indent=1,
                                    default=str), encoding="utf-8")
    lines = [f"# Coach V5 eval {stamp} ({OLLAMA_MODEL})", ""]
    for record in results:
        lines += [f"## {record['id']} ({record.get('status', 'packet')}, {record['seconds']} s)", "",
                  f"**Pregunta:** {record['question']}", "", f"**Esperado:** {record.get('expect')}", ""]
        if record.get("answer"):
            lines += [f"**Respuesta (confianza {record.get('confidence')}):**", "", record["answer"], ""]
        if record.get("reason"):
            lines += [f"**Fallback:** {record['reason']} {record.get('event', {}).get('ungrounded', '')}", ""]
    md_path = json_path.with_suffix(".md")
    md_path.write_text("\n".join(lines), encoding="utf-8")
    print(f"Resultados: {md_path}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
