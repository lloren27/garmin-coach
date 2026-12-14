import os
import unittest
import uuid
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from datetime import date
from pathlib import Path
from threading import Barrier, Event
from unittest.mock import patch

import psycopg

from app import config, store, web_training_plan_editor as editor
from tests import test_training_plan_activity_migration as fixture


@unittest.skipUnless(os.getenv('STAGE2A_TEST_DATABASE_URL'), 'requires disposable PostgreSQL')
class JobContextConcurrencyTests(unittest.TestCase):
    setUp = fixture.TrainingPlanActivityMigrationTests.setUp
    drop_schema = fixture.TrainingPlanActivityMigrationTests.drop_schema
    run_migration = fixture.TrainingPlanActivityMigrationTests.run_migration
    add_plan = fixture.TrainingPlanActivityMigrationTests.add_plan
    add_session = fixture.TrainingPlanActivityMigrationTests.add_session
    add_activity = fixture.TrainingPlanActivityMigrationTests.add_activity
    fetchall = fixture.TrainingPlanActivityMigrationTests.fetchall

    def prepare(self):
        self.add_plan('p')
        self.add_session('s', 'p')
        self.activity = uuid.uuid4()
        self.add_activity(self.activity)
        self.run_migration()
        migration = Path(__file__).resolve().parents[1] / 'migrations' / '20261213_create_training_plan_job_contexts.sql'
        with psycopg.connect(self.database_url, autocommit=True) as conn:
            conn.execute('ALTER TABLE coach_ai_jobs ADD COLUMN delivery_channel text')
            conn.execute(migration.read_text())
            conn.execute(migration.read_text())
            conn.execute("UPDATE training_plans SET status='active' WHERE id='p'")
            conn.execute("INSERT INTO activity_source_records(owner_id,source,source_activity_id,activity_id) VALUES ('owner-a','garmin','provider-1',%s)", (self.activity,))
        self.enterContext(patch.object(store, 'DATABASE_URL', self.database_url))
        self.enterContext(patch.object(config, 'settings', replace(
            config.settings,
            training_plan_activity_links_enabled=True,
            training_plan_activity_writes_enabled=False,
        )))

    def mutate(self, *args):
        with patch.object(config, 'settings', replace(
            config.settings,
            training_plan_activity_links_enabled=True,
            training_plan_activity_writes_enabled=True,
        )):
            return editor.mutate(*args)

    def job(self):
        return store.create_ai_job(chat_id='owner-a', owner_id='owner-a', text='¿Cómo fue mi semana?')

    def context(self, job):
        return store.load_week_plans_for_job(job['id'], date(2026, 11, 30))['plans'][0]

    def write_pending_link(self, conn, plan='p', session='s', activity=None):
        activity = activity or self.activity
        conn.execute("UPDATE training_plans SET revision=revision+1 WHERE id=%s", (plan,))
        conn.execute("INSERT INTO planned_session_activities(owner_id,session_id,activity_id,position) VALUES ('owner-a',%s,%s,0)", (session, activity))
        conn.execute("UPDATE planned_sessions SET status='completed_as_planned' WHERE id=%s", (session,))

    def test_uncommitted_commit_before_after_and_immutable_context(self):
        self.prepare()
        self.assertTrue(config.settings.training_plan_activity_links_enabled)
        self.assertFalse(config.settings.training_plan_activity_writes_enabled)
        with psycopg.connect(self.database_url) as writer:
            self.write_pending_link(writer)
            before = self.job()  # The writer remains explicitly uncommitted.
            self.assertEqual(self.context(before)['revision'], 1)
            self.assertEqual(self.context(before)['sessions'][0]['activity_ids'], [])
            writer.commit()
        after = self.job()
        self.assertEqual(self.context(after)['revision'], 2)
        self.assertEqual(self.context(after)['sessions'][0]['activity_ids'], [str(self.activity)])
        self.assertEqual(self.context(after)['sessions'][0]['status'], 'completed_as_planned')
        self.assertEqual(self.context(after)['sessions'][0]['activity_sources'][str(self.activity)][0]['source_activity_id'], 'provider-1')
        with psycopg.connect(self.database_url) as conn:
            conn.execute("UPDATE planned_sessions SET status='planned' WHERE id='s'")
            conn.execute("DELETE FROM planned_session_activities WHERE session_id='s'")
            conn.execute("UPDATE training_plans SET revision=revision+1 WHERE id='p'")
        self.assertEqual(self.context(before)['sessions'][0]['activity_ids'], [])
        self.assertEqual(self.context(after)['sessions'][0]['activity_ids'], [str(self.activity)])
        with psycopg.connect(self.database_url) as conn:
            with self.assertRaises(psycopg.Error):
                conn.execute("UPDATE training_plan_job_contexts SET plans='[]' WHERE job_id=%s", (after['id'],))
        with patch.object(config, 'settings', replace(config.settings, training_plan_activity_links_enabled=False)):
            self.assertEqual(self.context(after)['revision'], 2)

    def test_uncommitted_rollback_is_never_observed(self):
        self.prepare()
        with psycopg.connect(self.database_url) as writer:
            self.write_pending_link(writer)
            during = self.job()
            writer.rollback()
        after = self.job()
        for job in (during, after):
            plan = self.context(job)
            self.assertEqual((plan['revision'], plan['sessions'][0]['status'], plan['sessions'][0]['activity_ids']), (1, 'planned', []))

    def test_real_link_confirm_reopen_unlink_and_correction_preserve_prior_jobs(self):
        self.prepare()
        before = self.job()
        self.mutate('owner-a', 'account-a', 'p', 's', 1, 'linked', str(self.activity))
        self.mutate('owner-a', 'account-a', 'p', 's', 2, 'result_changed', 'completed_as_planned')
        confirmed = self.job()
        self.mutate('owner-a', 'account-a', 'p', 's', 3, 'result_changed', 'planned')
        self.mutate('owner-a', 'account-a', 'p', 's', 4, 'unlinked', str(self.activity))
        self.mutate('owner-a', 'account-a', 'p', 's', 5, 'result_changed', 'skipped')
        corrected = self.job()
        for job, revision, status, links in (
            (before, 1, 'planned', []),
            (confirmed, 3, 'completed_as_planned', [str(self.activity)]),
            (corrected, 6, 'skipped', []),
        ):
            plan = self.context(job)
            self.assertEqual((plan['revision'], plan['sessions'][0]['status'], plan['sessions'][0]['activity_ids']),
                             (revision, status, links))

    def test_plan_replacement_does_not_change_previous_job_context(self):
        self.prepare()
        before = self.job()
        new = store.save_training_plan({'start_date': '2026-12-01', 'end_date': '2026-12-07', 'sessions': []}, 'owner-a')
        after = self.job()
        self.assertEqual([(p['id'], p['status'], p['revision']) for p in
                          store.load_week_plans_for_job(before['id'], date(2026, 11, 30))['plans']], [('p', 'active', 1)])
        plans = store.load_week_plans_for_job(after['id'], date(2026, 11, 30))['plans']
        self.assertEqual({p['id']: p['status'] for p in plans}, {'p': 'superseded', new['id']: 'active'})

    def test_multiple_independent_transactions_and_commit_order(self):
        self.prepare()
        self.add_plan('q')
        self.add_session('t', 'q')
        other = uuid.uuid4()
        self.add_activity(other)
        with psycopg.connect(self.database_url) as first, psycopg.connect(self.database_url) as second:
            self.write_pending_link(first)
            self.write_pending_link(second, 'q', 't', other)
            neither = self.job()
            second.commit()
            one = self.job()
            first.commit()
            both = self.job()
        def revisions(job):
            plans = store.load_week_plans_for_job(job['id'], date(2026, 11, 30))['plans']
            return {p['id']: (p['revision'], p['sessions'][0]['activity_ids']) for p in plans}
        self.assertEqual(revisions(neither), {'p': (1, []), 'q': (1, [])})
        self.assertEqual(revisions(one), {'p': (1, []), 'q': (2, [str(other)])})
        self.assertEqual(revisions(both), {'p': (2, [str(self.activity)]), 'q': (2, [str(other)])})

    def test_simultaneous_real_writers_do_not_block_or_mix_capture(self):
        self.prepare()
        self.enterContext(patch.object(config, 'settings', replace(
            config.settings,
            training_plan_activity_links_enabled=True,
            training_plan_activity_writes_enabled=True,
        )))
        self.add_plan('q')
        self.add_session('t', 'q')
        other = uuid.uuid4()
        self.add_activity(other)
        ready = Barrier(3, timeout=10)
        release = Event()
        original = editor.snapshot

        def held_snapshot(*args):
            original(*args)
            ready.wait()
            if not release.wait(10):
                raise TimeoutError('writer was not released')

        def write(plan, session, activity):
            return self.mutate('owner-a', 'account-a', plan, session, 1, 'linked', str(activity))

        with patch.object(editor, 'snapshot', side_effect=held_snapshot):
            with ThreadPoolExecutor(max_workers=2) as pool:
                first = pool.submit(write, 'p', 's', self.activity)
                second = pool.submit(write, 'q', 't', other)
                try:
                    ready.wait()  # Both independent writers hold their plan locks.
                    job = self.job()
                    plans = store.load_week_plans_for_job(job['id'], date(2026, 11, 30))['plans']
                    self.assertEqual({p['id']: p['revision'] for p in plans}, {'p': 1, 'q': 1})
                    self.assertTrue(all(not p['sessions'][0]['activity_ids'] for p in plans))
                finally:
                    release.set()
                self.assertEqual(first.result(timeout=10), {'revision': 2})
                self.assertEqual(second.result(timeout=10), {'revision': 2})
        self.assertEqual({p['id']: p['revision'] for p in store.load_week_plans_for_job(job['id'], date(2026, 11, 30))['plans']}, {'p': 1, 'q': 1})

    def test_new_job_fails_closed_when_capture_store_missing(self):
        self.prepare()
        with psycopg.connect(self.database_url) as conn:
            conn.execute('DROP TABLE training_plan_job_contexts')
        with self.assertRaises(psycopg.errors.UndefinedTable):
            self.job()
        self.assertEqual(self.fetchall('SELECT count(*) FROM coach_ai_jobs')[0][0], 0)

    def test_flag_disabled_creates_legacy_job_without_snapshot_table(self):
        self.prepare()
        with psycopg.connect(self.database_url) as conn:
            conn.execute('DROP TABLE training_plan_job_contexts')
        with patch.object(config, 'settings', replace(config.settings, training_plan_activity_links_enabled=False)):
            job = self.job()
            self.assertEqual(job['plan_id'], 'p')
            self.assertNotIn('activity_ids', self.context(job)['sessions'][0])

    def test_snapshot_and_job_rollback_together(self):
        self.prepare()
        with psycopg.connect(self.database_url) as conn:
            conn.execute("CREATE FUNCTION reject_job_update() RETURNS trigger LANGUAGE plpgsql AS $$ BEGIN RAISE EXCEPTION 'failure'; END $$")
            conn.execute('CREATE TRIGGER reject_job_update BEFORE UPDATE ON coach_ai_jobs FOR EACH ROW EXECUTE FUNCTION reject_job_update()')
        with self.assertRaises(psycopg.Error):
            self.job()
        self.assertEqual(self.fetchall('SELECT count(*) FROM coach_ai_jobs')[0][0], 0)
        self.assertEqual(self.fetchall('SELECT count(*) FROM training_plan_job_contexts')[0][0], 0)

    def test_owner_isolation_in_captured_context(self):
        self.prepare()
        self.add_plan('foreign', owner_id='owner-b')
        self.add_session('foreign-session', 'foreign', owner_id='owner-b')
        job = self.job()
        plans = store.load_week_plans_for_job(job['id'], date(2026, 11, 30))['plans']
        self.assertEqual([plan['id'] for plan in plans], ['p'])
        self.assertNotIn('foreign-session', str(plans))

    def test_missing_captured_context_does_not_fall_back_to_legacy(self):
        self.prepare()
        job = self.job()
        with psycopg.connect(self.database_url) as conn:
            conn.execute('DELETE FROM training_plan_job_contexts WHERE job_id=%s', (job['id'],))
        with self.assertRaisesRegex(ValueError, 'captured plan context is unavailable'):
            self.context(job)
