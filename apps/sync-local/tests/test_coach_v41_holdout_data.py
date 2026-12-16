"""Validate holdout data only; never invoke or expose the oracle to a coach."""
import json
import unittest
from pathlib import Path

ROOT = Path(__file__).parent / 'fixtures' / 'coach_v41_holdout_draft'

class HoldoutDataTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.context = json.loads((ROOT / 'context.json').read_text())
        cls.questions = json.loads((ROOT / 'questions.json').read_text())
        cls.oracle = json.loads((ROOT / 'oracle.json').read_text())

    def test_questions_and_oracles_are_separate_and_complete(self):
        ids = [x['id'] for x in self.questions]
        self.assertEqual(len(ids), 30)
        self.assertEqual(len(set(ids)), 30)
        self.assertEqual(set(ids), set(self.oracle['u_cases']) | set(self.oracle['p_cases']))
        self.assertNotIn('expected', json.dumps(self.context).lower())
        self.assertFalse(any('expected' in item or 'oracle' in item for item in self.questions))

    def test_synthetic_activity_lap_integrity_and_isolation(self):
        data = self.context
        for activity in data['activities']:
            self.assertTrue(activity['ref'])
            if activity['laps']:
                self.assertEqual(sum(lap['distance_m'] for lap in activity['laps']), activity['distance_m'])
                self.assertEqual(sum(lap['duration_s'] for lap in activity['laps']), activity['duration_s'])
        foreign = next(a for a in data['activities'] if a['ref'] == 'foreign')
        self.assertNotEqual(foreign['owner'], data['owner'])
        self.assertEqual(len(next(a for a in data['activities'] if a['ref'] == 'ambiguous')['source_records']), 2)
        self.assertTrue(next(a for a in data['activities'] if a['ref'] == 'conflict')['has_conflict'])

    def test_period_totals_independently(self):
        values = {}
        for start, end in [('2026-11-20','2026-12-19'), ('2026-10-21','2026-11-19')]:
            for sport in ('running','cycling'):
                selected = [a for a in self.context['activities'] if a['owner'] == 'eval-owner' and a['sport'] == sport and start <= a['date'] <= end]
                values[(start,sport)] = (sum(a['duration_s'] for a in selected), sum(a['distance_m'] for a in selected))
        self.assertEqual(values[('2026-11-20','running')], (8095,25000))
        self.assertEqual(values[('2026-11-20','cycling')], (3500,30000))
        self.assertEqual(values[('2026-10-21','running')], (3620,11000))
        self.assertEqual(values[('2026-10-21','cycling')], (6200,50000))

    def test_sleep_period_and_event_interval(self):
        days = self.context['wellness']
        self.assertEqual(sum(d['sleep_minutes'] for d in days[:7]) / 7, 420)
        self.assertEqual(sum(d['sleep_minutes'] for d in days[:28]) / 28, 442.5)
        from datetime import date
        events = self.context['events']
        self.assertEqual((date.fromisoformat(events[1]['date']) - date.fromisoformat(events[0]['date'])).days, 21)

if __name__ == '__main__':
    unittest.main()
