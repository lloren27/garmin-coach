import os
import unittest
import uuid
from pathlib import Path

import psycopg
from tests import test_training_plan_activity_migration as fixture


@unittest.skipUnless(os.getenv('STAGE2A_TEST_DATABASE_URL'), 'requires disposable PostgreSQL')
class ComponentMigrationTests(unittest.TestCase):
    setUp = fixture.TrainingPlanActivityMigrationTests.setUp
    drop_schema = fixture.TrainingPlanActivityMigrationTests.drop_schema
    run_migration = fixture.TrainingPlanActivityMigrationTests.run_migration
    add_plan = fixture.TrainingPlanActivityMigrationTests.add_plan
    add_session = fixture.TrainingPlanActivityMigrationTests.add_session
    add_activity = fixture.TrainingPlanActivityMigrationTests.add_activity
    def apply_components(self):
        path = Path(__file__).resolve().parents[1] / 'migrations' / '20261215_create_training_plan_components.sql'
        with psycopg.connect(self.database_url, autocommit=True) as conn:
            conn.execute(path.read_text())

    def test_components_backfill_equivalent_sport_and_repeat(self):
        self.add_plan('p')
        self.add_session('s', 'p', sport='cycling', status='completed_as_planned')
        self.add_session('empty', 'p', sport='running')
        activity = uuid.uuid4()
        self.add_activity(activity, sport='indoor_cycling')
        self.run_migration()
        with psycopg.connect(self.database_url) as conn:
            conn.execute('INSERT INTO planned_session_activities (owner_id, session_id, activity_id, position) VALUES (%s,%s,%s,0)', ('owner-a','s',activity))
        self.apply_components()
        self.apply_components()
        with psycopg.connect(self.database_url) as conn:
            self.assertEqual(conn.execute('SELECT count(*) FROM planned_session_components').fetchone()[0], 2)
            row=conn.execute('SELECT c.sport, l.substitution_confirmed, s.status FROM planned_session_activities l JOIN planned_session_components c ON c.id=l.component_id JOIN planned_sessions s ON s.id=l.session_id').fetchone()
            self.assertEqual(row, ('cycling',False,'completed_as_planned'))
            self.assertIsNotNone(conn.execute("SELECT 1 FROM information_schema.columns WHERE table_schema=current_schema() AND table_name='planned_sessions' AND column_name='completed_activity_id'").fetchone())

    def test_incompatible_link_rolls_back(self):
        self.add_plan('p')
        self.add_session('s','p')
        activity=uuid.uuid4()
        self.add_activity(activity,sport='cycling')
        self.run_migration()
        with psycopg.connect(self.database_url) as conn:
            conn.execute('INSERT INTO planned_session_activities (owner_id,session_id,activity_id,position) VALUES (%s,%s,%s,0)',('owner-a','s',activity))
        with self.assertRaises(psycopg.Error):
            self.apply_components()
        with psycopg.connect(self.database_url) as conn:
            self.assertIsNone(conn.execute("SELECT to_regclass('planned_session_components')").fetchone()[0])
            self.assertEqual(conn.execute('SELECT count(*) FROM planned_session_activities').fetchone()[0],1)

    def test_cross_session_component_rejected(self):
        self.add_plan('p')
        self.add_session('s','p')
        self.add_session('other','p')
        activity=uuid.uuid4()
        self.add_activity(activity)
        self.run_migration()
        self.apply_components()
        with psycopg.connect(self.database_url) as conn:
            component=conn.execute("SELECT id FROM planned_session_components WHERE session_id='other'").fetchone()[0]
            with self.assertRaises(psycopg.errors.ForeignKeyViolation):
                conn.execute('INSERT INTO planned_session_activities (owner_id,session_id,activity_id,position,component_id) VALUES (%s,%s,%s,0,%s)',('owner-a','s',activity,component))

    def test_owner_isolation_and_old_writer_rejected(self):
        self.add_plan('p')
        self.add_session('s','p')
        self.add_plan('foreign', owner_id='owner-b')
        self.add_session('other','foreign', owner_id='owner-b')
        activity=uuid.uuid4()
        self.add_activity(activity)
        self.run_migration()
        self.apply_components()
        with psycopg.connect(self.database_url) as conn:
            foreign=conn.execute("SELECT id FROM planned_session_components WHERE owner_id='owner-b'").fetchone()[0]
            with self.assertRaises(psycopg.errors.ForeignKeyViolation):
                conn.execute("INSERT INTO planned_session_activities (owner_id,session_id,activity_id,position,component_id) VALUES ('owner-a','s',%s,0,%s)",(activity,foreign))
        with psycopg.connect(self.database_url) as conn:
            with self.assertRaises(psycopg.errors.NotNullViolation):
                conn.execute("INSERT INTO planned_session_activities (owner_id,session_id,activity_id,position) VALUES ('owner-a','s',%s,0)",(activity,))

    def test_stage2a1_contexts_and_blank_install(self):
        self.run_migration()
        context = Path(__file__).resolve().parents[1] / 'migrations' / '20261213_create_training_plan_job_contexts.sql'
        with psycopg.connect(self.database_url, autocommit=True) as conn:
            conn.execute(context.read_text())
        self.apply_components()
        self.apply_components()
        with psycopg.connect(self.database_url) as conn:
            self.assertEqual(conn.execute('SELECT count(*) FROM planned_session_components').fetchone()[0],0)
            self.assertIsNotNone(conn.execute("SELECT to_regclass('training_plan_job_contexts')").fetchone()[0])

    def test_native_multisport_historical_link_rejected(self):
        self.add_plan('p')
        self.add_session('s','p',sport='multisport')
        activity=uuid.uuid4()
        self.add_activity(activity,sport='multisport')
        self.run_migration()
        with psycopg.connect(self.database_url) as conn:
            conn.execute("INSERT INTO planned_session_activities (owner_id,session_id,activity_id,position) VALUES ('owner-a','s',%s,0)",(activity,))
        with self.assertRaises(psycopg.Error):
            self.apply_components()
