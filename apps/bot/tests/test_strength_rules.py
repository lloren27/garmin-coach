"""Stage 7 strength rules (docs/superpowers/specs/2026-12-19-strength-training-rules.md, v2).

Synthetic athletes of several profiles: nothing may be fixed for one athlete, and age changes nothing.
"""
import unittest
from datetime import date, timedelta

from app import goal_planner as gp
from app.planning import strength as st

TODAY = date(2026, 12, 17)  # Thursday


def session(day, entries, feedback=None, owner="u1"):
    item = {"id": f"s-{day}", "owner_id": owner, "status": "completed", "completed_at": f"{day}T18:00:00+00:00",
            "entries": entries}
    if feedback:
        item["feedback"] = feedback
    return item


def entry(exercise_id, weight, reps, rir=None, *, scope="last", per_hand=None, target=None, mastered=True,
          tolerated=True, rir_sets=None, rpe=None):
    item = {"variant_id": exercise_id, "weight_kg": weight, "reps": list(reps), "rir": rir, "rir_scope": scope,
            "mastered": mastered, "tolerated": tolerated, "confirmed": True}
    if per_hand is not None:
        item["per_hand"] = per_hand
    if target:
        item["target"] = target
    if rir_sets:
        item["rir_sets"] = rir_sets
    if rpe is not None:
        item["rpe"] = rpe
    return item


def ctx(profile=None, sessions=None, activities=None, sport="run", category="10k", **kwargs):
    return st.context(sport=sport, profile=profile or {}, log_sessions=sessions, activities=activities, today=TODAY,
                      category=category, **kwargs)


GYM = {"strength_load_experience": "habitual", "strength_equipment": ["barra", "maquinas", "mancuernas", "cajon"],
       "strength_session_minutes": 30}
HOME = {"strength_load_experience": "algo", "strength_equipment": ["mancuernas"], "strength_dumbbells_kg": [8, 10, 12],
        "strength_session_minutes": 30}
RX5 = st.Prescription(3, (4, 6), (2, 2), 150)
RX8 = st.Prescription(3, (6, 10), (2, 3), 120)


class ProfileAndLogTests(unittest.TestCase):
    def test_unknown_profile_stays_unknown(self):
        profile = st.parse_profile({})
        self.assertIsNone(profile.load_experience)
        self.assertEqual(profile.jump_experience, "ninguna")
        self.assertEqual(profile.equipment, ("peso_corporal",))
        self.assertEqual(profile.minutes, 30)
        self.assertIn("material", profile.missing)

    def test_watch_sessions_give_attendance_not_capacity(self):
        """Twelve watch sessions, no detail, no jump experience: attendance only, no kilos, no jumps."""
        watch = [{"date": (TODAY - timedelta(days=4 * i)).isoformat(), "sport": "strength"} for i in range(12)]
        c = ctx({"strength_equipment": ["barra"]}, activities=watch)
        self.assertEqual(len(c.log.attendance), 12)
        self.assertEqual(c.log.records, {})
        self.assertEqual(st.next_load(st.LIBRARY["sentadilla"], RX5, c.log, c.profile, TODAY)["rule"], "calibrate")
        self.assertEqual(st.jump_step(c, "build", None, [])[0], None)

    def test_one_session_from_several_sources_counts_once(self):
        day = (TODAY - timedelta(days=2)).isoformat()
        c = ctx(sessions=[session(day, [entry("prensa", 100, [8, 8, 8], 2)])],
                activities=[{"date": day, "sport": "strength"}])
        self.assertEqual(len(c.log.attendance), 1)

    def test_ambiguous_rir_is_unknown_effort(self):
        log = st.read_log([session("2026-12-10", [entry("prensa", 100, [8, 7, 6], 2, scope=None)])], None, TODAY)
        self.assertIsNone(log.records["prensa"][0].last_rir)
        log = st.read_log([session("2026-12-10", [entry("prensa", 100, [8, 7, 6], None, rir_sets=[3, 2, 1])])], None,
                          TODAY)
        self.assertEqual(log.records["prensa"][0].last_rir, 1)

    def test_session_rpe_is_not_converted(self):
        item = entry("prensa", 100, [8, 8], None, rpe=8)
        item["rpe_scope"] = "session"
        log = st.read_log([session("2026-12-10", [item])], None, TODAY)
        self.assertIsNone(log.records["prensa"][0].last_rir)
        log = st.read_log([session("2026-12-10", [entry("prensa", 100, [8, 8], None, rpe=8)])], None, TODAY)
        self.assertEqual(log.records["prensa"][0].last_rir, 2)

    def test_four_weeks_without_log_asks_before_adaptation(self):
        old = [session("2026-11-01", [entry("prensa", 100, [5, 5, 5], 2)])]
        c = ctx(GYM, sessions=old)
        self.assertTrue(c.ask_kept_training)
        self.assertEqual(c.capacity("prensa"), [])
        kept = ctx(GYM, sessions=old, kept_training=True)
        self.assertFalse(kept.ask_kept_training)
        self.assertTrue(kept.capacity("prensa"))


class LoadRuleTests(unittest.TestCase):
    def test_calibration_without_log(self):
        c = ctx(GYM)
        load = st.next_load(st.LIBRARY["prensa"], RX5, c.log, c.profile, TODAY)
        self.assertEqual(load["rule"], "calibrate")
        self.assertIn("anótalo", load["text"])

    def test_double_progression_up(self):
        target = {"reps_low": 6, "reps_high": 10, "rir_low": 2}
        log = st.read_log([session("2026-12-08", [entry("sentadilla", 60, [10, 10, 10], 2, target=target)]),
                           session("2026-12-12", [entry("sentadilla", 60, [10, 10, 10], 3, target=target)])], None, TODAY)
        load = st.next_load(st.LIBRARY["sentadilla"], RX8, log, st.parse_profile(GYM), TODAY)
        self.assertEqual((load["rule"], load["kg"]), ("up", 62.5))

    def test_repeat_when_not_complete(self):
        target = {"reps_low": 6, "reps_high": 10, "rir_low": 2}
        log = st.read_log([session("2026-12-12", [entry("sentadilla", 60, [8, 8, 8], 2, target=target)])], None, TODAY)
        load = st.next_load(st.LIBRARY["sentadilla"], RX8, log, st.parse_profile(GYM), TODAY)
        self.assertEqual((load["rule"], load["kg"]), ("keep", 60))

    def test_lower_after_two_hard_sessions(self):
        target = {"reps_low": 6, "reps_high": 10, "rir_low": 2}
        log = st.read_log([session("2026-12-08", [entry("sentadilla", 60, [6, 5, 5], 0, target=target)]),
                           session("2026-12-12", [entry("sentadilla", 60, [6, 5, 4], 0, target=target)])], None, TODAY)
        load = st.next_load(st.LIBRARY["sentadilla"], RX8, log, st.parse_profile(GYM), TODAY)
        self.assertEqual((load["rule"], load["kg"]), ("lower", 57.5))

    def test_unknown_effort_repeats(self):
        log = st.read_log([session("2026-12-12", [entry("sentadilla", 60, [8, 8, 8], None)])], None, TODAY)
        load = st.next_load(st.LIBRARY["sentadilla"], RX8, log, st.parse_profile(GYM), TODAY)
        self.assertEqual((load["rule"], load["kg"]), ("keep", 60))

    def test_big_dumbbell_jump_is_not_forced(self):
        """From two 8 kg dumbbells to two 10 kg (+25 %): progress within the range instead."""
        target = {"reps_low": 8, "reps_high": 12, "rir_low": 2}
        log = st.read_log([session(d, [entry("sentadilla_goblet", 8, [12, 12], 3, per_hand=True, target=target)])
                           for d in ("2026-12-08", "2026-12-12")], None, TODAY)
        load = st.next_load(st.LIBRARY["sentadilla_goblet"], st.Prescription(2, (8, 12), (2, 3), 75), log,
                            st.parse_profile(HOME), TODAY)
        self.assertEqual((load["rule"], load["kg"]), ("within", 8))
        self.assertIn("10 %", load["text"])

    def test_goblet_is_one_dumbbell_unless_logged_per_hand(self):
        log = st.read_log([session("2026-12-12", [entry("sentadilla_goblet", 14, [10, 10], 3)])], None, TODAY)
        load = st.next_load(st.LIBRARY["sentadilla_goblet"], st.Prescription(2, (8, 12), (2, 3), 75), log,
                            st.parse_profile(HOME), TODAY)
        self.assertFalse(load["per_hand"])
        self.assertNotIn("por mano", load["text"])

    def test_no_transfer_between_bases(self):
        """The latest log is per hand: older total-weight records do not count."""
        log = st.read_log([session("2026-12-01", [entry("sentadilla_goblet", 40, [10, 10], 2, per_hand=False)]),
                           session("2026-12-12", [entry("sentadilla_goblet", 12, [10, 10], 2, per_hand=True)])], None,
                          TODAY)
        load = st.next_load(st.LIBRARY["sentadilla_goblet"], st.Prescription(2, (8, 12), (2, 3), 75), log,
                            st.parse_profile(HOME), TODAY)
        self.assertEqual(load["kg"], 12)

    def test_range_change_uses_estimated_max(self):
        target = {"reps_low": 6, "reps_high": 8, "rir_low": 2}
        log = st.read_log([session("2026-12-12", [entry("sentadilla", 60, [8, 8, 8], 2, target=target)])], None, TODAY)
        load = st.next_load(st.LIBRARY["sentadilla"], st.Prescription(3, (3, 5), (2, 2), 150), log,
                            st.parse_profile(GYM), TODAY)
        # 60 × (1 + 10/30) = 80 → 80 / (1 + 7/30) ≈ 64.9 → 62.5 with a barbell
        self.assertEqual((load["rule"], load["kg"]), ("range", 62.5))

    def test_regenerating_the_same_day_does_not_raise_again(self):
        target = {"reps_low": 6, "reps_high": 10, "rir_low": 2}
        sessions = [session(d, [entry("sentadilla", 60, [10, 10, 10], 2, target=target)])
                    for d in ("2026-12-08", "2026-12-12")]
        c = ctx(GYM, sessions=sessions)
        first = st.next_load(st.LIBRARY["sentadilla"], RX8, c.log, c.profile, TODAY)
        second = st.next_load(st.LIBRARY["sentadilla"], RX8, c.log, c.profile, TODAY)
        self.assertEqual(first, second)


class PhaseAndChoiceTests(unittest.TestCase):
    def test_phase_ceilings(self):
        c = ctx(GYM)
        self.assertEqual(st.sessions_for_week(c, "base", 3, 12), 2)
        self.assertEqual(st.sessions_for_week(c, "specific", 2, 4), 1)
        self.assertEqual(st.sessions_for_week(c, "taper", 2, 2), 1)
        self.assertEqual(st.sessions_for_week(c, "taper", 2, 1), 0)
        self.assertEqual(st.sessions_for_week(c, "race", 2, 0), 0)
        self.assertEqual(st.sessions_for_week(c, "base", 0, 12), 0)
        self.assertEqual(st.sessions_for_week(c, "base", 1, 12), 1)

    def test_specific_keeps_two_when_already_tolerated(self):
        sessions = [session((TODAY - timedelta(days=3 * i + 1)).isoformat(), [entry("prensa", 100, [5, 5, 5], 2)])
                    for i in range(8)]
        self.assertEqual(st.sessions_for_week(ctx(GYM, sessions=sessions), "specific", 2, 4), 2)

    def test_adaptation_prevails_for_beginners(self):
        c = ctx({"strength_load_experience": "ninguna", "strength_equipment": ["maquinas"]})
        built = st.build_session(c, TODAY, "M", "build", reduction=None, week_sessions=[])
        main = next(x for x in built["strength"]["exercises"] if x["role"] == "main")
        self.assertEqual((main["sets"], main["reps"], main["rir"]), (2, [10, 12], [3, 4]))
        self.assertIn("adaptación", built["title"])

    def test_age_changes_nothing(self):
        """A 49-year-old who turns 50: same dose with the same data."""
        sessions = [session("2026-12-12", [entry("prensa", 100, [5, 5, 5], 2)])]
        young = ctx({**GYM, "age": 49}, sessions=sessions)
        older = ctx({**GYM, "age": 50}, sessions=sessions)
        a = st.build_session(young, TODAY, "M", "specific", reduction=None, week_sessions=[])
        b = st.build_session(older, TODAY, "M", "specific", reduction=None, week_sessions=[])
        self.assertEqual(a["strength"], b["strength"])
        self.assertEqual(st.sessions_for_week(young, "specific", 2, 4), st.sessions_for_week(older, "specific", 2, 4))

    def test_running_and_cycling_patterns(self):
        run = st.build_session(ctx(GYM, category="marathon"), TODAY, "M", "build", reduction=None, week_sessions=[])
        patterns = [x["pattern"] for x in run["strength"]["exercises"]]
        self.assertEqual(patterns[0], "knee")
        self.assertIn("calf", patterns)
        self.assertEqual(patterns.count("calf"), 1)
        bike = st.build_session(ctx({**GYM, "strength_session_minutes": 45}, sport="bike", category=None), TODAY, "A",
                                "build", reduction=None, week_sessions=[])
        patterns = [x["pattern"] for x in bike["strength"]["exercises"]]
        self.assertEqual(patterns[:2], ["knee", "hinge"])

    def test_swing_is_not_impact(self):
        self.assertEqual(st.LIBRARY["kettlebell_swing"].pattern, "hip_power")

    def test_grip_only_when_justified(self):
        gravel = dict(sport="bike", category=None, goal_sports=["gravel"])
        plain = st.build_session(ctx({**GYM, "strength_session_minutes": 45}, **gravel), TODAY, "B", "build",
                                 reduction=None, week_sessions=[])
        self.assertNotIn("grip", [x["pattern"] for x in plain["strength"]["exercises"]])
        flagged = st.build_session(ctx({**GYM, "strength_session_minutes": 45, "strength_bike_handling": True},
                                       **gravel), TODAY, "B", "build", reduction=None, week_sessions=[])
        self.assertIn("grip", [x["pattern"] for x in flagged["strength"]["exercises"]])

    def test_material_limits_and_endurance_label(self):
        c = ctx({"strength_load_experience": "habitual", "strength_equipment": ["peso_corporal"]})
        built = st.build_session(c, TODAY, "M", "build", reduction=None, week_sessions=[])
        main = next(x for x in built["strength"]["exercises"] if x["role"] == "main")
        self.assertEqual(main["reps"], [12, 15])  # muscular endurance, not maximal strength
        for item in built["strength"]["exercises"]:
            self.assertIn("peso_corporal", st.LIBRARY[item["id"]].equipment)


class TimeBudgetTests(unittest.TestCase):
    def test_twenty_minutes_main_and_calf(self):
        """10K runner, 20 min, knows the leg press and calf raise: press 3×5 and calf; accessories left out."""
        sessions = [session("2026-12-12", [entry("prensa", 120, [5, 5, 5], 2), entry("gemelo", 40, [8, 8], 2)])]
        c = ctx({**GYM, "strength_session_minutes": 20}, sessions=sessions)
        built = st.build_session(c, TODAY, "M", "specific", reduction=None, week_sessions=[])
        ids = [x["id"] for x in built["strength"]["exercises"]]
        self.assertEqual(ids[:2], ["prensa", "gemelo"])
        self.assertLessEqual(built["duration_min"], 20)
        self.assertNotIn("jump", [x["role"] for x in built["strength"]["exercises"]])

    def test_unilateral_counts_both_sides(self):
        both = st.exercise_seconds(st.LIBRARY["zancada_split_squat"], RX8, True)
        one = st.exercise_seconds(st.LIBRARY["sentadilla_goblet"], RX8, True)
        self.assertGreater(both, one)

    def test_every_session_fits(self):
        for minutes in (20, 30, 45):
            c = ctx({**GYM, "strength_session_minutes": minutes, "strength_jump_experience": "habitual"})
            for focus in ("A", "B", "M"):
                built = st.build_session(c, TODAY, focus, "build", reduction=None, week_sessions=[])
                self.assertLessEqual(built["duration_min"], minutes)


class JumpTests(unittest.TestCase):
    def test_start_short_and_known(self):
        c = ctx({**GYM, "strength_jump_experience": "suaves"})
        self.assertEqual(st.jump_step(c, "base", None, []), (0, None))

    def test_progress_one_dimension_after_good_response(self):
        sessions = [session("2026-12-12", [entry("pogo", None, [10, 10], None)])]
        c = ctx({**GYM, "strength_jump_experience": "suaves"}, sessions=sessions)
        self.assertEqual(st.jump_step(c, "build", None, [])[0], 1)
        bad = [session("2026-12-12", [entry("pogo", None, [10, 10], None)], feedback={"soreness_limits": True})]
        c = ctx({**GYM, "strength_jump_experience": "suaves"}, sessions=bad)
        self.assertEqual(st.jump_step(c, "build", None, [])[0], 0)

    def test_hills_week_skips_jumps(self):
        c = ctx({**GYM, "strength_jump_experience": "habitual"})
        step, why = st.jump_step(c, "build", None, [{"sport": "running", "title": "Cuestas largas"}])
        self.assertIsNone(step)
        self.assertIn("cuestas", why)

    def test_cycling_cap(self):
        sessions = [session("2026-12-12", [entry("multisaltos", None, [5, 5, 5], None)])]
        c = ctx({**GYM, "strength_jump_experience": "habitual"}, sessions=sessions, sport="bike", category=None)
        self.assertLessEqual(st.jump_step(c, "build", None, [])[0], st.JUMP_CAP["bike"])


class LimitationTests(unittest.TestCase):
    def test_resolved_history_vetoes_nothing(self):
        c = ctx({**GYM, "strength_limitations": [{"type": "resuelto", "zone": "rodilla"}]})
        self.assertIsNone(st.blocked(st.LIBRARY["prensa"], c))

    def test_symptom_movement_is_omitted_without_known_alternative(self):
        profile = {**GYM, "strength_limitations": [{"type": "sintomas", "zone": "rodilla"}]}
        built = st.build_session(ctx(profile), TODAY, "M", "build", reduction=None, week_sessions=[])
        patterns = [x["pattern"] for x in built["strength"]["exercises"]]
        self.assertNotIn("knee", patterns)
        self.assertTrue(any("molestias" in o for o in built["strength"]["omitted"]))
        # an alternative the person already marked as tolerated is offered
        sessions = [session("2026-12-12", [entry("step_up", 10, [8, 8], 2, per_hand=True, tolerated=True)])]
        built = st.build_session(ctx(profile, sessions=sessions), TODAY, "M", "build", reduction=None, week_sessions=[])
        self.assertIn("step_up", [x["id"] for x in built["strength"]["exercises"]])

    def test_restricted_movement(self):
        profile = {**GYM, "strength_limitations": [{"type": "restriccion", "movement": "carga_espalda"}]}
        c = ctx(profile)
        self.assertEqual(st.blocked(st.LIBRARY["sentadilla"], c), "restricción")
        self.assertIsNone(st.blocked(st.LIBRARY["prensa"], c))

    def test_other_zone_never_generates_a_protocol(self):
        profile = {**GYM, "strength_limitations": [{"type": "sintomas", "zone": "otra", "note": "muñeca"}]}
        built = st.build_session(ctx(profile), TODAY, "M", "build", reduction=None, week_sessions=[])
        self.assertNotIn("isométric", built["description"].lower())


class ReductionAndPlacementTests(unittest.TestCase):
    def test_completing_the_plan_does_not_cut(self):
        """18 leg sets last week, as planned, with no feedback: no reduction."""
        monday = TODAY - timedelta(days=TODAY.weekday())
        weeks = []
        for w in range(1, 6):
            for d in (0, 3):
                day = (monday - timedelta(days=7 * w) + timedelta(days=d)).isoformat()
                weeks.append(session(day, [entry("prensa", 100, [5, 5, 5], 2), entry("peso_muerto_rumano", 60, [6, 6, 6], 2),
                                           entry("gemelo", 40, [8, 8, 8], 2)]))
        c = ctx(GYM, sessions=weeks)
        self.assertIsNone(st.week_reduction(c, "build", "normal", []))

    def test_one_reduction_with_several_reasons(self):
        fb = [session((TODAY - timedelta(days=3)).isoformat(), [entry("prensa", 100, [5, 5, 5], 2)],
                      feedback={"legs_heavy_key": True})]
        c = ctx(GYM, sessions=fb)
        reduction = st.week_reduction(c, "recovery", "controlled", ["TSB -25"])
        self.assertEqual(reduction["kind"], "half_nojump")
        self.assertIn("fatiga", reduction["cause"])
        self.assertEqual(len(reduction["also"]), 2)

    def test_placement_rules(self):
        c = ctx(GYM)
        days = [TODAY + timedelta(days=i) for i in range(7)]  # Thu … Wed
        quality = [days[1], days[5]]   # Fri, Tue
        long_day = days[3]             # Sun
        placed = st.place(c, 2, train_days=days, quality_days=quality, long_day=long_day, events={}, goals=[])
        chosen = [d for d, no_legs in placed if not no_legs]
        self.assertTrue(chosen)
        for day in chosen:
            self.assertNotIn(day + timedelta(days=1), set(quality) | {long_day})
        self.assertTrue(all((b - a).days >= 2 for a, b in zip(chosen, chosen[1:])))

    def test_margin_before_a_goal(self):
        c = ctx(GYM, category="marathon")
        days = [TODAY + timedelta(days=i) for i in range(7)]
        goal = [{"date": TODAY + timedelta(days=6), "priority": "A"}]
        placed = st.place(c, 2, train_days=days, quality_days=[], long_day=None, events={}, goals=goal)
        self.assertEqual(placed, [])

    def test_week_of_race_and_recovery(self):
        c = ctx(GYM)
        self.assertEqual(st.sessions_for_week(c, "race", 2, 0), 0)


class PlannerIntegrationTests(unittest.TestCase):
    def _goal(self, sports=("running",), km=10, when="2027-04-18"):
        return {"id": "g1", "priority": "A", "status": "active",
                "event": {"name": "Prueba", "start_date": when, "sports": list(sports),
                          "courses": [{"name": "p", "distance_km": km}]}}

    def _wellness(self):
        return {(TODAY - timedelta(days=i)).isoformat(): {"ctl": 45.0, "atl": 45.0} for i in range(30)}

    def test_zero_strength_keeps_plans_unchanged(self):
        availability = gp.Availability.from_payload({"strength_sessions": 0})
        plan = gp.build_goal_plan([self._goal()], today=TODAY, wellness_days=self._wellness(),
                                  availability=availability, profile=GYM)
        self.assertFalse([s for s in plan["sessions"] if s["sport"] == "strength"])
        self.assertNotIn("strength", plan["goal_plan"])

    def test_run_plan_gets_strength_by_goal(self):
        availability = gp.Availability.from_payload({"strength_sessions": 2})
        plan = gp.build_goal_plan([self._goal()], today=TODAY, wellness_days=self._wellness(),
                                  availability=availability, profile=GYM, strength_log=[])
        strength = [s for s in plan["sessions"] if s["sport"] == "strength"]
        self.assertTrue(strength)
        self.assertTrue(all(s.get("strength", {}).get("exercises") for s in strength))
        self.assertFalse([w for w in plan["goal_plan"]["warnings"] if w.startswith("Revisión de la fuerza")])

    def test_bike_plan_gets_strength_by_goal(self):
        availability = gp.Availability.from_payload({"strength_sessions": 2})
        goal = {"id": "b1", "priority": "A", "status": "active",
                "event": {"name": "Gran fondo", "start_date": "2027-05-16", "sports": ["cycling"],
                          "courses": [{"name": "p", "distance_km": 150, "elevation_m": 2000}]}}
        plan = gp.build_goal_plan([goal], today=TODAY, wellness_days=self._wellness(), availability=availability,
                                  profile=GYM, ftp=250)
        strength = [s for s in plan["sessions"] if s["sport"] == "strength"]
        self.assertTrue(strength)
        self.assertEqual(strength[0]["strength"]["exercises"][0]["pattern"], "knee")

    def test_validate_flags_problems(self):
        c = ctx({**GYM, "strength_limitations": [{"type": "restriccion", "movement": "carga_espalda"}]})
        fake = {"date": TODAY.isoformat(), "sport": "strength", "duration_min": 50,
                "strength": {"exercises": [{"id": "sentadilla", "load": None}], "minutes_available": 30}}
        problems = st.validate([fake], c, goals=[])
        self.assertTrue(any("Sentadilla" in p for p in problems))
        self.assertTrue(any("no cabe" in p for p in problems))


if __name__ == "__main__":
    unittest.main()
