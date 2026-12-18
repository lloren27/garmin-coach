"""Owner-scoped AI job context before web chat creation is enabled."""
import tempfile
import unittest
from dataclasses import replace
from pathlib import Path
from unittest.mock import patch

from fastapi import HTTPException
from app import main, store, telegram_links


class AiJobOwnerContextTests(unittest.TestCase):
    def test_historical_telegram_job_requires_matching_initial_user_and_chat(self):
        legacy = {"id": "old", "chat_id": "initial", "user_id": "initial"}
        with patch.object(telegram_links, "resolve_telegram_owner", return_value="initial"):
            self.assertTrue(telegram_links.is_authorized_telegram_job(legacy, "initial"))
            self.assertFalse(telegram_links.is_authorized_telegram_job({**legacy, "chat_id": "other"}, "initial"))
            self.assertFalse(telegram_links.is_authorized_telegram_job({**legacy, "user_id": "other"}, "initial"))
        with patch.object(telegram_links, "resolve_telegram_owner", return_value=None):
            self.assertFalse(telegram_links.is_authorized_telegram_job(legacy, "initial"))

    def test_linked_telegram_job_cannot_deliver_to_another_chat(self):
        job = {"delivery_channel": "telegram", "owner_id": "initial",
               "user_id": "telegram-user", "chat_id": "other-chat"}
        with patch.object(telegram_links, "resolve_telegram_owner", return_value="initial"):
            self.assertFalse(telegram_links.is_authorized_telegram_job(job, "initial"))

    def test_web_job_cannot_gain_plan_change_permission(self):
        job = {"id": "web-job", "delivery_channel": "web", "owner_id": "owner-a",
               "chat_id": None, "plan_id": "plan-a", "requested_change_proposal": True,
               "text": "cambia mi plan"}
        class Repository:
            def read_plan(self, plan_id):
                return {"id": plan_id, "owner_id": "owner-a", "revision": 1}
        with tempfile.TemporaryDirectory() as tmp, patch.object(store, "DATABASE_URL", None), \
             patch.object(store, "AI_JOBS_FILE", Path(tmp) / "jobs.json"), \
             patch.object(store, "DATA_DIR", Path(tmp)), \
             patch.object(store, "FileProposalRepository", return_value=Repository()):
            store.save_ai_jobs_file([job])
            result = store.prepare_proposal_context(job, {"training_plan"})
            saved = store.load_ai_jobs_file()[0]
        self.assertFalse(result["change_proposal_allowed_now"])
        self.assertFalse(saved["proposal_execution_allowed"])

    def test_file_telegram_job_keeps_chat_destination_and_linked_owner(self):
        with tempfile.TemporaryDirectory() as tmp, patch.object(store, "DATABASE_URL", None), \
             patch.object(store, "DATA_DIR", Path(tmp)), \
             patch.object(store, "AI_JOBS_FILE", Path(tmp) / "jobs.json"), \
             patch.object(store, "load_active_training_plan", return_value=None) as plan:
            job = store.create_ai_job("chat-99", "analiza mi carrera", user_id="42", owner_id="owner-a")
        plan.assert_called_once_with("owner-a")
        self.assertEqual(job["chat_id"], "chat-99")
        self.assertEqual(job["owner_id"], "owner-a")
        self.assertEqual(job["delivery_channel"], "telegram")

    def test_web_job_of_initial_owner_uses_owner_without_chat_id(self):
        job = {"id": "web-job", "delivery_channel": "web", "owner_id": "owner-a",
               "chat_id": None, "text": "analiza mi semana", "status": "running"}
        with patch.object(main, "require_sync_secret"), patch.object(main, "settings", replace(main.settings, web_sync_owner_id="owner-a")), \
             patch.object(main, "claim_next_ai_job", return_value=job), \
             patch.object(main, "load_sync", return_value={"payload": {"summary": {"activities": []}}}), \
             patch.object(main, "load_profile", return_value=None), \
             patch.object(main, "load_checkins", return_value=[]), \
             patch.object(main, "load_sync_history", return_value=[]), \
             patch.object(main, "load_wattwise", return_value=None), \
             patch.object(main, "load_strength_state", return_value=None), \
             patch.object(main, "load_lab_tests", return_value=[]), \
             patch.object(main, "prepare_proposal_context", return_value={"training_plan": None, "change_proposal_allowed_now": False}), \
             patch.object(main, "build_ai_brief", return_value="brief") as brief:
            result = main.next_ai_job()
        self.assertEqual(result["job"]["owner_id"], "owner-a")
        self.assertEqual(result["context"]["strength_owner_id"], "owner-a")
        self.assertIsNone(result["job"]["chat_id"])
        self.assertEqual(brief.call_args.args[7], "owner-a")

    def test_web_job_without_bound_plan_gets_active_goal_plan(self):
        job = {"id": "web-job", "delivery_channel": "web", "owner_id": "owner-a",
               "chat_id": None, "text": "cumplo el plan?", "status": "running"}
        active = {"id": "p1", "goal_plan": {"macro": []}, "sessions": [{"date": "2026-12-18", "title": "Carrera suave"}]}
        with patch.object(main, "require_sync_secret"), patch.object(main, "settings", replace(main.settings, web_sync_owner_id="owner-a")), \
             patch.object(main, "claim_next_ai_job", return_value=job), \
             patch.object(main, "load_sync", return_value={"payload": {"summary": {"activities": []}}}), \
             patch.object(main, "load_profile", return_value=None), \
             patch.object(main, "load_checkins", return_value=[]), \
             patch.object(main, "load_sync_history", return_value=[]), \
             patch.object(main, "load_wattwise", return_value=None), \
             patch.object(main, "load_strength_state", return_value=None), \
             patch.object(main, "load_lab_tests", return_value=[]), \
             patch.object(main, "prepare_proposal_context", return_value={"training_plan": None, "change_proposal_allowed_now": False}), \
             patch.object(main, "load_active_training_plan", return_value=active) as load_plan, \
             patch.object(main, "build_ai_brief", return_value="brief"):
            result = main.next_ai_job()
        load_plan.assert_called_once_with("owner-a")
        self.assertEqual(result["context"]["training_plan"], active)
        self.assertFalse(result["context"]["change_proposal_allowed_now"])

    def test_web_job_of_other_owner_is_rejected_before_global_reads(self):
        job = {"id": "other-web", "delivery_channel": "web", "owner_id": "owner-b",
               "chat_id": None, "text": "PRIVATE", "status": "running"}
        with patch.object(main, "require_sync_secret"), patch.object(main, "settings", replace(main.settings, web_sync_owner_id="owner-a")), \
             patch.object(main, "claim_next_ai_job", return_value=job), \
             patch.object(main, "load_sync") as load_sync:
            with self.assertRaises(HTTPException):
                main.next_ai_job()
        load_sync.assert_not_called()
