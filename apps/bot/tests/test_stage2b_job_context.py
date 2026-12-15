import os
import unittest
from dataclasses import replace
from pathlib import Path
from unittest.mock import patch
import psycopg
from app import config, web_training_plan_editor as editor
from tests import test_training_plan_job_context as fixture

@unittest.skipUnless(os.getenv('STAGE2A_TEST_DATABASE_URL'), 'requires disposable PostgreSQL')
class ComponentJobContextTests(unittest.TestCase):
    setUp = fixture.JobContextConcurrencyTests.setUp
    drop_schema = fixture.JobContextConcurrencyTests.drop_schema
    run_migration = fixture.JobContextConcurrencyTests.run_migration
    add_plan = fixture.JobContextConcurrencyTests.add_plan
    add_session = fixture.JobContextConcurrencyTests.add_session
    add_activity = fixture.JobContextConcurrencyTests.add_activity
    fetchall = fixture.JobContextConcurrencyTests.fetchall
    prepare = fixture.JobContextConcurrencyTests.prepare
    job = fixture.JobContextConcurrencyTests.job
    context = fixture.JobContextConcurrencyTests.context

    def test_contexts_freeze_components_links_and_legacy_shape(self):
        self.prepare()
        legacy = self.job()
        migration = Path(__file__).resolve().parents[1] / 'migrations' / '20261215_create_training_plan_components.sql'
        with psycopg.connect(self.database_url, autocommit=True) as conn:
            conn.execute(migration.read_text())
        before = self.job()
        with patch.object(config, 'settings', replace(config.settings, training_plan_activity_writes_enabled=True, training_plan_components_enabled=True)):
            editor.mutate_component('owner-a','a','p','s',1,'add',sport='cycling')
            bike = self.fetchall("SELECT id FROM planned_session_components WHERE sport='cycling'")[0][0]
            editor.mutate('owner-a','a','p','s',2,'linked',str(self.activity),component_id=str(bike),confirm_substitution=True)
            after = self.job()
            editor.mutate('owner-a','a','p','s',3,'unlinked',str(self.activity))
        old = self.context(legacy)['sessions'][0]
        one = self.context(before)['sessions'][0]
        two = self.context(after)['sessions'][0]
        self.assertNotIn('components',old)
        self.assertEqual(len(one['components']),1)
        self.assertEqual(one['component_links'],[])
        self.assertEqual([x['sport'] for x in two['components']],['running','cycling'])
        self.assertTrue(two['component_links'][0]['substitution_confirmed'])
        self.assertEqual(two['component_links'][0]['activity_id'],str(self.activity))
        self.assertEqual(self.context(after)['sessions'][0],two)
