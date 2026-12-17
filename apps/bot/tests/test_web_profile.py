"""Web profile: personal data, effort tests uploaded from the web and connected platforms."""
from __future__ import annotations

import io
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from fastapi.testclient import TestClient

from app import main, store, web_profile

ORIGIN = "https://coach.example.test"


def docx_bytes(lines: list[str]) -> bytes:
    from docx import Document

    document = Document()
    for line in lines:
        document.add_paragraph(line)
    buffer = io.BytesIO()
    document.save(buffer)
    return buffer.getvalue()


SYNC = {
    "received_at": "2026-12-17T20:00:00+00:00",
    "payload": {
        "activity_provider_status": {
            "garmin": {"status": "ok", "last_success_at": "2026-12-17T19:59:00+00:00"},
            "strava": {"status": "disabled"},
            "intervals": {"status": "api_error", "last_success_at": "2026-12-16T10:00:00+00:00"},
        },
        "providers": {"activity_order": ["garmin", "intervals", "zepp", "strava"]},
        "wellness": {
            "provider_status": {"zepp": {"status": "ok", "last_success_at": "2026-12-17T19:58:00+00:00"}},
            "effective": {"date": "2026-12-17", "resting_hr": {"value": 48, "source": "zepp"}},
        },
        "physiology": {"cycling_ftp": {"ftp": 329, "date": "2026-12-01"},
                       "lactate_threshold": {"heart_rate": 168},
                       "max_metrics": {"vo2max_running": 52}},
    },
}


class ProfileLogicTests(unittest.TestCase):
    def test_validate_update_bounds_and_clearing(self):
        self.assertEqual(web_profile.validate_update({"ftp": "281", "weight_kg": "71,46", "notes": " "}),
                         {"ftp": 281, "weight_kg": 71.5, "notes": None})
        for bad in ({"ftp": 2000}, {"age": True}, {"sex": "x"}, {"running_threshold_pace": "4.30"},
                    {"owner": "b"}, {}):
            with self.assertRaises(web_profile.ProfileInputError):
                web_profile.validate_update(bad)

    def test_apply_update_keeps_coach_fields_and_unwraps(self):
        document = {"updated_at": "x", "profile": {"marathon_goal": "3:40:00", "ftp": 250, "raw": "/perfil ftp 250"}}
        profile = web_profile.apply_update(document, {"ftp": 281, "weight_kg": None}, "owner-a")
        self.assertEqual(profile, {"marathon_goal": "3:40:00", "ftp": 281, "user_id": "owner-a"})

    def test_platforms_and_device_values(self):
        view = {p["id"]: p for p in web_profile.platforms(SYNC)}
        self.assertEqual(view["garmin"]["status"], "connected")
        self.assertEqual(view["garmin"]["priority"], 1)
        self.assertEqual(view["zepp"]["data"], ["wellness"])
        self.assertEqual(view["intervals"]["status"], "error")
        self.assertEqual(view["strava"]["status"], "not_connected")
        values = web_profile.device_values(SYNC)
        self.assertEqual(values["ftp"], {"value": 329, "source": "garmin", "date": "2026-12-01"})
        self.assertEqual(values["resting_hr"]["source"], "zepp")
        self.assertEqual(values["vo2max"]["value"], 52)
        self.assertEqual(web_profile.platforms(None)[0]["status"], "not_connected")

    def test_lab_test_overrides_are_validated(self):
        lab = {"profile_update": {"vt1_hr": 140, "running_threshold_pace": "4:35"}}
        self.assertEqual(web_profile.lab_test_update(lab, {"vt1_hr": "142"}),
                         {"vt1_hr": 142, "running_threshold_pace": "4:35"})
        with self.assertRaises(web_profile.ProfileInputError):
            web_profile.lab_test_update(lab, {"vt1_hr": 400})
        with self.assertRaises(web_profile.ProfileInputError):
            web_profile.lab_test_update({"profile_update": {}})


class ProfileRouteTests(unittest.TestCase):
    def setUp(self):
        tmp = Path(self.enterContext(tempfile.TemporaryDirectory()))
        for name, value in (("DATABASE_URL", None), ("DATA_DIR", tmp), ("PROFILE_FILE", tmp / "profile.json"),
                            ("LAB_TESTS_FILE", tmp / "lab_tests.json"), ("STATE_FILE", tmp / "state.json")):
            if hasattr(store, name):
                self.enterContext(patch.object(store, name, value))
        self.enterContext(patch.object(main, "load_sync", return_value=SYNC))
        self.enterContext(patch.object(main, "settings", type("Settings", (), {
            "web_enabled": True, "web_public_origin": ORIGIN, "web_sync_owner_id": "owner-a",
            "web_trusted_proxy_ips": "",
        })()))
        self.enterContext(patch.object(main.web_auth, "DATABASE_URL", "postgresql://unused"))
        self.client = TestClient(main.app, base_url=ORIGIN)
        self.addCleanup(self.client.close)
        self.account = {"owner_id": "owner-a", "email": "me@example.test"}
        main.app.dependency_overrides[main.require_web_account] = lambda: self.account
        self.addCleanup(main.app.dependency_overrides.clear)

    def test_unauthenticated_and_other_owner(self):
        main.app.dependency_overrides.clear()
        self.assertEqual(self.client.get("/api/web/profile").status_code, 401)
        main.app.dependency_overrides[main.require_web_account] = lambda: {"owner_id": "owner-b"}
        self.assertEqual(self.client.get("/api/web/profile").status_code, 404)

    def test_edit_profile(self):
        body = self.client.get("/api/web/profile").json()
        self.assertEqual(body["profile"], {})
        self.assertEqual(body["email"], "me@example.test")
        self.assertEqual(len(body["upcoming_platforms"]), 6)
        saved = self.client.patch("/api/web/profile", json={"name": "Carlos", "ftp": 281, "sex": "hombre"}).json()
        self.assertEqual(saved["profile"], {"name": "Carlos", "ftp": 281, "sex": "hombre"})
        self.assertEqual(store.load_profile()["profile"]["user_id"], "owner-a")
        self.assertEqual(self.client.patch("/api/web/profile", json={"ftp": 9}).status_code, 422)

    def test_upload_apply_and_discard_effort_test(self):
        data = docx_bytes(["Informe de prueba de esfuerzo", "FC maxima 188 lpm", "VT1 142 lpm 210 W",
                           "VT2 168 lpm 270 W", "VO2max 55,2 ml/kg/min"])
        uploaded = self.client.post("/api/web/profile/lab-tests", content=data, headers={
            "Content-Type": "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
            "X-File-Name": "prueba%20dic.docx"})
        self.assertEqual(uploaded.status_code, 200, uploaded.text)
        lab = uploaded.json()["lab_test"]
        self.assertEqual(lab["name"], "prueba dic.docx")
        self.assertEqual(lab["origin"], "web")
        self.assertEqual(lab["profile_update"]["vt1_hr"], 142)
        self.assertEqual(lab["profile_update"]["vt2_power"], 270)

        applied = self.client.post(f"/api/web/profile/lab-tests/{lab['id']}/apply",
                                   json={"values": {"vt1_hr": 144}}).json()
        self.assertEqual(applied["profile"]["vt1_hr"], 144)
        self.assertEqual(applied["profile"]["max_hr"], 188)
        self.assertEqual(applied["lab_tests"][0]["status"], "applied")
        self.assertEqual(store.load_profile()["profile"]["lab_test_id"], lab["id"])

        second = self.client.post("/api/web/profile/lab-tests", content=data,
                                  headers={"X-File-Name": "otra.docx"}).json()["lab_test"]
        after = self.client.post(f"/api/web/profile/lab-tests/{second['id']}/discard").json()
        self.assertEqual([t["id"] for t in after["lab_tests"]], [lab["id"]])
        self.assertEqual(self.client.post("/api/web/profile/lab-tests/nope/apply", json={}).status_code, 404)

    def test_upload_rejects_bad_files(self):
        self.assertEqual(self.client.post("/api/web/profile/lab-tests", content=b"hola",
                                          headers={"X-File-Name": "a.txt"}).status_code, 422)
        self.assertEqual(self.client.post("/api/web/profile/lab-tests", content=b"not a pdf",
                                          headers={"X-File-Name": "a.pdf"}).status_code, 422)
        with patch.object(main.web_lab_tests, "MAX_UPLOAD_BYTES", 10):
            self.assertEqual(self.client.post("/api/web/profile/lab-tests", content=b"x" * 20,
                                              headers={"X-File-Name": "a.pdf"}).status_code, 413)


if __name__ == "__main__":
    unittest.main()
