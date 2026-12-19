"""Stage 7 strength log: RIR per set, weight per hand, plan session in Telegram and the web log."""
from __future__ import annotations

import unittest
from unittest.mock import patch

from fastapi.testclient import TestClient

from app import main
from app import strength as log

ORIGIN = "https://coach.example.test"
PLAN_SESSION = {
    "id": "ps-1", "date": "2026-12-19", "sport": "strength", "title": "Fuerza · prensa y gemelo", "duration_min": 20,
    "strength": {"exercises": [
        {"id": "prensa", "name": "Prensa", "role": "main", "sets": 3, "reps": [4, 6], "rir": [2, 3],
         "load_text": "100 kg"},
        {"id": "gemelo", "name": "Elevación de talones de pie", "role": "accessory", "sets": 2, "reps": [8, 12],
         "rir": [2, 3], "load_text": "elige un peso"},
    ], "omitted": ["Sin saltos esta semana: sin experiencia con saltos."]},
}


class ParserTests(unittest.TestCase):
    def test_rir_per_set_and_per_hand(self):
        entry = log.parse_strength_entry("add sentadilla goblet 12kg por mano 3x10 rir 3/2/1 domino", "plan")
        self.assertEqual(entry["variant_id"], "sentadilla_goblet")
        self.assertEqual(entry["reps"], [10, 10, 10])
        self.assertEqual(entry["rir_sets"], [3, 2, 1])
        self.assertEqual((entry["rir"], entry["rir_scope"]), (1, "per_set"))
        self.assertTrue(entry["per_hand"])
        self.assertTrue(entry["mastered"])

    def test_single_rir_with_uneven_sets_is_ambiguous(self):
        entry = log.parse_strength_entry("add prensa 100kg 8/7/6 rir2", "A")
        self.assertIsNone(entry["rir_scope"])
        entry = log.parse_strength_entry("add prensa 100kg 3x8 rir2", "A")
        self.assertEqual(entry["rir_scope"], "last")

    def test_discomfort_marks_not_tolerated(self):
        entry = log.parse_strength_entry("add zancada 20kg 2x8 rir2 molesta", "B")
        self.assertIs(entry["tolerated"], False)

    def test_circuits_still_work(self):
        entry = log.parse_strength_entry("add sentadilla 60kg 2x8 rir2", "A")
        self.assertEqual(entry["exercise_id"], "sentadilla")


class TelegramPlanTests(unittest.TestCase):
    def test_today_and_start_with_targets(self):
        text, state, changed = log.handle_strength_command("hoy", None, None, "u1", plan_session=PLAN_SESSION)
        self.assertIn("Prensa: 3x4-6, RIR 2-3, 100 kg", text)
        self.assertFalse(changed)
        text, state, changed = log.handle_strength_command("iniciar", None, state, "u1", plan_session=PLAN_SESSION)
        self.assertTrue(changed)
        _text, state, _ = log.handle_strength_command("add prensa 100kg 3x6 rir 3/2/2", None, state, "u1",
                                                      plan_session=PLAN_SESSION)
        entry = state["active_sessions"]["u1"]["entries"][0]
        self.assertEqual(entry["target"]["reps_high"], 6)
        _text, state, _ = log.handle_strength_command("fin", None, state, "u1")
        self.assertEqual(state["sessions"][-1]["plan_date"], "2026-12-19")
        text, state, changed = log.handle_strength_command("piernas si", None, state, "u1")
        self.assertTrue(state["sessions"][-1]["feedback"]["legs_heavy_key"])

    def test_no_plan_today(self):
        text, _state, changed = log.handle_strength_command("iniciar", None, None, "u1")
        self.assertIn("no tienes fuerza", text.lower())
        self.assertFalse(changed)


class WebLogTests(unittest.TestCase):
    def test_record_only_confirmed_and_once_per_plan_session(self):
        payload = {"entries": [{"variant_id": "prensa", "weight_kg": 100, "reps": [6, 6, 5], "rir_sets": [3, 2, 1],
                                "mastered": True, "tolerated": True},
                               {"variant_id": "gemelo", "reps": [], "weight_kg": None}]}
        state, session = log.record_web_session(None, "u1", payload, PLAN_SESSION)
        self.assertEqual(len(session["entries"]), 1)
        self.assertEqual(session["entries"][0]["target"]["reps_low"], 4)
        self.assertEqual(session["plan_date"], "2026-12-19")
        with self.assertRaises(log.StrengthInputError):
            log.record_web_session(state, "u1", payload, PLAN_SESSION)

    def test_validation(self):
        for bad in ({"date": "x", "entries": []}, {"date": "2026-12-19", "entries": []},
                    {"date": "2026-12-19", "entries": [{"variant_id": "prensa", "reps": [6, 6], "rir_sets": [2]}]},
                    {"date": "2026-12-19", "entries": [{"variant_id": "prensa", "reps": [6], "weight_kg": 900}]}):
            with self.assertRaises(log.StrengthInputError):
                log.record_web_session(None, "u1", bad)

    def test_feedback_only_on_own_session(self):
        state, session = log.record_web_session(None, "u1", {"date": "2026-12-19",
                                                             "entries": [{"variant_id": "prensa", "reps": [5]}]})
        state, updated = log.set_session_feedback(state, "u1", session["id"], {"soreness_limits": True})
        self.assertTrue(updated["feedback"]["soreness_limits"])
        with self.assertRaises(log.StrengthInputError):
            log.set_session_feedback(state, "u2", session["id"], {"soreness_limits": True})


class ProfileFieldTests(unittest.TestCase):
    def test_strength_profile_fields(self):
        from app import web_profile
        update = web_profile.validate_update({
            "strength_load_experience": "algo", "strength_equipment": ["mancuernas", "bandas"],
            "strength_dumbbells_kg": [10, 8, 12], "strength_session_minutes": 20, "strength_same_day_ok": True,
            "strength_limitations": [{"type": "sintomas", "zone": "rodilla"},
                                     {"type": "restriccion", "movement": "carga_espalda", "note": "fisio"}]})
        self.assertEqual(update["strength_equipment"], ["bandas", "mancuernas"])
        self.assertEqual(update["strength_dumbbells_kg"], [8.0, 10.0, 12.0])
        self.assertEqual(update["strength_session_minutes"], 20)
        for bad in ({"strength_session_minutes": 25}, {"strength_equipment": ["pesas"]},
                    {"strength_limitations": [{"type": "sintomas"}]}, {"strength_same_day_ok": "si"}):
            with self.assertRaises(web_profile.ProfileInputError):
                web_profile.validate_update(bad)


class RouteTests(unittest.TestCase):
    def setUp(self):
        self.saved = {"active_sessions": {}, "sessions": []}
        self.enterContext(patch.object(main, "settings", type("Settings", (), {
            "web_enabled": True, "web_public_origin": ORIGIN, "web_sync_owner_id": "owner-a",
            "web_trusted_proxy_ips": "",
        })()))
        self.enterContext(patch.object(main, "load_strength_state", side_effect=lambda: self.saved))
        self.enterContext(patch.object(main, "save_strength_state", side_effect=lambda doc: self.saved.update(doc)))
        self.enterContext(patch.object(main, "load_active_training_plan",
                                       return_value={"sessions": [dict(PLAN_SESSION)]}))
        self.client = TestClient(main.app, base_url=ORIGIN)
        self.addCleanup(self.client.close)
        main.app.dependency_overrides[main.require_web_account] = lambda: {"owner_id": "owner-a"}
        self.addCleanup(main.app.dependency_overrides.clear)

    def test_record_list_and_feedback(self):
        response = self.client.post("/api/web/strength/sessions", headers={"Origin": ORIGIN}, json={
            "plan_session_id": "ps-1", "entries": [{"variant_id": "prensa", "weight_kg": 100, "reps": [6, 6, 6],
                                                    "rir": 2, "per_hand": False}]})
        self.assertEqual(response.status_code, 200, response.text)
        session_id = response.json()["session"]["id"]
        listed = self.client.get("/api/web/strength/sessions").json()["sessions"]
        self.assertEqual(listed[0]["id"], session_id)
        response = self.client.patch(f"/api/web/strength/sessions/{session_id}/feedback", headers={"Origin": ORIGIN},
                                     json={"legs_heavy_key": True})
        self.assertEqual(response.status_code, 200, response.text)
        self.assertEqual(self.client.post("/api/web/strength/sessions", headers={"Origin": ORIGIN},
                                          json={"plan_session_id": "nope", "entries": []}).status_code, 404)

    def test_other_owner_sees_nothing(self):
        self.client.post("/api/web/strength/sessions", headers={"Origin": ORIGIN},
                         json={"date": "2026-12-19", "entries": [{"variant_id": "prensa", "reps": [5]}]})
        main.app.dependency_overrides[main.require_web_account] = lambda: {"owner_id": "owner-b"}
        self.assertEqual(self.client.get("/api/web/strength/sessions").json()["sessions"], [])


if __name__ == "__main__":
    unittest.main()
