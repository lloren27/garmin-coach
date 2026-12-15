import os
import unittest
import uuid
from dataclasses import replace
from pathlib import Path
from unittest.mock import patch

import psycopg
from app import config, store, web_training_plan_editor as editor
from tests import test_web_training_plan_editor as fixture


@unittest.skipUnless(os.getenv('STAGE2A_TEST_DATABASE_URL'), 'requires disposable PostgreSQL')
class ComponentEditorTests(unittest.TestCase):
    setUp = fixture.EditorTests.setUp
    drop_schema = fixture.EditorTests.drop_schema
    run_migration = fixture.EditorTests.run_migration
    add_plan = fixture.EditorTests.add_plan
    add_session = fixture.EditorTests.add_session
    add_activity = fixture.EditorTests.add_activity
    fetchall = fixture.EditorTests.fetchall
    prepare = fixture.EditorTests.prepare

    def setUp(self):
        fixture.EditorTests.setUp(self)
        self.prepare()
        migration = Path(__file__).resolve().parents[1] / 'migrations' / '20261215_create_training_plan_components.sql'
        with psycopg.connect(self.database_url, autocommit=True) as conn:
            conn.execute(migration.read_text())
        self.enterContext(patch.object(config, 'settings', replace(config.settings,
            training_plan_activity_links_enabled=True, training_plan_activity_writes_enabled=True,
            training_plan_components_enabled=True)))

    def mutate(self, revision, action, value, **kw):
        return editor.mutate('owner-a','account-a','p','s',revision,action,value,**kw)

    def component(self, revision, action, **kw):
        return editor.mutate_component('owner-a','account-a','p','s',revision,action,**kw)

    def test_brick_coverage_revisions_and_reopen(self):
        run = self.fetchall("SELECT id FROM planned_session_components WHERE session_id='s'")[0][0]
        self.component(1, 'add', sport='cycling', before_id=str(run))
        bike = self.fetchall("SELECT id FROM planned_session_components WHERE sport='cycling'")[0][0]
        activity = uuid.uuid4()
        self.add_activity(activity,sport='cycling')
        self.mutate(2,'linked',str(activity),component_id=str(bike))
        with self.assertRaises(editor.Invalid): self.mutate(3,'result_changed','completed_as_planned')
        self.mutate(3,'linked',str(self.activity),component_id=str(run))
        self.mutate(4,'result_changed','completed_as_planned')
        with self.assertRaises(editor.Conflict): self.mutate(5,'unlinked',str(activity))
        with self.assertRaises(editor.Conflict): self.component(5,'remove',component_id=str(run))
        with self.assertRaises(editor.Conflict): self.mutate(4,'result_changed','planned')
        self.mutate(5,'result_changed','planned')
        self.mutate(6,'unlinked',str(activity))
        self.assertEqual(self.fetchall("SELECT revision FROM training_plans WHERE id='p'")[0][0],7)
        self.assertEqual(self.fetchall('SELECT count(*) FROM training_plan_activity_audit')[0][0],6)
        self.assertEqual(self.fetchall('SELECT count(*) FROM training_plan_revisions')[0][0],6)

    def test_substitution_requires_explicit_confirmation(self):
        bike=uuid.uuid4(); self.add_activity(bike,sport='cycling')
        with self.assertRaises(editor.Invalid): self.mutate(1,'linked',str(bike))
        self.mutate(1,'linked',str(bike),confirm_substitution=True)
        with self.assertRaises(editor.Invalid): self.mutate(2,'result_changed','completed_as_planned')
        self.mutate(2,'result_changed','substituted')
        self.assertTrue(self.fetchall('SELECT substitution_confirmed FROM planned_session_activities')[0][0])

    def test_disabled_single_component_and_multi_component_guard(self):
        with patch.object(config, 'settings', replace(config.settings, training_plan_components_enabled=False)):
            self.mutate(1,'linked',str(self.activity))
            self.mutate(2,'result_changed','completed_as_planned')
            self.mutate(3,'result_changed','planned')
            self.mutate(4,'unlinked',str(self.activity))
        self.component(5,'add',sport='cycling')
        with patch.object(config, 'settings', replace(config.settings, training_plan_components_enabled=False)):
            with self.assertRaises(editor.Conflict): self.mutate(6,'linked',str(self.activity))
        self.assertEqual(self.fetchall('SELECT count(*) FROM planned_session_components')[0][0],2)
        self.assertEqual(self.fetchall('SELECT count(*) FROM planned_session_activities')[0][0],0)

    def test_other_session_component_rejected_without_writes(self):
        self.add_session('other','p')
        with psycopg.connect(self.database_url) as conn:
            foreign=conn.execute("INSERT INTO planned_session_components(owner_id,session_id,position,sport) VALUES ('owner-a','other',0,'running') RETURNING id").fetchone()[0]
        with self.assertRaises(editor.Invalid): self.mutate(1,'linked',str(self.activity),component_id=str(foreign))
        self.assertEqual(self.fetchall("SELECT revision FROM training_plans WHERE id='p'")[0][0],1)
        self.assertEqual(self.fetchall('SELECT count(*) FROM training_plan_activity_audit')[0][0],0)
    def test_api_components_substitution_and_revision_conflict(self):
        from fastapi.testclient import TestClient
        from app import main, web_auth
        with psycopg.connect(self.database_url) as conn:
            conn.execute("UPDATE training_plans SET status='active' WHERE id='p'")
        settings = replace(config.settings, web_enabled=True, web_public_origin='https://coach.test',
            web_sync_owner_id='owner-a', training_plan_activity_links_enabled=True,
            training_plan_activity_writes_enabled=True, training_plan_components_enabled=True)
        self.enterContext(patch.object(main,'settings',settings))
        self.enterContext(patch.object(web_auth,'DATABASE_URL',self.database_url))
        self.enterContext(patch.object(web_auth,'read_web_session',return_value={'account_id':'a','owner_id':'owner-a','csrf_token':'token'}))
        client=TestClient(main.app,base_url='https://coach.test'); self.addCleanup(client.close)
        headers={'origin':'https://coach.test','x-csrf-token':'token'}
        base='/api/web/training-plan/p/sessions/s'
        response=client.get('/api/web/training-plan/p'); self.assertEqual(response.status_code,200)
        self.assertTrue(response.json()['capabilities']['components'])
        self.assertEqual(len(response.json()['plan']['sessions'][0]['components']),1)
        self.assertEqual(client.post(base+'/components',headers=headers,json={'expected_revision':1,'sport':'cycling'}).json(),{'revision':2})
        self.assertEqual(client.post(base+'/activities',headers=headers,json={'expected_revision':1,'activity_id':str(self.activity)}).status_code,409)
        self.assertEqual(client.post(base+'/activities',headers=headers,json={'expected_revision':2,'activity_id':str(self.activity)}).status_code,422)
        self.assertEqual(client.patch(base+'/result',headers=headers,json={'expected_revision':2,'status':[]}).status_code,422)

    def test_new_plan_creates_components_with_flag_disabled(self):
        with patch.object(config, 'settings', replace(config.settings, training_plan_components_enabled=False)):
            store.save_training_plan({'start_date':'2026-12-03','end_date':'2026-12-09',
                'sessions':[{'date':'2026-12-03','sport':'running','session_type':'easy'}]},'owner-a')
        self.assertEqual(self.fetchall("SELECT count(*) FROM planned_session_components c JOIN planned_sessions s ON s.id=c.session_id AND s.owner_id=c.owner_id WHERE s.training_plan_id <> 'p'")[0][0],1)

    def test_audit_error_rolls_back_link_and_revision(self):
        with psycopg.connect(self.database_url) as conn:
            conn.execute("CREATE FUNCTION reject_component_audit() RETURNS trigger LANGUAGE plpgsql AS $$ BEGIN RAISE EXCEPTION 'failure'; END $$")
            conn.execute('CREATE TRIGGER reject_component_audit BEFORE INSERT ON training_plan_activity_audit FOR EACH ROW EXECUTE FUNCTION reject_component_audit()')
        with self.assertRaises(psycopg.Error): self.mutate(1,'linked',str(self.activity))
        self.assertEqual(self.fetchall("SELECT revision FROM training_plans WHERE id='p'")[0][0],1)
        self.assertEqual(self.fetchall('SELECT count(*) FROM planned_session_activities')[0][0],0)
        self.assertEqual(self.fetchall('SELECT count(*) FROM training_plan_revisions')[0][0],0)

    def test_synthetic_sessions_cycling_split_partial_and_substitution(self):
        def add(session, sport):
            self.add_session(session,'p',sport=sport)
            with psycopg.connect(self.database_url) as conn:
                return conn.execute('INSERT INTO planned_session_components(owner_id,session_id,position,sport) VALUES (%s,%s,0,%s) RETURNING id',('owner-a',session,sport)).fetchone()[0]
        cycling = add('cycle','cycling')
        split = add('split','running')
        brick = add('brick','cycling')
        bikes = [uuid.uuid4() for _ in range(3)]
        runs = [uuid.uuid4() for _ in range(2)]
        for item in bikes: self.add_activity(item,sport='cycling')
        for item in runs: self.add_activity(item,sport='running')
        def change(session,rev,action,value,**kw):
            return editor.mutate('owner-a','a','p',session,rev,action,value,**kw)
        change('s',1,'linked',str(self.activity))
        change('s',2,'result_changed','completed_as_planned')
        change('cycle',3,'linked',str(bikes[0]))
        change('cycle',4,'result_changed','completed_as_planned')
        editor.mutate_component('owner-a','a','p','split',5,'add',sport='running')
        parts=self.fetchall("SELECT id FROM planned_session_components WHERE session_id='split' ORDER BY position")
        change('split',6,'linked',str(runs[0]),component_id=str(parts[0][0]))
        change('split',7,'linked',str(runs[1]),component_id=str(parts[1][0]))
        change('split',8,'result_changed','completed_as_planned')
        editor.mutate_component('owner-a','a','p','brick',9,'add',sport='running')
        change('brick',10,'linked',str(bikes[1]),component_id=str(brick))
        with self.assertRaises(editor.Invalid): change('brick',11,'result_changed','completed_as_planned')
        change('brick',11,'result_changed','partially_completed')
        change('brick',12,'result_changed','planned')
        change('brick',13,'unlinked',str(bikes[1]))
        other=add('substitution','running')
        with self.assertRaises(editor.Invalid): change('substitution',14,'linked',str(bikes[2]))
        change('substitution',14,'linked',str(bikes[2]),component_id=str(other),confirm_substitution=True)
        change('substitution',15,'result_changed','substituted')
        states=dict(self.fetchall("SELECT id,status FROM planned_sessions WHERE training_plan_id='p'"))
        self.assertEqual(states, {'s':'completed_as_planned','cycle':'completed_as_planned','split':'completed_as_planned','brick':'planned','substitution':'substituted'})

    def test_real_concurrent_clients_only_one_revision_wins(self):
        from concurrent.futures import ThreadPoolExecutor
        from threading import Barrier
        other=uuid.uuid4(); self.add_activity(other)
        barrier=Barrier(2)
        def request(activity):
            barrier.wait()
            try:
                self.mutate(1,'linked',str(activity))
                return 'ok'
            except editor.Conflict:
                return 'conflict'
        with ThreadPoolExecutor(max_workers=2) as pool:
            outcomes=list(pool.map(request,[self.activity,other]))
        self.assertCountEqual(outcomes,['ok','conflict'])
        self.assertEqual(self.fetchall('SELECT count(*) FROM planned_session_activities')[0][0],1)

    def test_two_http_clients_compete_on_same_revision(self):
        from concurrent.futures import ThreadPoolExecutor
        from threading import Barrier
        from fastapi.testclient import TestClient
        from app import main, web_auth
        other=uuid.uuid4(); self.add_activity(other)
        settings=replace(config.settings,web_enabled=True,web_public_origin='https://coach.test',web_sync_owner_id='owner-a')
        self.enterContext(patch.object(main,'settings',settings))
        self.enterContext(patch.object(web_auth,'DATABASE_URL',self.database_url))
        self.enterContext(patch.object(web_auth,'read_web_session',return_value={'account_id':'a','owner_id':'owner-a','csrf_token':'token'}))
        clients=[TestClient(main.app,base_url='https://coach.test') for _ in range(2)]
        for client in clients: self.addCleanup(client.close)
        barrier=Barrier(2)
        def request(index):
            barrier.wait()
            return clients[index].post('/api/web/training-plan/p/sessions/s/activities',headers={'origin':'https://coach.test','x-csrf-token':'token'},json={'expected_revision':1,'activity_id':str((self.activity,other)[index])}).status_code
        with ThreadPoolExecutor(max_workers=2) as pool:
            self.assertCountEqual(list(pool.map(request,range(2))),[200,409])

    def test_api_explains_multicomponent_guard_when_flag_disabled(self):
        from fastapi.testclient import TestClient
        from app import main, web_auth
        self.component(1,'add',sport='cycling')
        settings=replace(config.settings,web_enabled=True,web_public_origin='https://coach.test',web_sync_owner_id='owner-a',training_plan_components_enabled=False)
        self.enterContext(patch.object(main,'settings',settings))
        self.enterContext(patch.object(config,'settings',settings))
        self.enterContext(patch.object(web_auth,'DATABASE_URL',self.database_url))
        self.enterContext(patch.object(web_auth,'read_web_session',return_value={'account_id':'a','owner_id':'owner-a','csrf_token':'token'}))
        client=TestClient(main.app,base_url='https://coach.test');self.addCleanup(client.close)
        result=client.post('/api/web/training-plan/p/sessions/s/activities',headers={'origin':'https://coach.test','x-csrf-token':'token'},json={'expected_revision':2,'activity_id':str(self.activity)})
        self.assertEqual(result.status_code,409)
        self.assertEqual(result.json()['detail'],'Multiple components require Stage 2b')
        self.assertEqual(self.fetchall("SELECT revision FROM training_plans WHERE id='p'")[0][0],2)
