"""Stage 5 running rules (docs/superpowers/specs/2026-12-19-running-training-rules.md).

Synthetic athletes of several levels: nothing in the planner may be fixed for one athlete.
"""
import unittest
from datetime import date, timedelta

from app import goal_planner as gp
from app.planning import running as rn

TODAY = date(2026, 12, 17)  # Thursday


def wellness(ctl=45.0, atl=45.0, days=30):
    return {(TODAY - timedelta(days=i)).isoformat(): {"ctl": ctl, "atl": atl} for i in range(days)}


def history(pace_s=330, per_week=4, long_min=90, weeks=8, easy_min=45, gap_days=0):
    """``per_week`` runs a week for ``weeks`` weeks, one of them long, ending ``gap_days`` ago."""
    out = []
    for week in range(weeks):
        for i in range(per_week):
            day = TODAY - timedelta(days=gap_days + 7 * week + 1 + i * (7 // per_week))
            minutes = long_min if i == 0 else easy_min
            out.append({"date": day.isoformat(), "sport": "running", "duration_s": minutes * 60,
                        "km": round(minutes * 60 / pace_s, 2)})
    return out


def goal(name="Carrera", when="2027-04-18", km=42.195, elevation=None, sports=("running",), target=None,
         priority="A", gid="r1"):
    course = {"name": "principal", "distance_km": km}
    if elevation is not None:
        course["elevation_m"] = elevation
    item = {"id": gid, "priority": priority, "status": "active",
            "event": {"name": name, "start_date": when, "sports": list(sports), "courses": [course]}}
    if target:
        item["target"] = {"kind": "time", "value": target}
    return item


def availability(days=(1, 2, 3, 5, 6), strength=0, secondary=0, hours=None):
    payload = {"days": list(days), "strength_sessions": strength, "secondary_sessions": secondary}
    if hours:
        payload["weekly_hours"] = hours
    return gp.Availability.from_payload(payload)


def plan(goals, **kwargs):
    kwargs.setdefault("availability", availability())
    return gp.build_goal_plan(goals, today=TODAY, wellness_days=wellness(), **kwargs)


class PaceTests(unittest.TestCase):
    def test_parse_and_format(self):
        self.assertEqual(rn.parse_pace("4:51"), 291)
        self.assertEqual(rn.parse_pace("4:51/km"), 291)
        self.assertIsNone(rn.parse_pace("1:20"))
        self.assertEqual(rn.parse_duration("3:41:00"), 13260)
        self.assertEqual(rn.parse_duration("1:45"), 6300)
        self.assertEqual(rn.parse_duration("45:30"), 2730)
        self.assertEqual(rn.fmt_pace(291.4), "4:51")

    def test_threshold_from_results_and_prediction(self):
        # A 1:45:30 half gives a 5:00 half pace and a threshold 3 % faster.
        self.assertAlmostEqual(rn.threshold_from_result(rn.HALF_KM, 6330), 300 * 0.97, delta=1)
        self.assertAlmostEqual(rn.predict_time(291, 3600 / 291) / 60, 60, delta=0.01)
        # Riegel: slower per km over a longer distance.
        self.assertGreater(rn.predict_time(291, 42.195) / 42.195, rn.predict_time(291, 10) / 10)


class CourseTests(unittest.TestCase):
    def test_categories(self):
        self.assertEqual(rn.course_profile(goal(km=5))["category"], "5k")
        self.assertEqual(rn.course_profile(goal(km=10))["category"], "10k")
        self.assertEqual(rn.course_profile(goal(km=21.1))["category"], "half")
        self.assertEqual(rn.course_profile(goal(km=42.195))["category"], "marathon")

    def test_distance_from_name_and_missing(self):
        item = goal(name="Media Maratón de Valencia")
        item["event"]["courses"] = []
        self.assertEqual(rn.course_profile(item)["category"], "half")
        item["event"]["name"] = "Carrera de Navidad"
        with self.assertRaises(rn.UnsupportedRace):
            rn.course_profile(item)

    def test_trail_effort_km_and_density(self):
        profile = rn.course_profile(goal(km=30, elevation=1500, sports=("trail",)))
        self.assertEqual(profile["category"], "trail")
        self.assertEqual(profile["effort_km"], 45)
        steep = rn.course_profile(goal(km=20, elevation=800))  # 40 m/km on a "running" event
        self.assertEqual(steep["category"], "trail")

    def test_unsupported(self):
        for item in (goal(km=50), goal(km=60, elevation=2000, sports=("trail",)),
                     goal(km=40, elevation=3500, sports=("trail",))):
            with self.assertRaises(rn.UnsupportedRace):
                rn.course_profile(item)
        stages = goal(km=20)
        stages["event"]["end_date"] = "2027-04-20"
        with self.assertRaises(rn.UnsupportedRace):
            rn.course_profile(stages)
        with self.assertRaises(gp.PlanInputError):
            plan([goal(km=80)])


class ThresholdTests(unittest.TestCase):
    def test_request_wins(self):
        info = rn.resolve_threshold(280, {"running_threshold_pace": "4:30"}, None, None, TODAY)
        self.assertEqual((info["pace"], info["source"], info["warnings"]), (280, "request", []))

    def test_profile_much_faster_than_evidence_uses_evidence_and_suggests_calibration(self):
        proof = {"pace": 291, "source": "garmin_prediction", "detail": "Garmin predice media maratón en 1:45:00"}
        info = rn.resolve_threshold(None, {"running_threshold_pace": "4:30"}, None, proof, TODAY)
        self.assertEqual(info["pace"], 291)
        self.assertEqual(info["calibration"], "discrepancy")
        self.assertIn("4:30", info["warnings"][0])

    def test_evidence_faster_than_profile(self):
        proof = {"pace": 270, "source": "race_result", "detail": "hiciste la media en 1:35"}
        info = rn.resolve_threshold(None, {"running_threshold_pace": "5:00"}, None, proof, TODAY)
        self.assertEqual(info["pace"], 270)
        self.assertIn("Has mejorado", info["warnings"][0])

    def test_close_values_keep_profile(self):
        proof = {"pace": 295, "source": "garmin_prediction", "detail": "x"}
        info = rn.resolve_threshold(None, {"running_threshold_pace": "4:51"}, None, proof, TODAY)
        self.assertEqual((info["pace"], info["source"]), (291, "profile"))

    def test_garmin_lactate_pace_and_speed(self):
        self.assertAlmostEqual(rn.device_threshold({"lactate_threshold": {"speed": 3.4}})["pace"], 294, delta=1)
        self.assertAlmostEqual(rn.device_threshold({"lactate_threshold": {"speed": 0.34}})["pace"], 294, delta=1)
        self.assertEqual(rn.device_threshold({"lactate_threshold": {"pace": "4:40"}})["pace"], 280)
        info = rn.resolve_threshold(None, {}, rn.device_threshold({"lactate_threshold": {"pace": "4:40"}}), None, TODAY)
        self.assertEqual(info["source"], "garmin_lactate")

    def test_no_source_asks_for_calibration(self):
        info = rn.resolve_threshold(None, {}, None, None, TODAY)
        self.assertIsNone(info["pace"])
        self.assertEqual(info["calibration"], "missing")

    def test_training_run_is_only_a_rough_estimate(self):
        proof = rn.evidence(history(pace_s=330), [], None, TODAY)
        self.assertEqual(proof["source"], "fastest_run")
        self.assertAlmostEqual(proof["pace"], 330 * rn.FASTEST_RUN_FACTOR, delta=1)
        info = rn.resolve_threshold(None, {"running_threshold_pace": "4:30"}, None, proof, TODAY)
        self.assertEqual(info["source"], "profile")  # a training run never overrides the profile
        info = rn.resolve_threshold(None, {}, None, proof, TODAY)
        self.assertEqual(info["calibration"], "estimate")

    def test_own_race_result_is_evidence(self):
        past = goal(name="Maratón de Málaga", when="2026-11-08", km=42.195)
        runs = [{"date": "2026-11-08", "sport": "running", "km": 42.3, "duration_s": 3 * 3600 + 41 * 60}]
        proof = rn.evidence(runs, [past], None, TODAY)
        self.assertEqual(proof["source"], "race_result")
        expected = rn.threshold_from_result(42.3, 3 * 3600 + 41 * 60)
        self.assertAlmostEqual(proof["pace"], expected, delta=0.5)

    def test_garmin_prediction_first(self):
        proof = rn.evidence([], [], {"race_predictions": {"half_marathon": 6300, "ten_k": 2900}}, TODAY)
        self.assertEqual(proof["source"], "garmin_prediction")
        self.assertAlmostEqual(proof["pace"], 6300 / rn.HALF_KM * 0.97, delta=0.5)

    def test_stale_profile(self):
        info = rn.resolve_threshold(None, {"running_threshold_pace": "4:51", "lab_test_date": "2026-01-10"},
                                    None, None, TODAY)
        self.assertEqual(info["calibration"], "stale")


class ZoneTests(unittest.TestCase):
    def setUp(self):
        self.ctx = rn.RunningContext(mode="pace", threshold=291, threshold_source="profile", zones=None,
                                     course=rn.course_profile(goal(km=42.195, target="3:40:00")))
        self.ctx.specific_pace = self.ctx.course["target_s"] / 42.195

    def test_pace_zones_from_threshold_speed(self):
        self.assertEqual(self.ctx.target("easy"), "Ritmo objetivo: 5:42–6:28/km (RPE 2–3, conversación fluida).")
        self.assertIn("4:45–5:00", self.ctx.target("threshold"))
        self.assertIn("4:25–4:37", self.ctx.target("vo2"))

    def test_race_pace_comes_from_goal(self):
        self.assertIn("5:10–5:16", self.ctx.target("rmarathon"))

    def test_heart_rate_and_feel(self):
        ctx = rn.RunningContext(mode="hr", threshold=None, threshold_source=None,
                                zones={"vt1": 150, "vt2": 170}, course=None)
        self.assertIn("por debajo de 150 lpm", ctx.target("easy"))
        self.assertIn("manda la sensación", ctx.target("vo2", short=True))
        ctx.mode, ctx.zones = "rpe", None
        self.assertEqual(ctx.target("threshold"), "Objetivo: RPE 7, solo palabras sueltas.")

    def test_mode_choice(self):
        self.assertEqual(rn.choose_mode(None, 291, None, False), "pace")
        self.assertEqual(rn.choose_mode(None, 291, {"vt1": 1, "vt2": 2}, True), "hr")  # trail
        self.assertEqual(rn.choose_mode(None, None, None, False), "rpe")
        self.assertEqual(rn.choose_mode("pace", None, {"vt1": 1, "vt2": 2}, False), "hr")


class AthleteLevelTests(unittest.TestCase):
    """The same race for three athletes: paces, volumes and long runs follow each one's data."""

    def build(self, threshold, pace_s, per_week, long_min, days):
        return plan([goal(km=42.195)], profile={"running_threshold_pace": threshold},
                    history=history(pace_s=pace_s, per_week=per_week, long_min=long_min),
                    availability=availability(days=days))

    def test_levels_differ(self):
        beginner = self.build("6:20", 420, 3, 70, (1, 3, 6))
        intermediate = self.build("5:05", 340, 4, 100, (1, 2, 4, 6))
        advanced = self.build("3:50", 270, 6, 120, (0, 1, 2, 3, 4, 5, 6))
        summaries = [p["goal_plan"]["running"] for p in (beginner, intermediate, advanced)]
        self.assertEqual([s["threshold_pace"] for s in summaries], ["6:20", "5:05", "3:50"])
        self.assertEqual(len({s["race_time"] for s in summaries}), 3)
        self.assertEqual([s["long_start_min"] for s in summaries], [70, 100, 120])
        run_minutes = [sum(x["duration_min"] for x in p["sessions"] if x["sport"] == "running")
                       for p in (beginner, intermediate, advanced)]
        self.assertLess(run_minutes[0], run_minutes[1])
        self.assertLess(run_minutes[1], run_minutes[2])
        self.assertTrue(any("al menos 4 días" in w for w in beginner["goal_plan"]["warnings"]))


class LongRunTests(unittest.TestCase):
    def test_start_progression_and_ceiling(self):
        result = plan([goal(km=21.1, when="2027-05-02")], profile={"running_threshold_pace": "5:00"},
                      history=history(long_min=80))
        macro = result["goal_plan"]["macro"]
        caps = [w["long_cap_min"] for w in macro]
        self.assertEqual(caps[0], 80)
        self.assertEqual(max(caps), rn.LONG_CEILING["half"])
        build = [w for w in macro if w["phase"] in {"build", "specific"}]
        self.assertEqual(build[1]["long_cap_min"] - build[0]["long_cap_min"], 10)

    def test_marathon_ceiling_32_km(self):
        ctx = rn.context(goal(km=42.195), today=TODAY, profile={"running_threshold_pace": "6:30"},
                         activities=history(pace_s=440))
        # A slow runner hits 2 h 45 first; a fast one reaches 32 km before 2 h 45.
        self.assertEqual(ctx.long_ceiling_min, 165)
        fast = rn.context(goal(km=42.195), today=TODAY, profile={"running_threshold_pace": "3:40"},
                          activities=history(pace_s=260))
        self.assertEqual(fast.long_ceiling_min, round(fast.minutes_for_km(32)))
        self.assertLess(fast.long_ceiling_min, 165)

    def test_long_run_share_and_weekly_ramp(self):
        result = plan([goal(km=10, when="2027-03-07")], profile={"running_threshold_pace": "5:00"},
                      history=history(per_week=4, long_min=60, easy_min=40))
        running = result["goal_plan"]["running"]
        total = sum(s["duration_min"] for s in result["sessions"] if s["sport"] == "running")
        self.assertLessEqual(total, running["weekly_run_cap_min"] + 5)
        long = next(s for s in result["sessions"] if s["session_type"] == "long")
        self.assertLessEqual(long["duration_min"], max(running["weekly_run_cap_min"] * 0.3, 50) + 1)

    def test_marathon_pace_blocks_in_last_specific_weeks(self):
        macro = plan([goal(km=42.195)], profile={"running_threshold_pace": "5:00"},
                     history=history())["goal_plan"]["macro"]
        blocks = [w.get("mp_block") for w in macro if w.get("mp_block")]
        self.assertEqual(blocks, list(rn.MP_BLOCKS))


class TemplateTests(unittest.TestCase):
    def test_every_distance_and_phase_has_templates(self):
        for cat, phases in rn.TEMPLATES.items():
            for phase in ("base", "build", "specific", "taper"):
                self.assertTrue(phases[phase], f"{cat} {phase}")

    def test_build_week_has_two_quality_sessions_with_paces(self):
        result = plan([goal(km=10, when="2027-02-21")], profile={"running_threshold_pace": "4:30"},
                      history=history(pace_s=300))
        week = result["goal_plan"]["macro"][0]
        self.assertEqual(week["phase"], "build")
        quality = [s for s in result["sessions"] if s["session_type"] == "quality"]
        self.assertEqual([s["title"] for s in quality], ["Umbral", "VO2máx"])
        self.assertTrue(all("Ritmo objetivo" in s["description"] for s in quality))
        days = sorted(date.fromisoformat(s["date"]) for s in quality)
        self.assertGreaterEqual((days[1] - days[0]).days, 2)

    def test_limited_history_has_no_vo2(self):
        result = plan([goal(km=10, when="2027-02-21")], profile={"running_threshold_pace": "4:30"},
                      history=history(per_week=1, weeks=4))
        titles = [s["title"] for s in result["sessions"]]
        self.assertNotIn("VO2máx", titles)
        self.assertTrue(any("carreras en 6 semanas" in w for w in result["goal_plan"]["warnings"]))


class TaperTests(unittest.TestCase):
    def phases(self, km, when, today_weeks=None):
        macro = plan([goal(km=km, when=when)], profile={"running_threshold_pace": "5:00"},
                     history=history())["goal_plan"]["macro"]
        return [w["phase"] for w in macro], macro

    def test_taper_by_distance(self):
        phases, _ = self.phases(10, "2027-03-07")
        self.assertEqual(phases[-2:], ["specific", "race"])
        phases, _ = self.phases(21.1, "2027-03-07")
        self.assertEqual(phases[-3:], ["specific", "taper", "race"])
        phases, macro = self.phases(42.195, "2027-04-18")
        self.assertEqual(phases[-4:], ["specific", "taper", "taper", "race"])
        peak = max(w["target_load"] for w in macro)
        self.assertEqual([round(w["target_load"] / peak, 2) for w in macro[-3:-1]], [0.8, 0.65])

    def test_short_marathon_block_has_one_taper_week(self):
        phases, macro = self.phases(42.195, "2027-02-28")
        self.assertEqual(phases[-3:], ["specific", "taper", "race"])

    def test_race_week_rest_and_no_quality(self):
        race_day = TODAY + timedelta(days=3)  # Sunday
        result = plan([goal(km=21.1, when=race_day.isoformat())], profile={"running_threshold_pace": "5:00"},
                      history=history(), availability=availability(days=(0, 1, 2, 3, 4, 5, 6)))
        quality = [s for s in result["sessions"] if s["session_type"] in {"quality", "run_test"}]
        self.assertFalse([s for s in quality if 0 < (race_day - date.fromisoformat(s["date"])).days <= 4])
        after = [s for s in result["sessions"] if s["sport"] == "running" and date.fromisoformat(s["date"]) > race_day]
        self.assertFalse(after)  # 5 days without running after a half
        openers = [s for s in result["sessions"] if s["session_type"] == "openers"]
        self.assertEqual(openers[0]["date"], (race_day - timedelta(days=1)).isoformat())

    def test_close_marathons_warn(self):
        goals = [goal(km=42.195, when="2027-03-14"), goal(km=42.195, when="2027-04-11", gid="r2")]
        warnings = plan(goals, profile={"running_threshold_pace": "5:00"}, history=history())["goal_plan"]["warnings"]
        self.assertTrue(any("6 semanas" in w for w in warnings))


class GoalTimeTests(unittest.TestCase):
    def test_ambitious_goal_warns(self):
        # Threshold 5:00 predicts ≈ 3:47; 3:33 is about 6 % faster.
        result = plan([goal(target="3:33:00")], profile={"running_threshold_pace": "5:00"}, history=history())
        self.assertTrue(any("Meta ambiciosa" in w for w in result["goal_plan"]["warnings"]))
        self.assertEqual(result["goal_plan"]["running"]["race_pace"], rn.fmt_pace(12780 / 42.195))

    def test_very_ambitious_goal_uses_prediction(self):
        result = plan([goal(target="3:15:00")], profile={"running_threshold_pace": "5:00"}, history=history())
        self.assertTrue(any("queda como reto" in w for w in result["goal_plan"]["warnings"]))
        predicted = rn.predict_time(300, 42.195) / 42.195
        self.assertEqual(result["goal_plan"]["running"]["race_pace"], rn.fmt_pace(predicted))


class CalibrationTests(unittest.TestCase):
    def test_suggested_without_data_and_placed_first(self):
        result = plan([goal(km=10, when="2027-03-07")], profile={}, history=history(per_week=4))
        calibration = result["goal_plan"]["running"]["calibration"]
        self.assertEqual(calibration["test"], "30min")
        tests = [s for s in result["sessions"] if s["session_type"] == "run_test"]
        self.assertEqual(len(tests), 1)

    def test_talk_test_for_returning_or_beginners(self):
        ctx = rn.context(goal(km=10, when="2027-03-07"), today=TODAY, profile={}, activities=history(per_week=1, weeks=3),
                         calibration="first")
        self.assertEqual(ctx.calibration["test"], "talk")
        self.assertEqual(rn.choose_test({"runs_6w": 10, "runs_90d": 20}, pain=True, returning=False, age=None,
                                        requested=None), "talk")
        self.assertEqual(rn.choose_test({"runs_6w": 10, "runs_90d": 20}, pain=False, returning=False, age=None,
                                        requested="5k"), "5k")

    def test_first_mode_only_test(self):
        result = plan([goal(km=10, when="2027-03-07")], profile={"running_threshold_pace": "5:00"},
                      history=history(), calibration="first")
        self.assertFalse([s for s in result["sessions"] if s["session_type"] == "quality"])
        self.assertEqual(len([s for s in result["sessions"] if s["session_type"] == "run_test"]), 1)

    def test_result_from_laps(self):
        laps = [{"duration_s": 900, "km": 2.5, "avg_hr": 140}]
        laps += [{"duration_s": 300, "km": 1.0, "avg_hr": 166 + i} for i in range(6)]  # 30 min at 5:00/km
        result = rn.calibration_result({"duration_s": 2700, "km": 8.5, "laps": laps}, "30min",
                                       previous_pace=270)
        self.assertTrue(result["valid"])
        self.assertEqual(result["threshold_pace"], "5:00")
        self.assertEqual(result["lactate_hr"], 170)  # last 20 min only (168–171)
        self.assertEqual(result["previous_threshold_pace"], "4:30")

    def test_result_without_laps_only_if_recorded_alone(self):
        ok = rn.calibration_result({"duration_s": 1800, "km": 6.0, "avg_hr": 168}, "30min")
        self.assertEqual(ok["threshold_pace"], "5:00")
        self.assertTrue(ok["warnings"])
        long = rn.calibration_result({"duration_s": 3000, "km": 9.0}, "30min")
        self.assertFalse(long["valid"])

    def test_invalid_tests(self):
        fast_start = [{"duration_s": 270, "km": 1.0}] * 3 + [{"duration_s": 330, "km": 1.0}] * 3
        self.assertFalse(rn.calibration_result({"laps": fast_start}, "30min")["valid"])
        hilly = rn.calibration_result({"duration_s": 1800, "km": 6.0, "elevation_gain_m": 120}, "30min")
        self.assertFalse(hilly["valid"])

    def test_5k_and_talk(self):
        five = rn.calibration_result({"duration_s": 1200, "km": 5.0, "avg_hr": 175}, "5k")
        self.assertEqual(five["threshold_pace"], rn.fmt_pace(240 / rn.THRESHOLD_FROM_5K_SPEED))
        talk = rn.calibration_result({"duration_s": 1800, "km": 5.0, "avg_hr": 135}, "talk")
        self.assertEqual((talk["easy_pace"], talk["easy_hr"]), ("6:00", 135))


class SafetyTests(unittest.TestCase):
    def test_pain_turns_runs_into_cross_training(self):
        result = plan([goal(km=10, when="2027-03-07")], profile={"running_threshold_pace": "5:00"},
                      history=history(), pain_reported=True)
        self.assertFalse([s for s in result["sessions"] if s["sport"] == "running"])
        self.assertFalse([s for s in result["sessions"] if s["session_type"] == "quality"])
        self.assertTrue(any("fisio" in w for w in result["goal_plan"]["warnings"]))

    def test_returning_after_a_break(self):
        result = plan([goal(km=10, when="2027-03-07")], profile={"running_threshold_pace": "5:00"},
                      history=history(gap_days=25, weeks=6))
        self.assertFalse([s for s in result["sessions"] if s["session_type"] == "quality"])
        self.assertTrue(any("3 semanas sin correr" in w for w in result["goal_plan"]["warnings"]))

    def test_run_day_limit_and_long_limit(self):
        result = plan([goal(km=21.1, when="2027-04-18")], profile={"running_threshold_pace": "5:00"},
                      history=history(long_min=120), availability=availability(days=(0, 1, 2, 3, 5, 6), secondary=2),
                      run_limits={"max_run_days": 3, "max_long_min": 80})
        run_days = {s["date"] for s in result["sessions"] if s["sport"] == "running"}
        self.assertLessEqual(len(run_days), 3)
        long = next(s for s in result["sessions"] if s["session_type"] == "long")
        self.assertLessEqual(long["duration_min"], 80)
        with self.assertRaises(gp.PlanInputError):
            plan([goal(km=10)], run_limits={"max_run_days": 9})

    def test_no_consecutive_hard_days_and_targets(self):
        for km in (5, 10, 21.1, 42.195):
            result = plan([goal(km=km, when="2027-03-28")], profile={"running_threshold_pace": "4:40"},
                          history=history(pace_s=300, per_week=5))
            problems = [w for w in result["goal_plan"]["warnings"] if w.startswith("Revisión del plan")]
            self.assertFalse([p for p in problems if "seguidas" in p or "objetivo de intensidad" in p], km)

    def test_pace_input_validation(self):
        with self.assertRaises(gp.PlanInputError):
            plan([goal(km=10)], threshold_pace="rápido")
        result = plan([goal(km=10)], threshold_pace="4:20", history=history())
        self.assertEqual(result["goal_plan"]["running"]["threshold_source"], "request")


class SecondaryRunTests(unittest.TestCase):
    """Runs inside a bike plan (spec 10)."""

    def setUp(self):
        self.goals = [{"id": "b1", "priority": "A", "status": "active",
                       "event": {"name": "Gran fondo", "start_date": "2027-03-14", "sports": ["cycling"],
                                 "courses": [{"name": "largo", "distance_km": 150, "elevation_m": 2000}]}}]

    def build(self, **kwargs):
        return gp.build_goal_plan(self.goals, today=TODAY, wellness_days=wellness(), ftp=260,
                                  availability=availability(days=(0, 1, 2, 3, 5, 6), secondary=3),
                                  profile={"running_threshold_pace": "5:00"},
                                  history=history(per_week=3, long_min=60), **kwargs)

    def test_easy_runs_with_pace_no_run_before_long(self):
        result = self.build()
        runs = [s for s in result["sessions"] if s["sport"] == "running"]
        self.assertGreaterEqual(len(runs), 2)
        self.assertTrue(all(s["session_type"] == "easy" for s in runs))
        self.assertTrue(all("Ritmo objetivo" in s["description"] for s in runs))
        long_day = next(date.fromisoformat(s["date"]) for s in result["sessions"] if s["session_type"] == "long")
        self.assertNotIn((long_day - timedelta(days=1)).isoformat(), {s["date"] for s in runs})
        quality = {date.fromisoformat(s["date"]) for s in result["sessions"] if s["session_type"] == "quality"}
        for s in runs:
            if date.fromisoformat(s["date"]) + timedelta(days=1) in quality:
                self.assertLessEqual(s["duration_min"], 35)
                self.assertNotIn("rectas", s["description"])

    def test_pain_removes_secondary_runs(self):
        result = self.build(pain_reported=True)
        self.assertFalse([s for s in result["sessions"] if s["sport"] == "running"])

    def test_bike_sessions_unchanged_by_running(self):
        with_runs = self.build()
        without = gp.build_goal_plan(self.goals, today=TODAY, wellness_days=wellness(), ftp=260,
                                     availability=availability(days=(0, 1, 2, 3, 5, 6), secondary=3),
                                     profile={}, history=history(per_week=3, long_min=60))
        bike = lambda p: [(s["date"], s["session_type"], s["title"]) for s in p["sessions"]
                          if s["sport"] == "cycling" and s["session_type"] != "easy"]
        self.assertEqual(bike(with_runs), bike(without))


class AdjustTests(unittest.TestCase):
    def test_pain_reason(self):
        active = plan([goal(km=10, when="2027-03-07")], profile={"running_threshold_pace": "5:00"}, history=history())
        sore = plan([goal(km=10, when="2027-03-07")], profile={"running_threshold_pace": "5:00"}, history=history(),
                    pain_reported=True)
        proposal = gp.adjustment_proposal(active, sore, reason="pain", today=TODAY)
        self.assertIn("bici o elíptica", proposal["summary"])


if __name__ == "__main__":
    unittest.main()
