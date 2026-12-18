"""Cycling rules (Stage 6): docs/superpowers/specs/2026-12-18-cycling-training-rules.md, one test per rule."""
import unittest
from datetime import date, timedelta

from app import goal_planner as gp
from app.planning import cycling

TODAY = date(2026, 12, 18)


def goal(name="Castellón Gravel Race", when="2027-02-21", sports=("gravel",), courses=None, course_name=None,
         priority="A", target=None, gid="g1", end=None):
    event = {"name": name, "start_date": when, "sports": list(sports), "courses": courses or []}
    if end:
        event["end_date"] = end
    return {"id": gid, "priority": priority, "status": "active", "course_name": course_name,
            "target": target or {"kind": "finish"}, "event": event}


CASTELLON = goal(courses=[{"name": "Larga", "distance_km": 100, "elevation_m": 2700},
                          {"name": "Corta", "distance_km": 85, "elevation_m": 2100}], course_name="Larga")
MILLARS = goal("Millars UCI Gran Fondo", "2027-03-14", ("cycling",),
               [{"name": "Gran Fondo", "distance_km": 158, "elevation_m": 2200}], gid="g2")


def rides(best20=266, longest_min=180, count=12, power=True):
    out = []
    for i in range(count):
        day = TODAY - timedelta(days=2 + i * 3)
        out.append({"date": day.isoformat(), "sport": "cycling",
                    "duration_s": (longest_min if i == 0 else 90) * 60,
                    "normalized_power": 220 if power else None, "avg_power": 200 if power else None,
                    "best_20min_power": best20 if i == 1 else (230 if power else None)})
    return out


def wellness(ctl=63.0, atl=60.0):
    return {(TODAY - timedelta(days=i)).isoformat(): {"ctl": ctl, "atl": atl} for i in range(10)}


PROFILE = {"ftp": 308, "vt1_hr": 135, "vt2_hr": 165, "max_hr": 185, "resting_hr": 45}


def plan(goals=(CASTELLON, MILLARS), **kwargs):
    defaults = dict(today=TODAY, wellness_days=wellness(), profile=PROFILE, history=rides(),
                    availability=gp.Availability.from_payload({"weekly_hours": 9, "secondary_sessions": 3}))
    defaults.update(kwargs)
    return gp.build_goal_plan(list(goals), **defaults)


class CourseProfileTests(unittest.TestCase):
    def test_density_and_terrain(self):
        self.assertEqual(cycling.course_profile(CASTELLON)["density"], 27.0)
        self.assertEqual(cycling.course_profile(CASTELLON)["terrain"], "mountain")
        self.assertEqual(cycling.course_profile(MILLARS)["terrain"], "rolling")
        flat = goal(courses=[{"name": "Llano", "distance_km": 100, "elevation_m": 500}], sports=("cycling",))
        self.assertEqual(cycling.course_profile(flat)["terrain"], "flat")

    def test_chosen_course_or_longest_with_warning(self):
        self.assertEqual(cycling.course_profile(CASTELLON)["course"], "Larga")
        unchosen = dict(CASTELLON, course_name=None)
        profile = cycling.course_profile(unchosen)
        self.assertEqual(profile["course"], "Larga")
        self.assertIn("uso el más largo", profile["warnings"][0])

    def test_missing_elevation_is_flat_with_warning(self):
        profile = cycling.course_profile(goal(courses=[{"name": "X", "distance_km": 100}]))
        self.assertEqual(profile["terrain"], "flat")
        self.assertIn("añade el desnivel", profile["warnings"][0])

    def test_race_duration_by_kind_and_target(self):
        self.assertEqual(cycling.course_profile(CASTELLON)["race_minutes"], round((100 / 24 + 2.7 * 0.3) * 60))
        self.assertEqual(cycling.course_profile(MILLARS)["race_minutes"], round((158 / 30 + 2.2 * 0.3) * 60))
        mtb = goal(sports=("mtb",), courses=[{"name": "M", "distance_km": 72, "elevation_m": 0}])
        self.assertEqual(cycling.course_profile(mtb)["race_minutes"], 240)
        timed = dict(MILLARS, target={"kind": "time", "value": "5:30"})
        self.assertEqual(cycling.course_profile(timed)["race_minutes"], 330)

    def test_race_load_comes_from_duration(self):
        self.assertAlmostEqual(cycling.course_profile(MILLARS)["race_load"],
                               cycling.course_profile(MILLARS)["race_minutes"] / 60 * 0.5625 * 100, delta=1)

    def test_ultra_and_stage_races_are_not_supported(self):
        ultra = goal(sports=("cycling",), courses=[{"name": "U", "distance_km": 300, "elevation_m": 4000}])
        with self.assertRaises(cycling.UnsupportedRace):
            cycling.course_profile(ultra)
        stages = goal(courses=[{"name": "E", "distance_km": 80}], end="2027-02-23")
        with self.assertRaises(cycling.UnsupportedRace):
            cycling.course_profile(stages)
        with self.assertRaises(gp.PlanInputError):
            plan([ultra])


class FtpTests(unittest.TestCase):
    def test_requested_ftp_wins_without_warning(self):
        result = cycling.resolve_ftp(270, PROFILE, {"ftp": 253, "source": "best_20min", "best_20min": 266})
        self.assertEqual((result["ftp"], result["source"], result["warnings"], result["test"]), (270, "request", [], False))

    def test_profile_far_above_evidence_uses_evidence_and_tests(self):
        evidence = cycling.ftp_evidence(rides(), TODAY)
        self.assertEqual(evidence, {"ftp": 253, "source": "best_20min", "best_20min": 266.0})
        result = cycling.resolve_ftp(None, PROFILE, evidence)
        self.assertEqual((result["ftp"], result["test"]), (253, True))
        self.assertIn("Tu perfil dice 308 W", result["warnings"][0])
        self.assertIn("266 W", result["warnings"][0])

    def test_evidence_above_profile_uses_evidence(self):
        result = cycling.resolve_ftp(None, {"ftp": 240}, {"ftp": 260, "source": "best_20min", "best_20min": 274})
        self.assertEqual((result["ftp"], result["test"]), (260, False))
        self.assertIn("Has mejorado", result["warnings"][0])

    def test_close_values_keep_profile(self):
        result = cycling.resolve_ftp(None, {"ftp": 265}, {"ftp": 253, "source": "best_20min", "best_20min": 266})
        self.assertEqual((result["ftp"], result["source"], result["warnings"]), (265, "profile", []))

    def test_no_evidence_keeps_profile_silently(self):
        result = cycling.resolve_ftp(None, PROFILE, None)
        self.assertEqual((result["ftp"], result["warnings"]), (308, []))

    def test_intervals_eftp_is_preferred(self):
        history = rides()
        history[3]["rolling_ftp"] = 262
        self.assertEqual(cycling.ftp_evidence(history, TODAY)["source"], "intervals_eftp")

    def test_old_rides_are_not_evidence(self):
        old = [{"date": (TODAY - timedelta(days=120)).isoformat(), "sport": "cycling", "best_20min_power": 300}]
        self.assertIsNone(cycling.ftp_evidence(old, TODAY))

    def test_ftp_test_is_scheduled_and_thresholds_are_feasible(self):
        result = plan()
        self.assertEqual(result["goal_plan"]["ftp"], 253)
        self.assertTrue(result["goal_plan"]["cycling"]["ftp_test"])
        self.assertIn("ftp_test", [s["session_type"] for s in result["sessions"]])
        self.assertFalse([w for w in result["goal_plan"]["warnings"] if w.startswith("Revisión")])

    def test_mixed_goals_keep_profile_ftp(self):
        marathon = goal("Maratón", "2027-04-25", ("running",), gid="r1")
        result = plan([marathon])
        self.assertEqual(result["goal_plan"]["ftp"], 308)
        self.assertNotIn("cycling", result["goal_plan"])


class IntensityModeTests(unittest.TestCase):
    def test_hr_zones_from_lab_lactate_or_karvonen(self):
        self.assertEqual(cycling.hr_zones(PROFILE), {"vt1": 135, "vt2": 165, "source": "lab"})
        self.assertEqual(cycling.hr_zones({"lactate_hr": 160}), {"vt1": 141, "vt2": 160, "source": "lactate"})
        self.assertEqual(cycling.hr_zones({"max_hr": 185, "resting_hr": 45}),
                         {"vt1": 143, "vt2": 168, "source": "karvonen"})
        self.assertIsNone(cycling.hr_zones({}))

    def test_automatic_mode(self):
        zones = {"vt1": 135, "vt2": 165}
        self.assertEqual(cycling.choose_mode(None, 253, 5, zones), "power")
        self.assertEqual(cycling.choose_mode(None, 253, 0, zones), "hr")
        self.assertEqual(cycling.choose_mode(None, None, 0, None), "rpe")
        self.assertEqual(cycling.choose_mode("power", None, 0, zones), "hr")
        self.assertEqual(cycling.choose_mode("hr", 253, 5, None), "rpe")

    def test_heart_rate_plan_has_no_watts(self):
        result = plan(intensity_mode="hr")
        bike = [s for s in result["sessions"] if s["sport"] == "cycling"]
        self.assertTrue(bike)
        text = " ".join(s["description"] for s in bike)
        self.assertNotIn(" W.", text)
        self.assertNotIn("% FTP", text)
        self.assertIn("lpm", text)
        self.assertTrue(any("El pulso sube con el calor" in w for w in result["goal_plan"]["warnings"]))

    def test_feel_plan_uses_rpe(self):
        result = plan(intensity_mode="rpe", profile={})
        text = " ".join(s["description"] for s in result["sessions"] if s["sport"] == "cycling")
        self.assertIn("RPE", text)
        self.assertNotIn("lpm", text)

    def test_mode_does_not_change_load(self):
        loads = {mode: plan(intensity_mode=mode, ftp=253)["goal_plan"]["week_load_planned"] for mode in cycling.MODES}
        self.assertEqual(len(set(loads.values())), 1)

    def test_no_power_meter_rides_default_to_heart_rate(self):
        result = plan(history=rides(power=False))
        self.assertEqual(result["goal_plan"]["cycling"]["intensity_mode"], "hr")

    def test_invalid_mode_is_rejected(self):
        with self.assertRaises(gp.PlanInputError):
            plan(intensity_mode="watts")


class LongRideTests(unittest.TestCase):
    def test_start_progression_and_ceiling(self):
        macro = plan()["goal_plan"]["macro"]
        self.assertEqual(macro[0]["long_cap_min"], 180)  # longest ride of the last 8 weeks
        self.assertEqual(macro[1]["long_cap_min"], 195)
        ceiling = round(cycling.course_profile(CASTELLON)["race_minutes"] * 0.85)
        self.assertEqual(max(w["long_cap_min"] for w in macro), ceiling)
        recovery = next(i for i, w in enumerate(macro) if w["phase"] == "recovery")
        self.assertEqual(macro[recovery + 1]["long_cap_min"], macro[recovery]["long_cap_min"])

    def test_short_history_starts_at_two_hours(self):
        result = plan(history=rides(longest_min=60))
        self.assertEqual(result["goal_plan"]["cycling"]["long_start_min"], 120)

    def test_ceiling_is_capped_at_five_hours(self):
        long_race = goal(sports=("cycling",), courses=[{"name": "L", "distance_km": 220, "elevation_m": 3000}])
        self.assertEqual(plan([long_race])["goal_plan"]["cycling"]["long_ceiling_min"], 300)

    def test_long_ride_elevation_and_carbs(self):
        long = next(s for s in plan()["sessions"] if s["session_type"] == "long")
        self.assertIn("m de desnivel", long["description"])
        self.assertIn("60–90 g de hidratos", long["description"])

    def test_long_ride_share_of_hours(self):
        long = next(s for s in plan()["sessions"] if s["session_type"] == "long")
        self.assertLessEqual(long["duration_min"], 9 * 60 * cycling.LONG_SHARE)

    def test_rehearsal_weeks_before_taper_or_race(self):
        macro = plan()["goal_plan"]["macro"]
        flagged = [w["week_start"] for w in macro if w.get("rehearsal")]
        self.assertEqual(flagged, ["2027-02-01", "2027-02-08"])

    def test_rehearsal_session_text(self):
        ctx = cycling.context(CASTELLON, today=TODAY, profile=PROFILE, activities=rides(), requested_ftp=None,
                              requested_mode=None, weekly_hours=9)
        week = {"phase": "specific", "target_load": 540, "events": [], "long_cap_min": 250, "rehearsal": True}
        sessions = gp.week_sessions(week, date(2027, 2, 1), "bike", gp.Availability(weekly_hours=10), ctx.ftp,
                                    "normal", [], ctx=ctx)
        long = next(s for s in sessions if s["session_type"] == "long")
        self.assertEqual(long["title"], "Ensayo de carrera")
        # 250 min × 24 km/h × 0.85 × 27 m/km ≈ 2.300 m (under 100 % of the race in a rehearsal).
        self.assertIn("2.300 m", long["description"])


class TerrainSessionTests(unittest.TestCase):
    def ctx(self, course_goal):
        return cycling.context(course_goal, today=TODAY, profile=PROFILE, activities=rides(), requested_ftp=253,
                               requested_mode=None, weekly_hours=9)

    def sessions(self, course_goal, phase):
        week = {"phase": phase, "target_load": 540, "events": [], "long_cap_min": 240}
        return gp.week_sessions(week, date(2027, 1, 11), "bike", gp.Availability(weekly_hours=9), 253, "normal", [],
                                ctx=self.ctx(course_goal))

    def test_mountain_threshold_and_specific_on_climbs(self):
        build = " ".join(s["description"] for s in self.sessions(CASTELLON, "build") if s["session_type"] == "quality")
        self.assertIn("subidas de 10–15 min", build)
        specific = " ".join(s["description"] for s in self.sessions(CASTELLON, "specific") if s["session_type"] == "quality")
        self.assertIn("3×20 min en subida", specific)

    def test_gravel_surges_and_trail_easy_ride(self):
        sessions = self.sessions(CASTELLON, "specific")
        self.assertIn("cambios de ritmo de 30 s al 120 %", " ".join(s["description"] for s in sessions))
        easy = [s for s in sessions if s["session_type"] == "easy" and s["sport"] == "cycling"]
        self.assertTrue(any("por pista" in s["description"] for s in easy))

    def test_long_gran_fondo_specific_long_ride(self):
        long = next(s for s in self.sessions(MILLARS, "specific") if s["session_type"] == "long")
        self.assertIn("80–85 % del FTP", long["description"])

    def test_limited_history_has_no_vo2(self):
        ctx = cycling.context(CASTELLON, today=TODAY, profile=PROFILE, activities=rides(count=2), requested_ftp=253,
                              requested_mode=None, weekly_hours=9)
        self.assertTrue(ctx.limited_history)
        week = {"phase": "build", "target_load": 540, "events": [], "long_cap_min": 240}
        sessions = gp.week_sessions(week, date(2027, 1, 11), "bike", gp.Availability(weekly_hours=9), 253, "normal",
                                    [], ctx=ctx)
        self.assertNotIn("VO2máx", [s["title"] for s in sessions])


class TaperTests(unittest.TestCase):
    def test_double_a_three_weeks_apart(self):
        macro = plan()["goal_plan"]["macro"]
        self.assertEqual([w["phase"] for w in macro[-5:]], ["specific", "race", "recovery", "taper", "race"])
        self.assertNotIn("taper", [w["phase"] for w in macro[:-4]])  # only the race week before the first

    def test_race_week_load_uses_course(self):
        macro = plan()["goal_plan"]["macro"]
        millars_load = cycling.course_profile(MILLARS)["race_load"]
        self.assertGreaterEqual(macro[-1]["target_load"], millars_load + 80)

    def test_isolated_a_goal_tapers_two_weeks(self):
        far = goal("Gran Fondo", "2027-05-16", ("cycling",), [{"name": "GF", "distance_km": 150, "elevation_m": 2000}])
        phases = [w["phase"] for w in plan([far])["goal_plan"]["macro"]]
        self.assertEqual(phases[-3:], ["taper", "taper", "race"])

    def test_no_quality_four_days_before_a_race(self):
        ctx = cycling.context(CASTELLON, today=TODAY, profile=PROFILE, activities=rides(), requested_ftp=253,
                              requested_mode=None, weekly_hours=9)
        week = {"phase": "taper", "target_load": 300, "long_cap_min": 200,
                "events": [{"name": "Castellón", "date": "2027-02-21", "priority": "A", "race_minutes": 299}]}
        sessions = gp.week_sessions(week, date(2027, 2, 15), "bike", gp.Availability(weekly_hours=9), 253, "normal",
                                    [], ctx=ctx)
        quality = [s["date"] for s in sessions if s["session_type"] == "quality"]
        self.assertTrue(all(q < "2027-02-17" for q in quality))
        race = next(s for s in sessions if s["session_type"] == "race")
        self.assertEqual(race["duration_min"], 299)

    def test_less_than_three_weeks_warns(self):
        soon = goal(when="2027-01-03", courses=[{"name": "L", "distance_km": 100, "elevation_m": 2700}])
        warnings = plan([soon])["goal_plan"]["warnings"]
        self.assertTrue(any("menos de 3 semanas" in w for w in warnings))


class WarningsAndValidationTests(unittest.TestCase):
    def test_few_hours_for_a_long_race_warns(self):
        result = plan(availability=gp.Availability.from_payload({"weekly_hours": 6}))
        self.assertTrue(any("llegarás justo" in w for w in result["goal_plan"]["warnings"]))

    def test_validation_finds_back_to_back_hard_days(self):
        ctx = cycling.context(CASTELLON, today=TODAY, profile=PROFILE, activities=rides(), requested_ftp=253,
                              requested_mode=None, weekly_hours=9)
        sessions = [
            {"date": "2027-01-12", "sport": "cycling", "session_type": "quality", "title": "Umbral", "intensity": "hard",
             "duration_min": 75, "description": "Potencia objetivo: 228–253 W."},
            {"date": "2027-01-13", "sport": "cycling", "session_type": "quality", "title": "VO2", "intensity": "hard",
             "duration_min": 75, "description": "Potencia objetivo: 268–299 W."},
            {"date": "2027-01-14", "sport": "cycling", "session_type": "long", "title": "Fondo largo",
             "intensity": "moderate", "duration_min": 400, "description": "Sin nada."},
        ]
        problems = cycling.validate(sessions, ctx, weekly_hours=9, a_goal_dates=[date(2027, 1, 16)])
        joined = " | ".join(problems)
        self.assertIn("dos sesiones duras seguidas", joined)
        self.assertIn("supera el techo", joined)
        self.assertIn("45 %", joined)
        self.assertIn("no tiene objetivo", joined)
        self.assertIn("a menos de 4 días", joined)

    def test_real_case_plan_is_clean(self):
        result = plan()
        self.assertFalse([w for w in result["goal_plan"]["warnings"] if w.startswith("Revisión")])
        self.assertEqual(result["goal_plan"]["cycling"]["course"]["terrain"], "mountain")


if __name__ == "__main__":
    unittest.main()
