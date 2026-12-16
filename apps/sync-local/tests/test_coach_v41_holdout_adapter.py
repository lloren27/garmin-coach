"""Independent contract tests: these examples are not reserved questions."""
import unittest
from datetime import date
from coach_v41_holdout_adapter import SyntheticProviders


def row(ref, owner='owner-a', sport='running', records=None, conflict=False):
    return {'ref': ref, 'owner': owner, 'date': '2026-01-03', 'sport': sport, 'distance_m': 1000,
            'duration_s': 250, 'average_hr_bpm': 140, 'average_power_w': None,
            'source_records': records if records is not None else [{'source': 'garmin', 'id': 'g1'}],
            'has_conflict': conflict, 'laps': [{'index': 1, 'distance_m': 1000, 'duration_s': 250, 'complete': True}]}

class AdapterTests(unittest.TestCase):
    def setUp(self):
        self.provider = SyntheticProviders({'owner':'owner-a','activities':[row('ok'), row('foreign','owner-b'),
            row('missing',records=[]), row('ambiguous',records=[{'source':'garmin','id':'g1'},{'source':'garmin','id':'g2'}]),
            row('conflict',conflict=True)]}, 'owner-a')

    def test_owner_and_exclusive_end_filter(self):
        p = self.provider.fetch_activities('job', date(2026,1,3),date(2026,1,4),'running',1)
        self.assertEqual({a['activity_ref'] for a in p['activities']},{'ok','missing','ambiguous','conflict'})
        self.assertFalse(self.provider.fetch_activities('job',date(2026,1,2),date(2026,1,3),'running',1)['activities'])

    def test_provider_rejects_foreign_or_untrusted_identities(self):
        for name in ('foreign','missing','ambiguous','conflict'):
            with self.subTest(name=name), self.assertRaises(ValueError):
                self.provider.get_splits({'activity_ref':name},timeout_seconds=1)
        self.assertEqual(self.provider.splits_calls, [])

    def test_shape_and_deadline(self):
        result = self.provider.get_splits({'activity_ref':'ok'},timeout_seconds=1)
        from garmin_sync.coach_splits import normalize_garmin_splits
        candidate = self.provider.fetch_activities('job', date(2026,1,3),date(2026,1,4),'running',1)['activities'][0]
        normalized = normalize_garmin_splits(candidate, result['summary'], result['splits'])
        self.assertEqual(len(normalized['laps']), 1)
        self.assertEqual(result['summary']['lapCount'], 1)
        self.assertEqual(result['splits']['lapDTOs'][0]['averageSpeed'], 4)
        with self.assertRaises(TimeoutError): self.provider.get_splits({'activity_ref':'ok'},timeout_seconds=0)

if __name__ == '__main__': unittest.main()
