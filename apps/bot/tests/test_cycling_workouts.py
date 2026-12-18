import struct
import unittest
import xml.etree.ElementTree as ET

from app import web_training_plans
from app.planning import workouts


def session(**values):
    base = {"id": "s1", "date": "2027-01-12", "sport": "cycling", "session_type": "quality", "status": "planned",
            "title": "Umbral", "description": "3×12 min a umbral. Potencia objetivo: 228–253 W.",
            "duration_min": 75, "estimated_load": 90}
    base.update(values)
    return base


def total(blocks):
    return sum(b["duration_s"] for b in workouts.flatten(blocks))


class StepsTests(unittest.TestCase):
    def test_steps_fill_the_session_and_keep_the_main_set(self):
        for title, kind, minutes, on, reps in [
            ("Umbral", "quality", 75, 0.95, 3), ("VO2máx", "quality", 75, 1.12, 5), ("Tempo", "quality", 75, 0.82, 3),
            ("Específico de carrera", "quality", 75, 0.91, 4), ("Recordatorio de intensidad", "quality", 60, 0.95, 3),
            ("Activación pre-carrera", "openers", 45, 0.90, 3),
        ]:
            with self.subTest(title=title):
                blocks = workouts.steps(session(title=title, session_type=kind, duration_min=minutes))
                self.assertEqual(total(blocks), minutes * 60)
                repeat = next(b for b in blocks if "repeat" in b)
                self.assertEqual((repeat["repeat"], repeat["steps"][0]["low"]), (reps, on))

    def test_easy_and_long_rides(self):
        easy = workouts.steps(session(title="Rodaje suave", session_type="easy", duration_min=60))
        self.assertEqual([b["kind"] for b in easy], ["warmup", "steady", "cooldown"])
        self.assertEqual(total(easy), 3600)
        tempo = workouts.steps(session(title="Fondo largo con tempo", session_type="long", duration_min=240,
                                       description="Fondo en zona 2 con 2–3 bloques de 20 min en tempo (zona 3)."))
        kinds = [b.get("kind", "repeat") for b in tempo]
        self.assertEqual(kinds, ["warmup", "steady", "repeat", "steady", "cooldown"])
        final = workouts.steps(session(title="Fondo específico", session_type="long", duration_min=270,
                                       description="Fondo en zona 2 y, en la última hora, 30–40 min a 80–85 % del FTP."))
        self.assertEqual(final[-2]["low"], 0.83)

    def test_ftp_test_has_a_free_20_minutes(self):
        blocks = workouts.flatten(workouts.steps(session(title="Test de FTP (20 min)", session_type="ftp_test",
                                                         duration_min=70)))
        free = [b for b in blocks if b["kind"] == "freeride"]
        self.assertEqual([b["duration_s"] for b in free], [1200])
        self.assertEqual(sum(b["duration_s"] for b in blocks), 4200)

    def test_main_set_that_does_not_fit_shortens_recoveries_and_drops_surges(self):
        s = session(title="Específico en subida", duration_min=75,
                    description="3×20 min en subida, con cambios de ritmo de 30 s al 120 % (repechos).")
        blocks = workouts.steps(s)
        repeats = [b for b in blocks if "repeat" in b]
        self.assertEqual(len(repeats), 1)
        self.assertEqual(repeats[0]["steps"][1]["duration_s"], 180)
        roomy = workouts.steps(session(title="Específico de carrera", duration_min=90,
                                       description="4×10 min con cambios de ritmo de 30 s al 120 %."))
        self.assertEqual(len([b for b in roomy if "repeat" in b]), 2)

    def test_only_cycling_sessions_other_than_races_are_exportable(self):
        self.assertIsNone(workouts.view(session(sport="running")))
        self.assertIsNone(workouts.view(session(session_type="race")))
        self.assertIsNotNone(workouts.view(session(session_type="whatever", intensity="moderate")))


class EnvironmentTests(unittest.TestCase):
    def test_indoor_keeps_load_and_intervals_and_shortens_steady_time(self):
        easy = session(title="Rodaje suave", session_type="easy", duration_min=60, estimated_load=38)
        self.assertEqual(workouts.indoor_minutes(easy), 48)
        umbral = session(duration_min=75)
        fixed = workouts.fixed_seconds(umbral) / 60
        self.assertEqual(fixed, 51)
        self.assertEqual(workouts.indoor_minutes(umbral), round(51 + 24 * 0.8))
        test = session(title="Test de FTP (20 min)", session_type="ftp_test", duration_min=70)
        self.assertEqual(workouts.indoor_minutes(test), 70)
        v = workouts.variants(easy)
        self.assertEqual(v["outdoor"]["estimated_load"], v["indoor"]["estimated_load"])

    def test_indoor_steps_keep_the_same_main_set(self):
        umbral = session(duration_min=75)
        outdoor = [b for b in workouts.steps(umbral) if "repeat" in b]
        indoor = [b for b in workouts.steps(umbral, workouts.indoor_minutes(umbral)) if "repeat" in b]
        self.assertEqual(outdoor, indoor)

    def test_long_indoor_ride_warns(self):
        long = session(title="Fondo largo", session_type="long", duration_min=270, description="Fondo continuo.")
        self.assertIn("warning", workouts.variants(long)["indoor"])
        self.assertNotIn("warning", workouts.variants(session(duration_min=75))["indoor"])

    def test_apply_environment_round_trip(self):
        doc = {"title": "Rodaje suave", "description": "Zona 1–2.", "duration_min": 90, "estimated_load": 58}
        ctx = {"sport": "cycling", "session_type": "easy"}
        indoor = workouts.apply_environment({**doc, **ctx}, "indoor")
        self.assertEqual((indoor["environment"], indoor["duration_min"], indoor["outdoor_duration_min"]), ("indoor", 72, 90))
        self.assertEqual(indoor["estimated_load"], 58)
        back = workouts.apply_environment(indoor, "outdoor")
        self.assertEqual((back["environment"], back["duration_min"]), ("outdoor", 90))
        again = workouts.apply_environment(workouts.apply_environment(indoor, "indoor"), "indoor")
        self.assertEqual(again["duration_min"], 72)
        with self.assertRaises(ValueError):
            workouts.apply_environment(doc, "zwift")

    def test_view_follows_the_selected_environment(self):
        indoor = workouts.apply_environment(session(title="Rodaje suave", session_type="easy", duration_min=60), "indoor")
        v = workouts.view(indoor, 253)
        self.assertEqual((v["environment"], v["total_s"], v["ftp"]), ("indoor", 48 * 60, 253))
        self.assertEqual(v["variants"]["outdoor"]["duration_min"], 60)
        self.assertTrue(all(p["zone"].startswith("z") for p in v["profile"]))


class ExportTests(unittest.TestCase):
    def test_zwo(self):
        root = ET.fromstring(workouts.export(session(), "zwo"))
        self.assertEqual(root.findtext("sportType"), "bike")
        self.assertEqual(root.findtext("name"), "Umbral (exterior)")
        intervals = root.find("workout").find("IntervalsT")
        self.assertEqual((intervals.get("Repeat"), intervals.get("OnDuration"), intervals.get("OnPower")), ("3", "720", "0.95"))
        seconds = 0
        for item in root.find("workout"):
            reps = int(item.get("Repeat", 1))
            seconds += reps * (int(item.get("OnDuration", 0)) + int(item.get("OffDuration", 0))) if "Repeat" in item.attrib \
                else int(item.get("Duration"))
        self.assertEqual(seconds, 75 * 60)
        indoor = ET.fromstring(workouts.export(session(), "zwo", "indoor"))
        self.assertEqual(indoor.findtext("name"), "Umbral (rodillo)")

    def test_mrc(self):
        text = workouts.export(session(), "mrc").decode("ascii")
        self.assertIn("MINUTES PERCENT", text)
        rows = [line.split("\t") for line in text.split("[COURSE DATA]")[1].split("[END")[0].strip().splitlines()]
        self.assertEqual(float(rows[-1][0]), 75.0)
        self.assertIn(["15.00", "95"], rows)

    def test_fit_is_a_valid_workout_file(self):
        data = workouts.export(session(), "fit", "indoor")
        size, protocol, profile, data_size, tag = struct.unpack("<BBHI4s", data[:12])
        self.assertEqual((size, tag), (14, b".FIT"))
        self.assertEqual(data_size, len(data) - 16)
        self.assertEqual(workouts.fit_crc(data[:12]), struct.unpack("<H", data[12:14])[0])
        self.assertEqual(workouts.fit_crc(data[:-2]), struct.unpack("<H", data[-2:])[0])
        self.assertEqual(workouts.fit_crc(data), 0)
        self.assertIn("Umbral (rodillo)".encode(), data)
        try:
            import fitdecode
        except ImportError:
            return
        import io
        found = []
        with fitdecode.FitReader(io.BytesIO(data), check_crc=fitdecode.CrcCheck.RAISE) as reader:
            for frame in reader:
                if isinstance(frame, fitdecode.FitDataMessage):
                    found.append((frame.name, {f.name: f.value for f in frame.fields}))
        workout = next(v for n, v in found if n == "workout")
        self.assertEqual((workout["sport"], workout["sub_sport"]), ("cycling", "indoor_cycling"))
        steps = [v for n, v in found if n == "workout_step"]
        self.assertEqual(workout["num_valid_steps"], len(steps))
        repeat = next(s for s in steps if s["duration_type"] == "repeat_until_steps_cmplt")
        self.assertEqual(repeat["repeat_steps"], 3)
        umbral = next(s for s in steps if s["wkt_step_name"] == "Umbral")
        self.assertEqual((umbral["custom_target_power_low"], umbral["custom_target_power_high"]), (92, 98))

    def test_export_rejects_bad_input(self):
        for args in [(session(), "gpx"), (session(), "zwo", "zwift"), (session(sport="running"), "zwo")]:
            with self.assertRaises(ValueError):
                workouts.export(*args)

    def test_file_name_is_ascii(self):
        self.assertEqual(workouts.file_name(session(title="Específico en subida"), "zwo"),
                         "2027-01-12-especifico-en-subida.zwo")


class ProjectionTests(unittest.TestCase):
    def test_plan_projection_adds_workout_to_cycling_sessions_only(self):
        plan = {"id": "p", "start_date": "2027-01-11", "end_date": "2027-01-17", "goal_plan": {"cycling": {"ftp": 253}},
                "sessions": [session(), session(id="s2", sport="running", title="Carrera suave", session_type="easy")]}
        projected = web_training_plans._project_plan(plan)
        bike, run = projected["plan"]["sessions"]
        self.assertEqual(bike["workout"]["ftp"], 253)
        self.assertEqual(bike["workout"]["environment"], "outdoor")
        self.assertNotIn("workout", run)


if __name__ == "__main__":
    unittest.main()


class IntervalsStateTests(unittest.TestCase):
    def test_marker_follows_the_stored_hash(self):
        from app import intervals_workouts
        s = session()
        self.assertIsNone(web_training_plans._intervals_state(s))
        digest = intervals_workouts.body_hash(intervals_workouts.event_body(s))
        self.assertEqual(web_training_plans._intervals_state({**s, "intervals_event_id": "9", "intervals_hash": digest}), "sent")
        indoor = workouts.apply_environment({**s, "intervals_event_id": "9", "intervals_hash": digest}, "indoor")
        self.assertEqual(web_training_plans._intervals_state(indoor), "updating")
        plan = {"id": "p", "start_date": "2027-01-11", "end_date": "2027-01-17",
                "sessions": [{**s, "intervals_event_id": "9", "intervals_hash": digest}]}
        self.assertEqual(web_training_plans._project_plan(plan)["plan"]["sessions"][0]["workout"]["intervals"], "sent")


class FtpSourceTests(unittest.TestCase):
    def test_source_is_shown_and_old_plans_are_flagged(self):
        base = {"id": "p", "start_date": "2027-01-11", "end_date": "2027-01-17", "sessions": [session()]}
        new = web_training_plans._project_plan({**base, "goal_plan": {"ftp": 253, "cycling": {"ftp": 253, "ftp_source": "best_20min"}}})
        self.assertEqual(new["plan"]["sessions"][0]["workout"]["ftp_source"], "mejor 20 min × 0,95")
        old = web_training_plans._project_plan({**base, "goal_plan": {"ftp": 308}})
        workout = old["plan"]["sessions"][0]["workout"]
        self.assertEqual((workout["ftp"], workout["ftp_source"]), (308, "del perfil (plan anterior a las reglas de ciclismo)"))
