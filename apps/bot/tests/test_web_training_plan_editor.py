import os
import unittest
import uuid
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from threading import Barrier
from unittest.mock import patch

import psycopg
from fastapi.testclient import TestClient
from psycopg.types.json import Jsonb

from app import config, main, store, web_auth, web_training_plan_editor as editor
from tests import test_training_plan_activity_migration as migration_fixture


@unittest.skipUnless(os.getenv('STAGE2A_TEST_DATABASE_URL'), 'requires disposable PostgreSQL')
class EditorTests(unittest.TestCase):
    setUp = migration_fixture.TrainingPlanActivityMigrationTests.setUp
    drop_schema = migration_fixture.TrainingPlanActivityMigrationTests.drop_schema
    run_migration = migration_fixture.TrainingPlanActivityMigrationTests.run_migration
    add_plan = migration_fixture.TrainingPlanActivityMigrationTests.add_plan
    add_session = migration_fixture.TrainingPlanActivityMigrationTests.add_session
    add_activity = migration_fixture.TrainingPlanActivityMigrationTests.add_activity
    fetchall = migration_fixture.TrainingPlanActivityMigrationTests.fetchall

    def prepare(self):
        self.add_plan('p')
        self.add_session('s', 'p')
        self.activity = uuid.uuid4()
        self.add_activity(self.activity)
        self.run_migration()
        self.enterContext(patch.object(store, 'DATABASE_URL', self.database_url))

    def mutate(self, rev, action, value, plan='p', session='s'):
        with patch.object(config, 'settings', replace(
            config.settings,
            training_plan_activity_links_enabled=True,
            training_plan_activity_writes_enabled=True,
        )):
            return editor.mutate('owner-a', 'account-a', plan, session, rev, action, value)

    def counts(self):
        with psycopg.connect(self.database_url) as conn:
            return (conn.execute("SELECT revision FROM training_plans WHERE id='p'").fetchone()[0],
                    conn.execute('SELECT count(*) FROM training_plan_revisions').fetchone()[0],
                    conn.execute('SELECT count(*) FROM training_plan_activity_audit').fetchone()[0],
                    conn.execute('SELECT count(*) FROM planned_session_activities').fetchone()[0])

    def test_link_result_reopen_unlink_and_noops(self):
        self.prepare()
        self.assertEqual(self.mutate(1, 'linked', str(self.activity)), {'revision': 2})
        self.assertEqual(self.fetchall("SELECT status FROM planned_sessions WHERE id='s'")[0][0], 'planned')
        self.assertEqual(self.mutate(2, 'result_changed', 'completed_as_planned'), {'revision': 3})
        before = self.counts()
        with self.assertRaises(editor.Conflict): self.mutate(3, 'unlinked', str(self.activity))
        with self.assertRaises(editor.Invalid): self.mutate(3, 'result_changed', 'skipped')
        self.assertEqual(self.mutate(3, 'result_changed', 'completed_as_planned'), {'revision': 3})
        with self.assertRaises(editor.Conflict): self.mutate(2, 'result_changed', 'planned')
        self.assertEqual(self.counts(), before)
        self.mutate(3, 'result_changed', 'planned')
        self.mutate(4, 'unlinked', str(self.activity))
        self.mutate(5, 'result_changed', 'skipped')
        self.assertEqual(self.counts(), (6, 5, 5, 0))
        self.assertEqual([x[0] for x in self.fetchall('SELECT revision FROM training_plan_revisions ORDER BY revision')], [1, 2, 3, 4, 5])

    def test_transition_matrix(self):
        self.prepare()
        with self.assertRaises(editor.Invalid): self.mutate(1, 'result_changed', 'completed_as_planned')
        self.mutate(1, 'result_changed', 'partially_completed')
        self.mutate(2, 'result_changed', 'manually_completed')
        with self.assertRaises(editor.Invalid): self.mutate(3, 'result_changed', 'skipped')
        self.mutate(3, 'result_changed', 'planned')
        self.mutate(4, 'linked', str(self.activity))
        self.mutate(5, 'result_changed', 'completed_as_planned')
        self.mutate(6, 'result_changed', 'partially_completed')
        self.mutate(7, 'result_changed', 'completed_as_planned')
        self.assertEqual(self.counts(), (8, 7, 7, 1))

    def test_audit_failure_rolls_back_everything(self):
        self.prepare()
        with psycopg.connect(self.database_url) as conn:
            conn.execute("CREATE FUNCTION reject_audit() RETURNS trigger LANGUAGE plpgsql AS $$ BEGIN RAISE EXCEPTION 'failure'; END $$")
            conn.execute('CREATE TRIGGER reject_audit BEFORE INSERT ON training_plan_activity_audit FOR EACH ROW EXECUTE FUNCTION reject_audit()')
        with self.assertRaises(psycopg.Error): self.mutate(1, 'linked', str(self.activity))
        self.assertEqual(self.counts(), (1, 0, 0, 0))

    def test_competing_same_plan_writes_have_one_winner(self):
        self.prepare()
        other = uuid.uuid4()
        self.add_activity(other)
        barrier = Barrier(2)
        def run(value):
            barrier.wait()
            try:
                self.mutate(1, 'linked', str(value))
                return 'ok'
            except editor.Conflict:
                return 'conflict'
        with ThreadPoolExecutor(max_workers=2) as pool:
            self.assertCountEqual(list(pool.map(run, [self.activity, other])), ['ok', 'conflict'])
        self.assertEqual(self.counts(), (2, 1, 1, 1))

    def test_competing_across_plans_unique_activity(self):
        self.prepare()
        self.add_plan('q')
        self.add_session('t', 'q')
        barrier = Barrier(2)
        def run(pair):
            barrier.wait()
            try:
                self.mutate(1, 'linked', str(self.activity), *pair)
                return 'ok'
            except editor.Conflict:
                return 'conflict'
        with ThreadPoolExecutor(max_workers=2) as pool:
            self.assertCountEqual(list(pool.map(run, [('p', 's'), ('q', 't')])), ['ok', 'conflict'])
        self.assertEqual(self.fetchall('SELECT count(*) FROM training_plan_activity_audit')[0][0], 1)
        self.assertEqual(self.fetchall('SELECT sum(revision) FROM training_plans')[0][0], 3)

    def test_owner_and_sport_rejections_do_not_mutate(self):
        self.prepare()
        foreign = uuid.uuid4()
        wrong_sport = uuid.uuid4()
        self.add_activity(foreign, owner_id='owner-b')
        self.add_activity(wrong_sport, sport='cycling')
        with self.assertRaises(editor.NotFound): self.mutate(1, 'linked', str(foreign))
        with self.assertRaises(editor.Conflict): self.mutate(1, 'linked', str(wrong_sport))
        with self.assertRaises(editor.NotFound): editor.detail('owner-b', 'p')
        self.assertEqual(self.counts(), (1, 0, 0, 0))

    def test_active_plan_context_exposes_links_only_when_enabled(self):
        self.prepare()
        with psycopg.connect(self.database_url) as conn:
            conn.execute("UPDATE training_plans SET status='active' WHERE id='p'")
        self.mutate(1, 'linked', str(self.activity))
        with patch.object(config, 'settings', replace(config.settings, training_plan_activity_links_enabled=True)):
            session = store.load_active_training_plan_postgres('owner-a', read_only=True)['sessions'][0]
            self.assertEqual(session['activity_ids'], [str(self.activity)])
            self.assertEqual(session['status'], 'planned')
        with patch.object(config, 'settings', replace(config.settings, training_plan_activity_links_enabled=False)):
            self.assertNotIn('activity_ids', store.load_active_training_plan_postgres('owner-a', read_only=True)['sessions'][0])

    def test_historical_context_reconstructs_links_and_result_at_job_time(self):
        from datetime import datetime, timezone
        self.prepare()
        self.mutate(1, 'linked', str(self.activity))
        self.mutate(2, 'result_changed', 'completed_as_planned')
        self.mutate(3, 'result_changed', 'planned')
        self.mutate(4, 'unlinked', str(self.activity))
        with psycopg.connect(self.database_url) as conn:
            conn.execute("UPDATE training_plan_activity_audit SET created_at='2026-12-01 00:00+00'::timestamptz + ((details->>'revision')::int * interval '1 hour')")
            with patch.object(config, 'settings', replace(config.settings, training_plan_activity_links_enabled=True)):
                session = {'id': 's', 'status': 'planned'}
                store._attach_session_activity_ids(conn, 'owner-a', [session], as_of=datetime(2026, 12, 1, 2, 30, tzinfo=timezone.utc))
                self.assertEqual(session['activity_ids'], [str(self.activity)])
                self.assertEqual(session['status'], 'planned')
                session = {'id': 's', 'status': 'planned'}
                store._attach_session_activity_ids(conn, 'owner-a', [session], as_of=datetime(2026, 12, 1, 3, 30, tzinfo=timezone.utc))
                self.assertEqual(session['status'], 'completed_as_planned')
                self.assertEqual(session['activity_ids'], [str(self.activity)])

    def test_suggestions_use_madrid_date_at_window_boundary(self):
        self.prepare()
        with psycopg.connect(self.database_url) as conn:
            conn.execute("UPDATE activities SET activity_date='2026-12-10', started_at_utc='2026-12-09 23:30:00+00' WHERE id=%s", (self.activity,))
        self.assertEqual(editor.suggestions('owner-a', 'p', 's')['activities'], [])
        with psycopg.connect(self.database_url) as conn:
            conn.execute("UPDATE activities SET activity_date='2026-12-09', started_at_utc='2026-12-09 22:30:00+00' WHERE id=%s", (self.activity,))
        self.assertEqual(editor.suggestions('owner-a', 'p', 's')['activities'][0]['date'], '2026-12-09')

    def test_suggestions_and_linked_activities_use_safe_projection(self):
        self.prepare()
        with psycopg.connect(self.database_url) as conn:
            conn.execute(
                "UPDATE activities SET activity_date='2026-12-02', started_at_utc='2026-12-01 23:30:00+00', "
                "document=%s WHERE id=%s",
                (Jsonb({'duration_s': 5400, 'km': 12.345, 'private': 'not projected'}), self.activity),
            )
            conn.execute(
                "INSERT INTO activity_conflicts(id, owner_id, fingerprint, activity_ids, source_records) "
                "VALUES (%s, 'owner-a', 'conflict-a', %s, '{}'::jsonb)",
                (str(uuid.uuid4()), [self.activity]),
            )

        suggested = editor.suggestions('owner-a', 'p', 's')['activities'][0]
        self.assertEqual(suggested, {
            'id': str(self.activity), 'date': '2026-12-02', 'started_at': '2026-12-01T23:30:00+00:00',
            'sport': 'running', 'duration_minutes': 90, 'distance_km': 12.35, 'has_conflict': True,
        })
        self.assertNotIn('private', suggested)

        self.mutate(1, 'linked', str(self.activity))
        linked = editor.detail('owner-a', 'p')['plan']['sessions'][0]['activities'][0]
        self.assertEqual(linked, suggested)

    def test_mutation_service_rejects_writes_when_write_flag_is_off(self):
        self.prepare()
        with patch.object(config, 'settings', replace(
            config.settings,
            training_plan_activity_links_enabled=True,
            training_plan_activity_writes_enabled=False,
        )):
            with self.assertRaises(editor.WritesDisabled):
                editor.mutate('owner-a', 'account-a', 'p', 's', 1, 'linked', str(self.activity))
        self.assertEqual(self.counts(), (1, 0, 0, 0))

    def test_new_plan_preserves_previous_snapshot_and_rolls_back_on_insert_failure(self):
        self.prepare()
        with psycopg.connect(self.database_url) as conn:
            conn.execute("UPDATE training_plans SET status='active' WHERE id='p'")
        self.enterContext(patch.object(config, 'settings', replace(config.settings, training_plan_activity_links_enabled=True)))
        with self.assertRaises(psycopg.Error):
            store.save_training_plan({'start_date': 'invalid', 'end_date': '2026-12-10', 'sessions': []}, 'owner-a')
        self.assertEqual(self.fetchall("SELECT status, revision FROM training_plans WHERE id='p'"), [('active', 1)])
        self.assertEqual(self.counts(), (1, 0, 0, 0))
        store.save_training_plan({'start_date': '2026-12-03', 'end_date': '2026-12-10', 'sessions': []}, 'owner-a')
        self.assertEqual(self.fetchall("SELECT status, revision FROM training_plans WHERE id='p'"), [('superseded', 2)])
        self.assertEqual(self.fetchall("SELECT snapshot->'plan'->>'status' FROM training_plan_revisions WHERE plan_id='p'"), [('active',)])

    def test_new_plan_fails_closed_without_revision_store(self):
        self.add_plan('p')
        with psycopg.connect(self.database_url) as conn:
            conn.execute("UPDATE training_plans SET status='active' WHERE id='p'")
        self.enterContext(patch.object(store, 'DATABASE_URL', self.database_url))
        self.enterContext(patch.object(config, 'settings', replace(config.settings, training_plan_activity_links_enabled=True)))
        with self.assertRaises(psycopg.Error):
            store.save_training_plan({'start_date': '2026-12-03', 'end_date': '2026-12-10', 'sessions': []}, 'owner-a')
        self.assertEqual(self.fetchall("SELECT status, revision FROM training_plans WHERE id='p'"), [('active', 1)])

    def add_bike_session(self, session_id='bike', status='planned'):
        with psycopg.connect(self.database_url) as conn:
            conn.execute("""INSERT INTO planned_sessions (id, training_plan_id, owner_id, session_date, sequence, sport,
                session_type, status, optional, document) VALUES (%s, 'p', 'owner-a', '2026-12-03', 0, 'cycling',
                'easy', %s, false, %s)""", (session_id, status, Jsonb({'title': 'Rodaje suave', 'description': 'Zona 1–2.',
                                                                       'duration_min': 90, 'estimated_load': 58})))
            if conn.execute("SELECT to_regclass('planned_session_components')").fetchone()[0] is not None:
                conn.execute("INSERT INTO planned_session_components(owner_id,session_id,position,sport) VALUES ('owner-a',%s,0,'cycling')", (session_id,))

    def test_indoor_outdoor_choice_and_workout_files(self):
        self.prepare()
        self.add_bike_session()
        with psycopg.connect(self.database_url) as conn:
            conn.execute("UPDATE training_plans SET status='active' WHERE id='p'")
        self.enterContext(patch.object(main, 'settings', replace(main.settings, web_enabled=True, web_public_origin='https://coach.test', web_sync_owner_id='owner-a', training_plan_activity_links_enabled=True, training_plan_activity_writes_enabled=False)))
        self.enterContext(patch.object(config, 'settings', replace(config.settings, training_plan_activity_links_enabled=True, training_plan_activity_writes_enabled=False)))
        self.enterContext(patch.object(web_auth, 'DATABASE_URL', self.database_url))
        account = {'account_id': 'a', 'owner_id': 'owner-a', 'csrf_token': 'token'}
        read = self.enterContext(patch.object(web_auth, 'read_web_session', return_value=account))
        client = TestClient(main.app, base_url='https://coach.test')
        self.addCleanup(client.close)
        headers = {'origin': 'https://coach.test', 'x-csrf-token': 'token'}
        base = '/api/web/training-plan/p/sessions/bike'
        bike = next(s for s in client.get('/api/web/training-plan/p').json()['plan']['sessions'] if s['id'] == 'bike')
        self.assertEqual(bike['workout']['environment'], 'outdoor')
        self.assertEqual(bike['workout']['variants']['indoor']['duration_min'], 72)
        running = next(s for s in client.get('/api/web/training-plan/p').json()['plan']['sessions'] if s['id'] == 's')
        self.assertNotIn('workout', running)

        self.assertEqual(client.patch(base + '/environment', json={'expected_revision': 1, 'environment': 'indoor'}).status_code, 403)
        self.assertEqual(client.patch(base + '/environment', headers=headers, json={'expected_revision': 1, 'environment': 'zwift'}).status_code, 422)
        self.assertEqual(client.patch(base + '/environment', headers=headers, json={'expected_revision': 1, 'environment': 'indoor', 'x': 1}).status_code, 422)
        self.assertEqual(client.patch('/api/web/training-plan/p/sessions/s/environment', headers=headers, json={'expected_revision': 1, 'environment': 'indoor'}).status_code, 422)
        self.assertEqual(client.patch(base + '/environment', headers=headers, json={'expected_revision': 1, 'environment': 'outdoor'}).json(), {'revision': 1})
        changed = client.patch(base + '/environment', headers=headers, json={'expected_revision': 1, 'environment': 'indoor'})
        self.assertEqual(changed.json(), {'revision': 2, 'environment': 'indoor', 'duration_min': 72})
        self.assertEqual(client.patch(base + '/environment', headers=headers, json={'expected_revision': 1, 'environment': 'outdoor'}).status_code, 409)
        doc = self.fetchall("SELECT document FROM planned_sessions WHERE id='bike'")[0][0]
        self.assertEqual((doc['environment'], doc['duration_min'], doc['outdoor_duration_min'], doc['estimated_load']), ('indoor', 72, 90, 58))
        self.assertEqual(self.fetchall("SELECT count(*) FROM training_plan_revisions")[0][0], 1)
        bike = next(s for s in client.get('/api/web/training-plan/p').json()['plan']['sessions'] if s['id'] == 'bike')
        self.assertEqual((bike['duration_min'], bike['workout']['total_s']), (72, 72 * 60))

        zwo = client.get(base + '/workout.zwo')
        self.assertEqual(zwo.status_code, 200)
        self.assertIn('attachment; filename="2026-12-03-rodaje-suave.zwo"', zwo.headers['content-disposition'])
        self.assertIn(b'Rodaje suave (rodillo)', zwo.content)
        self.assertIn(b'Rodaje suave (exterior)', client.get(base + '/workout.zwo?environment=outdoor').content)
        self.assertEqual(client.get(base + '/workout.fit').content[8:12], b'.FIT')
        self.assertIn(b'MINUTES PERCENT', client.get(base + '/workout.mrc').content)
        self.assertEqual(client.get(base + '/workout.gpx').status_code, 422)
        self.assertEqual(client.get(base + '/workout.zwo?environment=zwift').status_code, 422)
        self.assertEqual(client.get('/api/web/training-plan/p/sessions/s/workout.zwo').status_code, 422)
        self.assertEqual(client.get('/api/web/training-plan/p/sessions/nope/workout.zwo').status_code, 404)
        self.assertEqual(client.patch(base + '/environment', headers=headers, json={'expected_revision': 2, 'environment': 'outdoor'}).json()['duration_min'], 90)
        read.return_value = {'account_id': 'b', 'owner_id': 'owner-b', 'csrf_token': 'token'}
        self.assertEqual(client.get(base + '/workout.zwo').status_code, 404)

    def test_indoor_ride_links_to_outdoor_planned_session(self):
        self.prepare()
        self.add_bike_session()
        indoor = uuid.uuid4()
        self.add_activity(indoor, sport='virtual_ride')
        self.assertEqual(self.mutate(1, 'linked', str(indoor), session='bike'), {'revision': 2})

    def test_api_security_capability_and_contracts(self):
        self.prepare()
        with psycopg.connect(self.database_url) as conn:
            conn.execute("UPDATE training_plans SET status='active' WHERE id='p'")
        self.enterContext(patch.object(main, 'settings', replace(main.settings, web_enabled=True, web_public_origin='https://coach.test', web_sync_owner_id='owner-a', training_plan_activity_links_enabled=True, training_plan_activity_writes_enabled=True)))
        self.enterContext(patch.object(config, 'settings', replace(config.settings, training_plan_activity_links_enabled=True, training_plan_activity_writes_enabled=True)))
        self.enterContext(patch.object(web_auth, 'DATABASE_URL', self.database_url))
        account = {'account_id': 'a', 'owner_id': 'owner-a', 'csrf_token': 'token'}
        read = self.enterContext(patch.object(web_auth, 'read_web_session', return_value=account))
        client = TestClient(main.app, base_url='https://coach.test')
        self.addCleanup(client.close)
        headers = {'origin': 'https://coach.test', 'x-csrf-token': 'token'}
        base = '/api/web/training-plan/p/sessions/s'
        self.assertTrue(client.get('/api/web/training-plan').json()['capabilities']['activity_links'])
        self.assertEqual(client.get('/api/web/training-plan/history').json()['plans'][0]['id'], 'p')
        self.assertEqual(client.get('/api/web/training-plan/p').status_code, 200)
        self.assertEqual(len(client.get(base + '/activity-suggestions').json()['activities']), 1)
        self.assertEqual(client.post(base + '/activities', json={'expected_revision': 1, 'activity_id': str(self.activity)}).status_code, 403)
        self.assertEqual(client.post(base + '/activities', headers={'origin': 'https://evil.test', 'x-csrf-token': 'token'}, json={'expected_revision': 1, 'activity_id': str(self.activity)}).status_code, 403)
        self.assertEqual(client.post(base + '/activities', headers=headers, json={'expected_revision': 1, 'activity_id': str(self.activity), 'owner_id': 'owner-a'}).status_code, 422)
        response = client.post(base + '/activities', headers=headers, json={'expected_revision': 1, 'activity_id': str(self.activity)})
        self.assertEqual(response.json(), {'revision': 2})
        self.assertEqual(client.patch(base + '/result', headers=headers, json={'expected_revision': 1, 'status': 'planned'}).status_code, 409)
        self.assertEqual(client.patch(base + '/result', headers=headers, json={'expected_revision': 2, 'status': []}).status_code, 422)
        self.assertEqual(client.get('/api/web/training-plan/p').json()['plan']['sessions'][0]['activities'][0]['id'], str(self.activity))
        self.assertEqual(client.patch(base + '/result', headers=headers, json={'expected_revision': 2, 'status': 'completed_as_planned'}).json(), {'revision': 3})
        self.assertEqual(client.request('DELETE', base + '/activities/' + str(self.activity), headers=headers, json={'expected_revision': 3}).status_code, 409)
        self.assertEqual(client.patch(base + '/result', headers=headers, json={'expected_revision': 3, 'status': 'planned'}).json(), {'revision': 4})
        self.assertEqual(client.request('DELETE', base + '/activities/' + str(self.activity), headers=headers, json={'expected_revision': 4}).json(), {'revision': 5})

        suggested = uuid.uuid4()
        self.add_activity(suggested)
        self.assertEqual(self.mutate(5, 'linked', str(self.activity)), {'revision': 6})
        disabled_main_settings = replace(main.settings, training_plan_activity_writes_enabled=False)
        disabled_config_settings = replace(config.settings, training_plan_activity_writes_enabled=False)
        with patch.object(main, 'settings', disabled_main_settings), patch.object(config, 'settings', disabled_config_settings):
            plan_response = client.get('/api/web/training-plan')
            self.assertTrue(plan_response.json()['capabilities']['activity_links'])
            self.assertFalse(plan_response.json()['capabilities']['activity_writes'])
            detail_response = client.get('/api/web/training-plan/p')
            self.assertEqual(detail_response.json()['plan']['sessions'][0]['activities'][0]['id'], str(self.activity))
            self.assertEqual(len(client.get('/api/web/training-plan/history').json()['plans']), 1)
            self.assertEqual(client.get(base + '/activity-suggestions').json()['activities'][0]['id'], str(suggested))
            self.assertEqual(client.post(base + '/activities', headers=headers, json={'expected_revision': 6, 'activity_id': str(suggested)}).status_code, 403)
            self.assertEqual(client.request('DELETE', base + '/activities/' + str(self.activity), headers=headers, json={'expected_revision': 6}).status_code, 403)
            self.assertEqual(client.patch(base + '/result', headers=headers, json={'expected_revision': 6, 'status': 'completed_as_planned'}).status_code, 403)
        self.assertEqual(self.counts(), (6, 5, 5, 1))

        self.assertEqual(client.get('/api/web/training-plan/p?owner_id=owner-a').status_code, 422)
        read.return_value = {'account_id': 'b', 'owner_id': 'owner-b', 'csrf_token': 'token'}
        self.assertEqual(client.get('/api/web/training-plan/p').status_code, 404)
        read.return_value = None
        self.assertEqual(client.get('/api/web/training-plan/p').status_code, 401)
        read.return_value = account
        with patch.object(main, 'settings', replace(main.settings, training_plan_activity_links_enabled=False, training_plan_activity_writes_enabled=False)), \
             patch.object(config, 'settings', replace(config.settings, training_plan_activity_links_enabled=False, training_plan_activity_writes_enabled=False)):
            self.assertFalse(client.get('/api/web/training-plan').json()['capabilities']['activity_links'])
            self.assertEqual(client.get('/api/web/training-plan/history').status_code, 404)
            self.assertEqual(client.post(base + '/activities', headers=headers, json={'expected_revision': 2, 'activity_id': str(self.activity)}).status_code, 404)
