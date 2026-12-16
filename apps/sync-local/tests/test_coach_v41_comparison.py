"""Independent runner checks with synthetic test-only questions."""
import tempfile
import unittest
from types import SimpleNamespace
from pathlib import Path
from unittest.mock import patch
from garmin_sync import ai_worker as worker
from run_coach_v41_comparison import run_case, load_input, apply_scenario
from garmin_sync.coach_v4 import calculate_v4_budget
from datetime import datetime, timedelta

DATA = {'owner':'owner-a', 'activities':[], 'wellness':[], 'events':[], 'plans':[{'id':'p','sessions':[]}]}
CASE = {'id':'independent', 'question':'prueba independiente'}

class RunnerTests(unittest.TestCase):
    def test_v3_and_fallback_use_same_original_answer(self):
        original = worker.CoachRunResult('respuesta original', {'answer':'respuesta original'}, 'deterministic')
        failure = worker.V4Failure('TEST_TIMEOUT', {'job_id':'x', 'engine':'v4.1'})
        with patch.object(worker,'call_coach',return_value=original), patch.object(worker,'enrich_context_for_question',side_effect=lambda q,c:c), patch.object(worker,'add_week_assessment_context',side_effect=lambda q,j,c,**kw:c), patch.object(worker,'can_v3_answer_completely',return_value=False), patch.object(worker,'is_v4_eligible',return_value=True):
            v3 = run_case(CASE, DATA, v4_enabled=False)
            v4 = run_case(CASE, DATA, v4_enabled=True, inject_failure=failure)
        self.assertEqual(v3['payload']['answer'], 'respuesta original')
        self.assertEqual(v4['payload']['answer'], 'respuesta original')
        self.assertEqual(v4['events'][0]['route'], 'fallback')
        self.assertEqual(v4['events'][0]['fallback_reason'], 'TEST_TIMEOUT')
        self.assertGreaterEqual(v4['elapsed_seconds'],0)
        self.assertEqual(v4['write_attempts'],0)

    def test_v4_routing_only_after_incomplete_v3(self):
        original = worker.CoachRunResult('base', {'answer':'base'}, 'deterministic')
        outcome = SimpleNamespace(status='completed', answer='resultado adicional', event={'job_id':'x'})
        with patch.object(worker,'call_coach',return_value=original), patch.object(worker,'enrich_context_for_question',side_effect=lambda q,c:c), patch.object(worker,'add_week_assessment_context',side_effect=lambda q,j,c,**kw:c), patch.object(worker,'can_v3_answer_completely',return_value=False), patch.object(worker,'is_v4_eligible',return_value=True), patch.object(worker,'run_coach_v4',return_value=outcome) as v4:
            baseline = run_case(CASE, DATA, v4_enabled=False)
            self.assertEqual(v4.call_count,0)
            candidate = run_case(CASE, DATA, v4_enabled=True)
        self.assertEqual(v4.call_count,1)
        self.assertEqual(baseline['payload']['answer'],'base')
        self.assertEqual(candidate['payload']['answer'],'resultado adicional')
        self.assertEqual(candidate['events'][0]['route'],'v4')

    def test_deadline_exhaustion_controlled(self):
        start = datetime.fromisoformat('2026-01-03T12:00:00+01:00')
        budget = calculate_v4_budget(start, start + timedelta(seconds=149), threshold_seconds=150)
        self.assertFalse(budget.can_run)

    def test_both_modes_get_same_data_without_mutation(self):
        import copy
        data=copy.deepcopy(DATA)
        original=worker.CoachRunResult('base', {'answer':'base'}, 'deterministic')
        seen=[]
        def capture(q, ctx, **kw):
            seen.append(copy.deepcopy(ctx))
            return original
        with patch.object(worker,'call_coach',side_effect=capture), patch.object(worker,'enrich_context_for_question',side_effect=lambda q,c:c), patch.object(worker,'add_week_assessment_context',side_effect=lambda q,j,c,**kw:c), patch.object(worker,'is_v4_eligible',return_value=False):
            run_case(CASE,data,v4_enabled=False)
            run_case(CASE,data,v4_enabled=True)
        self.assertEqual(seen[0],seen[1])
        self.assertEqual(data,DATA)

    def test_load_input_does_not_open_oracle(self):
        with tempfile.TemporaryDirectory() as d:
            p=Path(d); (p/'context.json').write_text('{}'); (p/'questions.json').write_text('[]')
            (p/'oracle.json').mkdir()
            self.assertEqual(load_input(p), ({}, []))

if __name__ == '__main__': unittest.main()
