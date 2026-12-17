import os
import unittest
import uuid
from datetime import date
from pathlib import Path
from unittest import mock

import psycopg
from psycopg import sql

from app import events_catalog as ec

TODAY = date(2026, 12, 17)
MIGRATION = Path(__file__).resolve().parents[1] / "migrations" / "20261217_create_events_and_goals.sql"


class PureHelpersTests(unittest.TestCase):
    def test_normalize_strips_accents_and_punctuation(self):
        self.assertEqual(ec.normalize_text("  Castellón Gravel-Race  2027! "), "castellon gravel race 2027")

    def test_validate_event_minimal(self):
        event = ec.validate_event(
            {"name": "Castellón Gravel Race", "sports": "gravel", "start_date": "2027-02-21", "country": "es"},
            today=TODAY,
        )
        self.assertEqual(event["sports"], ["gravel"])
        self.assertEqual(event["country"], "ES")
        self.assertEqual(event["start_date"], date(2027, 2, 21))
        self.assertEqual(event["visibility"], "public")

    def test_validate_event_rejects_bad_input(self):
        base = {"name": "Millars Gran Fondo", "sports": ["cycling"], "start_date": "2027-03-14"}
        bad = [
            {**base, "name": "ab"},
            {**base, "sports": ["chess"]},
            {**base, "start_date": "14/03/2027"},
            {**base, "start_date": "2035-01-01"},
            {**base, "end_date": "2027-03-01"},
            {**base, "website": "javascript:alert(1)"},
            {**base, "country": "ESP"},
            {**base, "lat": 40.0},
            {**base, "courses": [{"name": "Largo", "distance_km": -5}]},
            {**base, "visibility": "secret"},
        ]
        for payload in bad:
            with self.subTest(payload=payload), self.assertRaises(ec.EventValidationError):
                ec.validate_event(payload, today=TODAY)

    def test_courses_are_cleaned(self):
        event = ec.validate_event({
            "name": "Millars UCI Gran Fondo", "sports": ["cycling"], "start_date": "2027-03-14",
            "courses": [{"name": "Gran Fondo", "distance_km": "152.44", "elevation_m": 2600}, {"name": "Medio"}],
        }, today=TODAY)
        self.assertEqual(event["courses"], [{"name": "Gran Fondo", "distance_km": 152.4, "elevation_m": 2600.0}, {"name": "Medio"}])

    def test_duplicate_score(self):
        existing = {"name": "Castellón Gravel Race", "start_date": date(2027, 2, 21), "country": "ES", "sports": ["gravel"]}
        same = {"name": "castellon gravel race 2027", "start_date": date(2027, 2, 21), "country": "ES", "sports": ["gravel"]}
        other_date = {**same, "start_date": date(2027, 3, 21)}
        other_race = {"name": "Maratón de Valencia", "start_date": date(2027, 2, 21), "country": "ES", "sports": ["running"]}
        self.assertGreaterEqual(ec.duplicate_score(same, existing), ec.DUPLICATE_THRESHOLD)
        self.assertEqual(ec.duplicate_score(other_date, existing), 0.0)
        self.assertLess(ec.duplicate_score(other_race, existing), ec.DUPLICATE_THRESHOLD)

    def test_validate_target(self):
        self.assertEqual(ec.validate_target(None), {"kind": "finish"})
        self.assertEqual(ec.validate_target({"kind": "time", "value": "3:40"}), {"kind": "time", "value": "3:40"})
        self.assertEqual(ec.validate_target({"kind": "power", "value": "250"}), {"kind": "power", "value": 250})
        for bad in ({"kind": "time", "value": "3h40"}, {"kind": "speed"}, {"kind": "position"}, "A"):
            with self.subTest(bad=bad), self.assertRaises(ec.EventValidationError):
                ec.validate_target(bad)


@unittest.skipUnless(os.getenv("STAGE4_TEST_DATABASE_URL"), "requires disposable PostgreSQL")
class EventsCatalogPostgresTests(unittest.TestCase):
    def setUp(self):
        base = os.environ["STAGE4_TEST_DATABASE_URL"]
        options = psycopg.conninfo.conninfo_to_dict(base)
        host = options.get("host") or ""
        if host not in {"127.0.0.1", "localhost", "::1"} and not host.startswith("/"):
            raise RuntimeError("Stage 4 tests require a local PostgreSQL")
        self.base_url = base
        self.schema = "stage4_" + uuid.uuid4().hex
        with psycopg.connect(base, autocommit=True) as conn:
            conn.execute(sql.SQL("CREATE SCHEMA {}").format(sql.Identifier(self.schema)))
        self.addCleanup(self._drop)
        url = psycopg.conninfo.make_conninfo(base, options=f"-csearch_path={self.schema}")
        patcher = mock.patch.object(ec, "DATABASE_URL", url)
        patcher.start()
        self.addCleanup(patcher.stop)
        self.url = url
        for _ in range(2):  # migration is re-runnable
            with psycopg.connect(url, autocommit=True) as conn:
                conn.execute(MIGRATION.read_text(encoding="utf-8"))

    def _drop(self):
        with psycopg.connect(self.base_url, autocommit=True) as conn:
            conn.execute(sql.SQL("DROP SCHEMA IF EXISTS {} CASCADE").format(sql.Identifier(self.schema)))

    def _castellon(self, **extra):
        return {"name": "Castellón Gravel Race", "sports": ["gravel"], "start_date": "2027-02-21",
                "country": "ES", "city": "Castellón", **extra}

    def test_create_search_and_duplicates(self):
        created = ec.create_event("carlos", self._castellon(courses=[{"name": "Largo", "distance_km": 110}]))
        self.assertTrue(created["created"])
        self.assertTrue(created["event"]["mine"])
        self.assertEqual(ec.search_events("ana", q="castellon")[0]["name"], "Castellón Gravel Race")
        self.assertEqual(ec.search_events("ana", q="CASTELLÓN gravel", sport="gravel", country="es")[0]["mine"], False)
        self.assertEqual(ec.search_events("ana", q="valencia"), [])
        again = ec.create_event("ana", {**self._castellon(), "name": "Castellon gravel race 2027"})
        self.assertFalse(again["created"])
        self.assertEqual(again["duplicates"][0]["id"], created["event"]["id"])
        forced = ec.create_event("ana", {**self._castellon(), "name": "Castellon gravel race 2027"}, force=True)
        self.assertTrue(forced["created"])

    def test_private_events_only_visible_to_creator(self):
        ec.create_event("carlos", self._castellon(visibility="private"))
        self.assertEqual(len(ec.search_events("carlos", q="castellon")), 1)
        self.assertEqual(ec.search_events("ana", q="castellon"), [])
        self.assertFalse(ec.create_event("carlos", self._castellon())["created"])
        self.assertTrue(ec.create_event("ana", self._castellon())["created"])

    def test_goal_lifecycle_and_export_queue(self):
        event = ec.create_event("carlos", self._castellon(courses=[{"name": "Largo", "distance_km": 110}]))["event"]
        goal = ec.create_goal("carlos", {"event_id": event["id"], "priority": "A", "course_name": "Largo",
                                         "target": {"kind": "time", "value": "4:30"}})
        self.assertEqual(goal["intervals_export"], "none")
        with self.assertRaises(ec.EventValidationError):
            ec.create_goal("carlos", {"event_id": event["id"]})
        with self.assertRaises(ec.EventValidationError):
            ec.update_goal("carlos", goal["id"], {"course_name": "Corto"})
        with self.assertRaises(ec.EventValidationError):
            ec.update_goal("carlos", goal["id"], {"export_to_intervals": "yes"})
        with self.assertRaises(ec.GoalNotFound):
            ec.update_goal("ana", goal["id"], {"priority": "B"})
        self.assertEqual(ec.pending_intervals_exports("carlos"), [])
        pending = ec.update_goal("carlos", goal["id"], {"export_to_intervals": True})
        self.assertEqual(pending["intervals_export"], "pending")
        self.assertEqual([g["id"] for g in ec.pending_intervals_exports("carlos")], [goal["id"]])
        done = ec.record_intervals_export("carlos", goal["id"], ok=True, intervals_event_id="12345")
        self.assertEqual((done["intervals_export"], done["intervals_event_id"]), ("exported", "12345"))
        with self.assertRaises(ec.EventValidationError):
            ec.record_intervals_export("carlos", goal["id"], ok=True, intervals_event_id="999")
        self.assertEqual(ec.update_goal("carlos", goal["id"], {"export_to_intervals": True})["intervals_export"], "exported")
        self.assertEqual(len(ec.list_goals("carlos")), 1)
        back = ec.import_intervals_race("carlos", {"id": "12345", "category": "RACE_B", "name": "Castellón Gravel Race",
                                                   "start_date_local": "2027-02-21T00:00:00", "sports": ["gravel"]})
        self.assertEqual((back["id"], back["priority"]), (goal["id"], "B"))
        self.assertEqual(len(ec.list_goals("carlos")), 1)
        ec.update_goal("carlos", goal["id"], {"status": "cancelled"})
        self.assertEqual(ec.list_goals("carlos"), [])
        self.assertEqual(len(ec.list_goals("carlos", include_past=True)), 1)

    def test_update_own_event_fixes_course_and_keeps_goal(self):
        event = ec.create_event("carlos", self._castellon(courses=[{"name": "Largo", "distance_km": 1000}]))["event"]
        goal = ec.create_goal("carlos", {"event_id": event["id"], "course_name": "Largo"})
        fixed = ec.update_event("carlos", event["id"], {"courses": [{"name": "Largo", "distance_km": 100}]})
        self.assertEqual(fixed["courses"], [{"name": "Largo", "distance_km": 100.0}])
        self.assertEqual(fixed["name"], "Castellón Gravel Race")
        self.assertEqual(ec.list_goals("carlos")[0]["event"]["courses"][0]["distance_km"], 100.0)
        renamed = ec.update_event("carlos", event["id"], {"courses": [{"name": "Gran Fondo", "distance_km": 100}],
                                                          "name": "Castellón Gravel"})
        self.assertEqual(renamed["name"], "Castellón Gravel")
        self.assertEqual(ec.list_goals("carlos")[0]["course_name"], "Gran Fondo")
        self.assertEqual(ec.search_events("ana", q="castellon gravel")[0]["id"], event["id"])
        with self.assertRaises(ec.GoalNotFound):
            ec.update_event("ana", event["id"], {"name": "Hack"})
        with self.assertRaises(ec.EventValidationError):
            ec.update_event("carlos", event["id"], {"start_date": "2027-13-01"})
        self.assertEqual(goal["id"], ec.list_goals("carlos")[0]["id"])

    def test_private_event_of_other_user_cannot_be_goal(self):
        event = ec.create_event("ana", self._castellon(visibility="private"))["event"]
        with self.assertRaises(ec.GoalNotFound):
            ec.create_goal("carlos", {"event_id": event["id"]})

    def test_import_intervals_race_is_idempotent(self):
        race = {"id": 777, "category": "RACE_B", "name": "Millars UCI Gran Fondo", "start_date_local": "2027-03-14T00:00:00",
                "sports": ["cycling"], "shared_event_id": 42, "country": "ES"}
        first = ec.import_intervals_race("carlos", race)
        second = ec.import_intervals_race("carlos", {**race, "category": "RACE_A"})
        self.assertEqual(first["id"], second["id"])
        self.assertEqual(second["priority"], "A")
        self.assertEqual(second["intervals_export"], "exported")
        self.assertEqual(second["event"]["visibility"], "public")
        self.assertEqual(len(ec.search_events("ana", q="millars")), 1)
        private = ec.import_intervals_race("carlos", {**race, "id": 778, "shared_event_id": None, "name": "Entreno club"})
        self.assertEqual(private["event"]["visibility"], "private")
        self.assertEqual(ec.search_events("ana", q="entreno"), [])
        with self.assertRaises(ec.EventValidationError):
            ec.import_intervals_race("carlos", {**race, "category": "WORKOUT"})


if __name__ == "__main__":
    unittest.main()
