import base64
import os
import unittest
from datetime import date
from unittest.mock import patch

import psycopg
from fastapi.testclient import TestClient
from psycopg.types.json import Jsonb

from app import intervals_workouts, main, store
from tests import test_training_plan_activity_migration as migration_fixture

TODAY = date(2026, 12, 2)


@unittest.skipUnless(os.getenv('STAGE2A_TEST_DATABASE_URL'), 'requires disposable PostgreSQL')
class IntervalsWorkoutsTests(unittest.TestCase):
    setUp = migration_fixture.TrainingPlanActivityMigrationTests.setUp
    drop_schema = migration_fixture.TrainingPlanActivityMigrationTests.drop_schema
    run_migration = migration_fixture.TrainingPlanActivityMigrationTests.run_migration
    add_plan = migration_fixture.TrainingPlanActivityMigrationTests.add_plan

    def prepare(self):
        self.add_plan('p')
        self.add_plan('old')
        self.run_migration()
        with psycopg.connect(self.database_url) as conn:
            conn.execute("UPDATE training_plans SET status='active' WHERE id='p'")
        self.enterContext(patch.object(store, 'DATABASE_URL', self.database_url))

    def add(self, session_id, day, plan='p', sport='cycling', kind='easy', status='planned', **doc):
        document = {'title': 'Rodaje suave', 'description': 'Zona 1–2.', 'duration_min': 90, 'estimated_load': 58, **doc}
        with psycopg.connect(self.database_url) as conn:
            conn.execute("""INSERT INTO planned_sessions (id, training_plan_id, owner_id, session_date, sequence, sport,
                session_type, status, optional, document) VALUES (%s, %s, 'owner-a', %s,
                (SELECT count(*) FROM planned_sessions WHERE training_plan_id=%s AND session_date=%s), %s, %s, %s, false, %s)""",
                         (session_id, plan, day, plan, day, sport, kind, status, Jsonb(document)))

    def test_pending_upserts_new_and_changed_and_deletes_stale(self):
        self.prepare()
        self.add('bike', '2026-12-03')
        self.add('indoor', '2026-12-04', environment='indoor', outdoor_duration_min=90)
        self.add('run', '2026-12-03', sport='running')
        self.add('race', '2026-12-05', kind='race')
        self.add('far', '2026-12-30')
        self.add('past', '2026-12-01', intervals_event_id='5')
        self.add('skipped', '2026-12-06', status='skipped', intervals_event_id='6')
        self.add('done', '2026-12-02', status='completed_as_planned', intervals_event_id='7')
        self.add('moved', '2026-12-07', plan='old', intervals_event_id='8')
        result = intervals_workouts.pending('owner-a', TODAY)
        self.assertEqual([i['session_id'] for i in result['upsert']], ['bike', 'indoor'])
        self.assertEqual(sorted((i['session_id'], i['event_id']) for i in result['delete']), [('moved', '8'), ('skipped', '6')])
        bike, indoor = (i['event'] for i in result['upsert'])
        self.assertEqual((bike['type'], indoor['type']), ('Ride', 'VirtualRide'))
        self.assertEqual(bike['external_id'], 'trainer-session-bike')
        self.assertEqual(bike['start_date_local'], '2026-12-03T00:00:00')
        self.assertIn(b'<workout_file>', base64.b64decode(bike['file_contents_base64']))
        self.assertIn('Equivale a 72 min en rodillo', bike['description'])
        self.assertIn('Equivale a 90 min en exterior', indoor['description'])

        saved = intervals_workouts.record('owner-a', [{'session_id': i['session_id'], 'event_id': 100 + n, 'hash': i['hash']}
                                                      for n, i in enumerate(result['upsert'])], ['moved', 'skipped'])
        self.assertEqual(saved, {'saved': 2, 'removed': 2})
        self.assertEqual(intervals_workouts.pending('owner-a', TODAY), {'upsert': [], 'delete': []})

        with psycopg.connect(self.database_url) as conn:  # switching to the trainer changes the workout
            conn.execute("UPDATE planned_sessions SET document = document || '{\"environment\": \"indoor\", \"duration_min\": 72}' WHERE id='bike'")
        again = intervals_workouts.pending('owner-a', TODAY)
        self.assertEqual([(i['session_id'], i['event']['type']) for i in again['upsert']], [('bike', 'VirtualRide')])
        self.assertEqual(intervals_workouts.record('owner-a', [{'session_id': 'x', 'event_id': None, 'hash': 'h'}], [None]),
                         {'saved': 0, 'removed': 0})

    def test_sync_endpoints_need_the_secret(self):
        self.prepare()
        self.add('bike', '2026-12-03')
        settings = main.settings.__class__(**{**main.settings.__dict__, 'sync_secret': 'secret', 'web_sync_owner_id': 'owner-a'})
        self.enterContext(patch.object(main, 'settings', settings))
        client = TestClient(main.app)
        self.addCleanup(client.close)
        self.assertEqual(client.get('/training-plan/intervals-workouts').status_code, 401)
        with patch.object(intervals_workouts, 'pending', wraps=intervals_workouts.pending) as pending:
            body = client.get('/training-plan/intervals-workouts', headers={'X-Sync-Secret': 'secret'}).json()
        self.assertEqual(pending.call_args.args[0], 'owner-a')
        self.assertEqual(set(body), {'upsert', 'delete'})
        self.assertEqual(client.post('/training-plan/intervals-workouts', headers={'X-Sync-Secret': 'secret'},
                                     json={'pushed': 'x', 'deleted': []}).status_code, 422)
        self.assertEqual(client.post('/training-plan/intervals-workouts', headers={'X-Sync-Secret': 'secret'},
                                     json={'pushed': [{'session_id': 'bike', 'event_id': '9', 'hash': 'h'}], 'deleted': []}).json(),
                         {'saved': 1, 'removed': 0})


if __name__ == '__main__':
    unittest.main()
