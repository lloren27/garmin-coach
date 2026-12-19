import unittest
from datetime import date, timedelta

from app import goal_planner as gp

TODAY = date(2026, 12, 17)
GOALS = [
    {"id": "g1", "priority": "A", "status": "active",
     "event": {"name": "Castellón Gravel Race", "start_date": "2027-02-21", "sports": ["gravel"]}},
    {"id": "g2", "priority": "A", "status": "active",
     "event": {"name": "Millars UCI Gran Fondo", "start_date": "2027-03-14", "sports": ["cycling"]}},
]


def wellness(ctl=63.3, atl=57.9, hrv_recent=None, rhr_recent=None, days=30):
    out = {}
    for i in range(days):
        day = (TODAY - timedelta(days=i)).isoformat()
        out[day] = {"ctl": ctl, "atl": atl, "hrv": 55.0, "resting_hr": 44.0}
        if i < 3 and hrv_recent is not None:
            out[day]["hrv"] = hrv_recent
        if i < 3 and rhr_recent is not None:
            out[day]["resting_hr"] = rhr_recent
    return out


class MacroTests(unittest.TestCase):
    def setUp(self):
        self.macro = gp.macro_plan(GOALS, TODAY, 63.3 * 7)

    def test_weeks_cover_both_goals_with_race_recovery_taper_race(self):
        phases = [w["phase"] for w in self.macro]
        self.assertEqual(self.macro[0]["week_start"], "2026-12-14")
        self.assertEqual(self.macro[-1]["week_start"], "2027-03-08")
        self.assertEqual(phases[-6:], ["specific", "specific", "race", "recovery", "specific", "race"])
        between = [w["target_load"] for w in self.macro[-3:-1]]
        self.assertTrue(all(load > self.macro[-4]["target_load"] for load in between))
        self.assertIn("specific", phases)
        race_weeks = [w for w in self.macro if w["phase"] == "race"]
        self.assertEqual([w["events"][0]["name"] for w in race_weeks], ["Castellón Gravel Race", "Millars UCI Gran Fondo"])

    def test_load_ramp_is_bounded(self):
        loads = [w["target_load"] for w in self.macro if w["phase"] in {"base", "build"}]
        for before, after in zip(loads, loads[1:]):
            self.assertLessEqual(after - before, gp.MAX_CTL_RAMP_TSS + 1)
            self.assertLessEqual(after / before, 1 + gp.MAX_WEEKLY_RAMP + 0.01)
        peak = max(w["target_load"] for w in self.macro)
        taper = [w["target_load"] for w in self.macro if w["phase"] == "taper"]
        self.assertTrue(all(load < peak for load in taper))

    def test_every_fourth_build_week_is_recovery(self):
        long_goal = [{"id": "x", "priority": "A", "event": {"name": "Maratón", "start_date": "2027-06-20",
                                                            "sports": ["running"]}}]
        macro = gp.macro_plan(long_goal, TODAY, 300)
        early = [w["phase"] for w in macro[:8]]
        self.assertEqual(early.count("recovery"), 2)

    def test_b_goal_reduces_its_week(self):
        goals = GOALS + [{"id": "g3", "priority": "B", "status": "active",
                          "event": {"name": "Marcha local", "start_date": "2027-01-24", "sports": ["cycling"]}}]
        with_b = {w["week_start"]: w for w in gp.macro_plan(goals, TODAY, 443)}
        without = {w["week_start"]: w for w in self.macro}
        self.assertLess(with_b["2027-01-18"]["target_load"], without["2027-01-18"]["target_load"])
        self.assertEqual(with_b["2027-01-18"]["events"][0]["priority"], "B")

    def test_c_goal_after_last_a_goal_is_not_one_long_race_week(self):
        goals = GOALS + [{"id": "g4", "priority": "C", "status": "active",
                          "event": {"name": "Gravel de primavera", "start_date": "2027-04-24", "sports": ["gravel"]}}]
        after = [w for w in gp.macro_plan(goals, TODAY, 443) if w["week_start"] > "2027-03-14"]
        phases = [w["phase"] for w in after]
        self.assertEqual(phases[0], "recovery")
        self.assertEqual(phases[-1], "race")
        self.assertEqual(phases.count("race"), 1)
        self.assertEqual(after[-1]["goal"], "Gravel de primavera")
        self.assertNotIn("taper", phases)  # a C goal gets no taper

    def test_no_future_goals(self):
        with self.assertRaises(gp.PlanInputError):
            gp.macro_plan([{"priority": "A", "event": {"name": "x", "start_date": "2026-01-01"}}], TODAY, 300)


class ReadinessTests(unittest.TestCase):
    def test_levels(self):
        self.assertEqual(gp.readiness(gp.signals_from_wellness(wellness(), TODAY))[0], "normal")
        self.assertEqual(gp.readiness(gp.signals_from_wellness(wellness(atl=88), TODAY))[0], "controlled")
        self.assertEqual(gp.readiness(gp.signals_from_wellness(wellness(atl=100), TODAY))[0], "recovery")
        level, reasons = gp.readiness(gp.signals_from_wellness(wellness(hrv_recent=44), TODAY))
        self.assertEqual(level, "recovery")
        self.assertIn("VFC", reasons[0])
        self.assertEqual(gp.readiness(gp.signals_from_wellness(wellness(rhr_recent=50), TODAY))[0], "controlled")
        self.assertEqual(gp.readiness(gp.Signals(), fatigue_reported=True)[0], "recovery")

    def test_higher_hrv_is_not_a_warning(self):
        self.assertEqual(gp.readiness(gp.signals_from_wellness(wellness(hrv_recent=65), TODAY)), ("normal", []))


class PlanTests(unittest.TestCase):
    def test_week_sessions_match_load_and_ftp(self):
        plan = gp.build_goal_plan(GOALS, today=TODAY, wellness_days=wellness(), ftp=281)
        sessions = plan["sessions"]
        self.assertEqual(plan["start_date"], "2026-12-17")
        self.assertEqual(plan["end_date"], "2026-12-23")
        self.assertEqual(plan["mode"], "normal")
        self.assertEqual(plan["goal_plan"]["main_sport"], "bike")
        self.assertTrue(all(TODAY.isoformat() <= s["date"] <= "2026-12-23" for s in sessions))
        self.assertEqual({s["sequence"] for s in sessions}, set(range(len(sessions))))
        quality = [s for s in sessions if s["session_type"] == "quality"]
        self.assertEqual(len(quality), 2)
        self.assertIn("253–281 W", " ".join(s["description"] for s in quality))
        planned, target = plan["goal_plan"]["week_load_planned"], plan["goal_plan"]["week_load_target"]
        self.assertLess(abs(planned - target) / target, 0.3)
        self.assertLessEqual(planned, target * 1.1)
        weekdays = {date.fromisoformat(s["date"]).weekday() for s in sessions}
        self.assertTrue(weekdays <= set(gp.DEFAULT_DAYS))
        self.assertEqual(plan["phases"][0]["name"], "Construcción")

    def test_recovery_readiness_removes_quality_and_reduces_strength(self):
        plan = gp.build_goal_plan(GOALS, today=TODAY, wellness_days=wellness(hrv_recent=44), ftp=281)
        self.assertEqual(plan["mode"], "descarga")
        self.assertFalse([s for s in plan["sessions"] if s["session_type"] == "quality"])
        # Stage 7 (spec 8): with fatigue strength stays, at half the sets and without jumps, with its cause.
        for session in [s for s in plan["sessions"] if s["session_type"] == "strength"]:
            self.assertEqual(session["strength"]["reduction"]["kind"], "half_nojump")
            self.assertFalse([x for x in session["strength"]["exercises"] if x["role"] == "jump"])

    def test_race_week_has_openers_and_race(self):
        plan = gp.build_goal_plan(GOALS, today=date(2027, 2, 15), wellness_days={}, ftp=281)
        kinds = [(s["date"], s["session_type"]) for s in plan["sessions"]]
        self.assertIn(("2027-02-20", "openers"), kinds)
        self.assertIn(("2027-02-21", "race"), kinds)
        self.assertFalse([k for k in kinds if k[1] == "quality"])

    def test_availability_validation_and_use(self):
        with self.assertRaises(gp.PlanInputError):
            gp.Availability.from_payload({"days": [1]})
        with self.assertRaises(gp.PlanInputError):
            gp.Availability.from_payload({"days": [1, 3], "long_day": 6})
        availability = gp.Availability.from_payload({"days": [0, 2, 5], "weekly_hours": 6, "long_day": 5,
                                                     "strength_sessions": 0})
        plan = gp.build_goal_plan(GOALS, today=TODAY, wellness_days=wellness(), availability=availability, ftp=None)
        weekdays = {date.fromisoformat(s["date"]).weekday() for s in plan["sessions"]}
        self.assertTrue(weekdays <= {0, 2, 5})
        self.assertLessEqual(sum(s["duration_min"] for s in plan["sessions"]), 6 * 60 + 1)
        self.assertNotIn(" W.", " ".join(s["description"] for s in plan["sessions"]))

    def test_running_goal_uses_running(self):
        goals = [{"id": "r", "priority": "A", "event": {"name": "Maratón", "start_date": "2027-04-25",
                                                        "sports": ["running"]}}]
        plan = gp.build_goal_plan(goals, today=TODAY, wellness_days=wellness(), ftp=None)
        sports = [s["sport"] for s in plan["sessions"] if s["sport"] != "strength"]
        self.assertGreater(sports.count("running"), sports.count("cycling"))
        self.assertLessEqual(sports.count("cycling"), 1)


if __name__ == "__main__":
    unittest.main()


class ReviewFixesTests(unittest.TestCase):
    def test_start_from_lower_of_ctl_atl_and_cap(self):
        macro = gp.build_goal_plan(GOALS, today=TODAY, wellness_days=wellness(ctl=63.3, atl=45), ftp=281)["goal_plan"]["macro"]
        self.assertLess(macro[0]["target_load"], 63.3 * 7)
        b_goals = [{**GOALS[0], "priority": "B"}, GOALS[1]]
        plan = gp.build_goal_plan(b_goals, today=TODAY, wellness_days=wellness(), ftp=281)
        self.assertLessEqual(max(w["target_load"] for w in plan["goal_plan"]["macro"]), round((63.3 + 20) * 7))

    def test_quality_days_are_spaced(self):
        plan = gp.build_goal_plan(GOALS, today=TODAY, wellness_days=wellness(), ftp=281)
        hard = sorted(date.fromisoformat(s["date"]) for s in plan["sessions"]
                      if s["session_type"] == "quality" or (s["session_type"] == "long" and "tempo" in s["description"]))
        for before, after in zip(hard, hard[1:]):
            self.assertGreaterEqual((after - before).days, 2)

    def test_trained_today_and_load_done_are_discounted(self):
        base = gp.build_goal_plan(GOALS, today=TODAY, wellness_days=wellness(), ftp=281)
        done = [{"date": "2026-12-15", "training_load": 120}, {"date": TODAY.isoformat(), "training_load": 62}]
        plan = gp.build_goal_plan(GOALS, today=TODAY, wellness_days=wellness(), ftp=281, done_activities=done)
        self.assertFalse([s for s in plan["sessions"] if s["date"] == TODAY.isoformat()])
        self.assertEqual(plan["goal_plan"]["load_done_this_week"], 182)
        self.assertLess(plan["goal_plan"]["week_load_planned"], base["goal_plan"]["week_load_planned"])

    def test_fatigue_long_ride_has_no_tempo(self):
        plan = gp.build_goal_plan(GOALS, today=TODAY, wellness_days=wellness(), ftp=281, fatigue_reported=True)
        long = [s for s in plan["sessions"] if s["session_type"] == "long"][0]
        self.assertNotIn("tempo", long["description"])
        self.assertIn("169–211 W", long["description"])

    def test_hours_include_strength(self):
        availability = gp.Availability.from_payload({"days": [1, 3, 5, 6], "weekly_hours": 7})
        plan = gp.build_goal_plan(GOALS, today=TODAY, wellness_days=wellness(), availability=availability, ftp=281)
        self.assertLessEqual(sum(s["duration_min"] for s in plan["sessions"]), 7 * 60 + 1)

    def test_labels_match_watts(self):
        plan = gp.build_goal_plan(GOALS, today=TODAY, wellness_days=wellness(), ftp=281)
        text = " ".join(s["description"] for s in plan["sessions"])
        self.assertNotIn("sweet spot alto", text)
        self.assertNotIn("tempo (zona 3) dentro de zona 2", text)
        self.assertEqual(plan["goal_plan"]["tsb"], 5.4)


class SecondReviewTests(unittest.TestCase):
    def test_long_ride_progresses_in_steps(self):
        macro = gp.macro_plan(GOALS, TODAY, 443, sport="bike")
        self.assertEqual([w["long_cap_min"] for w in macro[:3]], [180, 195, 210])
        plan = gp.build_goal_plan(GOALS, today=TODAY, wellness_days=wellness(), ftp=281)
        long = [s for s in plan["sessions"] if s["session_type"] == "long"][0]
        self.assertLessEqual(long["duration_min"], 180)

    def test_race_week_target_covers_the_race(self):
        macro = gp.macro_plan(GOALS, TODAY, 443, sport="bike")
        race_weeks = [w for w in macro if w["phase"] == "race"]
        self.assertTrue(all(w["target_load"] >= gp.RACE_LOAD["bike"] + 80 for w in race_weeks))

    def test_secondary_sessions_configurable(self):
        availability = gp.Availability.from_payload({"days": [0, 1, 2, 3, 5, 6], "secondary_sessions": 3})
        plan = gp.build_goal_plan(GOALS, today=TODAY, wellness_days=wellness(), availability=availability, ftp=281)
        self.assertGreaterEqual([s["sport"] for s in plan["sessions"]].count("running"), 2)
        with self.assertRaises(gp.PlanInputError):
            gp.Availability.from_payload({"secondary_sessions": 9})


class AdjustmentTests(unittest.TestCase):
    def test_fatigue_proposal_lists_changes_and_lower_load(self):
        active = gp.build_goal_plan(GOALS, today=TODAY, wellness_days=wellness(), ftp=281)
        tired = gp.build_goal_plan(GOALS, today=TODAY, wellness_days=wellness(), ftp=281, fatigue_reported=True)
        proposal = gp.adjustment_proposal(active, tired, reason="fatigue", today=TODAY)
        self.assertEqual(proposal["readiness"], "recovery")
        self.assertLess(proposal["load_after"], proposal["load_before"])
        self.assertTrue(any(s["session_type"] == "quality" for s in proposal["removed"]))
        self.assertIn("cansancio", proposal["summary"])

    def test_same_inputs_change_nothing_and_bad_reason(self):
        active = gp.build_goal_plan(GOALS, today=TODAY, wellness_days=wellness(), ftp=281)
        again = gp.build_goal_plan(GOALS, today=TODAY, wellness_days=wellness(), ftp=281)
        proposal = gp.adjustment_proposal(active, again, reason="availability", today=TODAY)
        self.assertEqual((proposal["removed"], proposal["added"]), ([], []))
        with self.assertRaises(gp.PlanInputError):
            gp.adjustment_proposal(active, again, reason="whim", today=TODAY)

    def test_done_sessions_are_not_touched(self):
        active = gp.build_goal_plan(GOALS, today=TODAY, wellness_days=wellness(), ftp=281)
        active["sessions"][0]["status"] = "completed"
        proposal = gp.adjustment_proposal(active, active, reason="missed_session", today=TODAY)
        self.assertEqual(len(proposal["before"]), len(active["sessions"]) - 1)


class ResolvedMetricShapeTests(unittest.TestCase):
    """Production wellness is the resolver's effective view: {"value": x, "source": ...}."""

    def test_signals_and_plan_accept_resolved_metric_dicts(self):
        from datetime import date as _date, timedelta as _td
        today = _date(2026, 12, 17)
        days = {}
        for i in range(30):
            d = (today - _td(days=i)).isoformat()
            days[d] = {"ctl": {"value": 63.0, "source": "intervals"}, "atl": {"value": 58.0, "source": "intervals"},
                       "hrv": {"value": 60 + i % 3, "source": "intervals"}, "resting_hr": {"value": 48, "source": "zepp"}}
        signals = gp.signals_from_wellness(days, today)
        self.assertEqual((signals.ctl, signals.atl), (63.0, 58.0))
        self.assertEqual(gp.number({"value": 5}), 5.0)
        self.assertIsNone(gp.number({"source": "x"}))
        self.assertEqual(gp.number({"ftp": 281}), 281.0)

    def test_build_plan_with_resolved_wellness_and_dict_load(self):
        wrapped = {d: {k: {"value": v, "source": "intervals"} for k, v in vals.items()}
                   for d, vals in wellness().items()}
        plain = gp.build_goal_plan(GOALS, today=TODAY, wellness_days=wellness(), ftp=281)
        plan = gp.build_goal_plan(GOALS, today=TODAY, wellness_days=wrapped, ftp=281,
                                  done_activities=[{"date": TODAY.isoformat(), "training_load": {"value": 40}}])
        self.assertEqual(plan["goal_plan"]["ctl"], plain["goal_plan"]["ctl"])
        self.assertEqual(plan["goal_plan"]["load_done_this_week"], 40)

    def test_weekly_hours_cap_load_and_warn(self):
        plan = gp.build_goal_plan(GOALS, today=TODAY, wellness_days=wellness(),
                                  availability=gp.Availability.from_payload({"days": [0, 1, 2, 3, 4, 5], "long_day": 5,
                                                                             "weekly_hours": 2, "strength_sessions": 0}), ftp=281)
        builds = [w["target_load"] for w in plan["goal_plan"]["macro"] if w["phase"] in {"base", "build"}]
        self.assertTrue(builds and max(builds) <= 2 * gp.TSS_PER_HOUR)
        self.assertTrue(plan["goal_plan"]["warnings"])
        roomy = gp.build_goal_plan(GOALS, today=TODAY, wellness_days=wellness(),
                                   availability=gp.Availability.from_payload({"days": [0, 1, 2, 3, 4, 5], "long_day": 5,
                                                                              "weekly_hours": 12}), ftp=281)
        self.assertEqual(roomy["goal_plan"]["warnings"], [])

    def test_resting_hr_compares_only_same_source(self):
        days = {}
        for i in range(20):
            d = (TODAY - timedelta(days=i)).isoformat()
            source, value = ("zepp", 68) if i < 3 else ("garmin", 48)
            days[d] = {"resting_hr": {"value": value, "source": source}}
        signals = gp.signals_from_wellness(days, TODAY)
        self.assertIsNone(signals.resting_hr_rise)
