import copy
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from app import main, store


class PhaseOneStorageTests(unittest.TestCase):
    def test_postgres_sync_attributes_wellness_to_configured_owner(self):
        with patch.object(store, 'DATABASE_URL', 'postgresql://unused'), \
             patch.dict(os.environ, {'WEB_SYNC_OWNER_ID': 'owner-a'}), \
             patch.object(store, 'load_sync', return_value=None), \
             patch.object(store, 'upsert_wellness_days') as upsert_wellness, \
             patch.object(store, 'save_sync_postgres'):
            store.save_sync({'wellness': {'schema_version': 2}})
        upsert_wellness.assert_called_once_with(
            {'wellness': {'schema_version': 2}}, owner_id='owner-a'
        )

    def test_postgres_sync_skips_wellness_without_verified_owner(self):
        with patch.object(store, 'DATABASE_URL', 'postgresql://unused'), \
             patch.dict(os.environ, {}, clear=True), \
             patch.object(store, 'load_sync', return_value=None), \
             patch.object(store, 'upsert_wellness_days') as upsert_wellness, \
             patch.object(store, 'save_sync_postgres'):
            with self.assertLogs('app.store', level='ERROR'):
                store.save_sync({'wellness': {'schema_version': 2}})
        upsert_wellness.assert_not_called()

    def test_postgres_sync_uses_telegram_owner_for_wellness_when_web_owner_unset(self):
        with patch.object(store, 'DATABASE_URL', 'postgresql://unused'), \
             patch.dict(os.environ, {'TELEGRAM_ALLOWED_USER_ID': 'owner-a'}, clear=True), \
             patch.object(store, 'load_sync', return_value=None), \
             patch.object(store, 'upsert_wellness_days') as upsert_wellness, \
             patch.object(store, 'save_sync_postgres'):
            store.save_sync({'wellness': {'schema_version': 2}})
        upsert_wellness.assert_called_once_with(
            {'wellness': {'schema_version': 2}}, owner_id='owner-a'
        )

    def test_postgres_sync_updates_activities_after_snapshot_even_with_web_disabled(self):
        item = {'id': 'garmin-1', 'source': 'garmin', 'source_activity_id': '1',
                'sport': 'running', 'local_date': '2026-12-03'}
        calls = []
        with patch.object(store, 'DATABASE_URL', 'postgresql://unused'), \
             patch.dict(os.environ, {'WEB_ENABLED': 'false', 'WEB_SYNC_OWNER_ID': 'owner-a'}), \
             patch.object(store, 'load_sync', return_value=None), \
             patch.object(store, 'upsert_wellness_days'), \
             patch.object(store, 'save_sync_postgres', side_effect=lambda document: calls.append('saved')), \
             patch('app.activity_repository.upsert_activities',
                   side_effect=lambda owner, rows, stamp: calls.append((owner, rows, stamp))):
            document = store.save_sync({'summary': {'activities': [item]}})
        self.assertEqual(calls, ['saved', ('owner-a', [item], document['received_at'])])

    def test_activity_upsert_failure_does_not_fail_saved_sync(self):
        item = {'id': 'garmin-1', 'source': 'garmin', 'source_activity_id': '1',
                'sport': 'running', 'local_date': '2026-12-03'}
        calls = []
        def fail_upsert(*_args):
            calls.append('upsert')
            raise RuntimeError('activity data')
        with patch.object(store, 'DATABASE_URL', 'postgresql://unused'), \
             patch.dict(os.environ, {'WEB_SYNC_OWNER_ID': 'owner-a'}), \
             patch.object(store, 'load_sync', return_value=None), \
             patch.object(store, 'upsert_wellness_days'), \
             patch.object(store, 'save_sync_postgres', side_effect=lambda document: calls.append('saved')), \
             patch('app.activity_repository.upsert_activities', side_effect=fail_upsert):
            with self.assertLogs('app.store', level='ERROR') as captured:
                document = store.save_sync({'summary': {'activities': [item]}})
        self.assertIn('received_at', document)
        self.assertEqual(calls, ['saved', 'upsert'])
        self.assertNotIn('activity data', '\n'.join(captured.output))

    def test_postgres_sync_uses_existing_telegram_owner_when_web_owner_unset(self):
        item = {'id': 'garmin-1', 'source': 'garmin', 'source_activity_id': '1',
                'sport': 'running', 'local_date': '2026-12-03'}
        with patch.object(store, 'DATABASE_URL', 'postgresql://unused'), \
             patch.dict(os.environ, {'TELEGRAM_ALLOWED_USER_ID': 'owner-a'}, clear=True), \
             patch.object(store, 'load_sync', return_value=None), \
             patch.object(store, 'upsert_wellness_days'), \
             patch.object(store, 'save_sync_postgres'), \
             patch('app.activity_repository.upsert_activities') as upsert:
            document = store.save_sync({'summary': {'activities': [item]}})
        upsert.assert_called_once_with('owner-a', [item], document['received_at'])

    def test_version_only_exposes_valid_commit(self):
        with patch.dict(os.environ, {'RAILWAY_GIT_COMMIT_SHA': 'a' * 40}):
            self.assertEqual(main.version()['commit'], 'a' * 40)
        with patch.dict(os.environ, {'RAILWAY_GIT_COMMIT_SHA': 'not-a-commit'}):
            self.assertIsNone(main.version()['commit'])

    def check_roundtrip(self):
        stamp = '2026-10-03T12:00:00+02:00'
        payload = {'generated_at': stamp, 'summary': {'activities': [
            {'id': 'strava:123', 'source': 'strava', 'source_activity_id': '123',
             'source_records': [{'source': 'strava', 'source_activity_id': '123', 'source_device': 'CMF'}]}]},
            'activity_provider_status': {'strava': {'status': 'ok', 'last_success_at': stamp}}}
        original = copy.deepcopy(payload)
        first = store.save_sync(payload)
        self.assertEqual(store.load_sync()['payload'], original)
        failed = copy.deepcopy(payload)
        failed['activity_provider_status']['strava'] = {'status': 'network_error', 'last_attempt_at': '2026-10-04T12:00:00+02:00'}
        store.save_sync(failed)
        self.assertEqual(store.load_sync()['payload']['activity_provider_status']['strava']['last_success_at'], stamp)
        self.assertNotIn('last_success_at', failed['activity_provider_status']['strava'])
        self.assertEqual(payload, original)
        self.assertTrue(any(row == first for row in store.load_sync_history(10)))

    def test_json_roundtrip_keeps_origins_history_and_success(self):
        with tempfile.TemporaryDirectory() as tmp, patch.object(store, 'DATABASE_URL', None):
            for name in ('DATA_DIR', 'SYNC_FILE', 'SYNC_HISTORY_FILE', 'WELLNESS_HISTORY_FILE'):
                path = Path(tmp) if name == 'DATA_DIR' else Path(tmp) / name
                self.enterContext(patch.object(store, name, path))
            self.check_roundtrip()

    @unittest.skipUnless(os.getenv('P03_TEST_DATABASE_URL'), 'requires isolated P03_TEST_DATABASE_URL')
    def test_postgres_roundtrip_keeps_origins_history_and_success(self):
        with patch.object(store, 'DATABASE_URL', os.environ['P03_TEST_DATABASE_URL']):
            self.check_roundtrip()
