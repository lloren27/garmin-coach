from __future__ import annotations

import io
import json
import tempfile
import unittest
from contextlib import ExitStack, redirect_stdout
from datetime import datetime, timedelta
from pathlib import Path
from unittest.mock import patch

from garmin_sync import ai_worker as worker
from tests.test_coach_v5 import context as v5_context


def _created_now() -> str:
    return (datetime.now(worker.MADRID) - timedelta(seconds=5)).isoformat()


class CoachV5WorkerTests(unittest.TestCase):
    def setUp(self) -> None:
        stack = ExitStack()
        self.addCleanup(stack.close)
        tmp = stack.enter_context(tempfile.TemporaryDirectory())
        stack.enter_context(patch.object(worker, "VOICE_DIR", Path(tmp)))
        stack.enter_context(patch.object(worker, "fetch_wattwise_context", return_value=None))
        stack.enter_context(patch.object(worker, "require_telegram_delivery_authorization"))
        stack.enter_context(patch.object(worker, "start_telegram_processing_indicator", return_value=None))
        self.out = stack.enter_context(redirect_stdout(io.StringIO()))
        self.post = stack.enter_context(patch.object(worker, "post_json"))

    def _answer(self, text: str):
        def generate(messages, **kwargs):
            return {"message": {"content": json.dumps({
                "direct_answer": text, "interpretation": "Es una sesión normal frente a tus sesiones similares.",
                "score": "", "conclusion": "Sesión correcta.", "recommendation": "Mañana rodaje suave.",
                "confidence": "media", "missing_data": []}, ensure_ascii=False)}}
        return generate

    def test_disabled_by_default_keeps_existing_route(self):
        with patch.object(worker, "COACH_V5_ENABLED", False), \
             patch.object(worker, "call_coach", return_value=worker.CoachRunResult("v3", None, "deterministic")) as v3:
            worker.process_job({"id": "j", "text": "potencia maxima ayer", "created_at": _created_now(),
                                "delivery_channel": "web"}, v5_context())
        v3.assert_called_once()
        self.assertEqual(self.post.call_args.args[1]["output_source"], "deterministic")

    def test_enabled_answers_with_v5_and_skips_v3_v4(self):
        answer = "Tu potencia máxima fue de 720 W; buena sesión y mañana rodaje suave para asimilarla."
        with patch.object(worker, "COACH_V5_ENABLED", True), \
             patch.object(worker, "ollama_generate", side_effect=self._answer(answer)), \
             patch.object(worker, "call_coach") as v3, \
             patch.object(worker, "_maybe_run_coach_v4") as v4:
            worker.process_job({"id": "j", "text": "Cual ha sido mi potencia maxima en el entreno del 2026-12-09",
                                "created_at": _created_now(), "delivery_channel": "web"},
                               v5_context())
        v3.assert_not_called()
        v4.assert_not_called()
        payload = self.post.call_args.args[1]
        self.assertEqual(payload["output_source"], "v5")
        self.assertTrue(payload["answer"].startswith(answer))
        self.assertEqual(payload["structured_output"]["engine"], "v5")

    def test_v5_failure_falls_back_to_existing_route(self):
        with patch.object(worker, "COACH_V5_ENABLED", True), \
             patch.object(worker, "ollama_generate", side_effect=TimeoutError("slow")), \
             patch.object(worker, "call_coach", return_value=worker.CoachRunResult("v3", None, "deterministic")) as v3:
            worker.process_job({"id": "j", "text": "que tal fue mi entreno de hoy", "created_at": _created_now(),
                                "delivery_channel": "web"}, v5_context())
        v3.assert_called_once()
        self.assertEqual(self.post.call_args.args[1]["output_source"], "deterministic")
        self.assertIn('"route": "fallback"', self.out.getvalue())

    def test_explicit_engine_and_change_proposals_skip_v5(self):
        with patch.object(worker, "COACH_V5_ENABLED", True), \
             patch.object(worker, "ollama_generate") as model:
            self.assertIsNone(worker._maybe_run_coach_v5(
                {"id": "a", "required_engine": "v3"}, "hoy", {}, created_at=datetime.now(worker.MADRID)))
            self.assertIsNone(worker._maybe_run_coach_v5(
                {"id": "b"}, "hoy", {"change_proposal_allowed_now": True}, created_at=datetime.now(worker.MADRID)))
            with patch.object(worker, "COACH_V4_ENABLED", True):
                self.assertIsNone(worker._maybe_run_coach_v5(
                    {"id": "c"}, "el parcial más rápido de hoy", {}, created_at=datetime.now(worker.MADRID)))
        model.assert_not_called()


if __name__ == "__main__":
    unittest.main()
