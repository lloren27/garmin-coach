import copy
from dataclasses import FrozenInstanceError, replace
from datetime import date, datetime, timezone
from decimal import Decimal, localcontext, ROUND_UP
import json
import os
from pathlib import Path
import sys
import unittest
from unittest.mock import patch

from garmin_sync.coach_analysis import build_analysis_facts, MatchState, Unit
from garmin_sync.coach_generation_context import build_snapshot, freeze

ROOT = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(ROOT / 'docs/restructuring/fase3_evaluacion'))
from verify_protocol import materialize, verify

FIXTURES = json.loads((ROOT / 'docs/restructuring/fase3_evaluacion/v1/fixtures.json').read_text())


def fixture(name='E01'):
    if name in FIXTURES['base_fixtures']:
        return copy.deepcopy(FIXTURES['base_fixtures'][name])
    return materialize(FIXTURES, next(v for v in FIXTURES['variants'] if v['id'] == name))


def snapshot(name='E01', question='analiza hoy', mutate=None, now=None):
    case = fixture(name)
    if mutate:
        mutate(case['estado_inicial']['extra_context'])
    return build_snapshot(question, case['estado_inicial'],
                          now=now or datetime.fromisoformat(case['now']))


class AnalysisTests(unittest.TestCase):
    def test_explicit_links_override_legacy_and_pending_is_not_confirmed(self):
        def mutate(x):
            x['training_plan']['sessions'][0].update(status='planned', activity_ids=['synthetic-g1', 'activity:synthetic-g1'], completed_activity_id='synthetic-g1')
        with patch.dict(os.environ, {
            'TRAINING_PLAN_ACTIVITY_LINKS_ENABLED': 'true',
            'TRAINING_PLAN_ACTIVITY_WRITES_ENABLED': 'false',
        }):
            result = build_analysis_facts(snapshot(mutate=mutate))
        self.assertEqual(len(result.matches), 1)
        self.assertEqual(result.matches[0].state, MatchState.PENDING)
        def confirmed(x):
            mutate(x)
            x['training_plan']['sessions'][0]['status'] = 'completed_as_planned'
        self.assertEqual(build_analysis_facts(snapshot(mutate=confirmed)).matches[0].state, MatchState.CONFIRMED)

    def test_database_uuid_matches_provider_activity_identity(self):
        def mutate(x):
            activity = x['recent_activities'][0]
            x['training_plan']['sessions'][0].update(
                status='planned', activity_ids=['db-uuid'],
                activity_sources={'db-uuid': [{'source': activity['source'], 'source_activity_id': str(activity['id'])}]})
        self.assertEqual(build_analysis_facts(snapshot(mutate=mutate)).matches[0].state, MatchState.PENDING)

    def test_confirmed_result_without_links_is_not_matched_to_a_random_activity(self):
        def mutate(x):
            x['training_plan']['sessions'][0].update(status='skipped', activity_ids=[])
        matches = build_analysis_facts(snapshot(mutate=mutate)).matches
        self.assertEqual(matches[0].state, MatchState.RESULT_WITHOUT_ACTIVITY)
        self.assertEqual(matches[0].result_status, 'skipped')
        self.assertFalse(matches[0].activity_refs)

    def test_frozen_protocol_unchanged(self):
        self.assertEqual(verify(), [])

    def test_reference_match_states(self):
        for name, state in [('E01', MatchState.IMPLAUSIBLE_SINGLE),
                            ('R01', MatchState.CANDIDATE),
                            ('MATCH-confirmed', MatchState.CONFIRMED),
                            ('MATCH-warmup', MatchState.IMPLAUSIBLE_SINGLE),
                            ('MATCH-multiple', MatchState.AMBIGUOUS_MULTIPLE),
                            ('MATCH-insufficient', MatchState.INSUFFICIENT_DATA),
                            ('MATCH-within', MatchState.CANDIDATE)]:
            with self.subTest(name=name):
                self.assertEqual(build_analysis_facts(snapshot(name)).matches[0].state, state)

    def test_implausible_retains_magnitudes_without_compliance(self):
        match = build_analysis_facts(snapshot()).matches[0]
        c = match.comparisons[0]
        self.assertEqual((c.observed, c.lower, c.upper), (6304, 2100, 2700))
        self.assertIsNone(c.delta)
        self.assertIsNone(c.percent)
        self.assertTrue(c.outside_band)

    def test_confirmed_duration_comparison(self):
        c = build_analysis_facts(snapshot('MATCH-confirmed')).matches[0].comparisons[0]
        self.assertEqual(c.delta, 3604)
        self.assertEqual(round(c.percent, 1), Decimal('133.5'))
        self.assertEqual(c.reference, 2700)

    def test_r01_distance_and_pace(self):
        result = build_analysis_facts(snapshot('R01'))
        c = result.matches[0].comparisons[0]
        self.assertEqual(c.unit, Unit.KILOMETRES)
        self.assertEqual(c.delta, Decimal('-5.99'))
        self.assertEqual(round(c.percent, 1), Decimal('-35.2'))
        pace = next(f for f in result.facts if f.metric == 'pace_s_per_km')
        self.assertEqual(round(pace.value), 305)
        self.assertEqual(pace.unit, Unit.SECONDS_PER_KM)
        self.assertEqual(len(pace.operand_refs), 2)
        self.assertIn('PACE_DURATION_BASIS_UNSPECIFIED', result.limitations)

    def test_range_boundaries_and_inside(self):
        for duration, reference, delta in [(2100, 2100, 0), (2400, 2400, 0),
                                            (2700, 2700, 0), (1800, 2100, -300)]:
            with self.subTest(duration=duration):
                result = build_analysis_facts(snapshot(mutate=lambda x: x['recent_activities'][0].update(duration_s=duration)))
                c = result.matches[0].comparisons[0]
                self.assertEqual((c.reference, c.delta), (reference, delta))

    def test_multiple_does_not_choose_by_ratio(self):
        result = build_analysis_facts(snapshot('MATCH-multiple'))
        self.assertEqual(len(result.matches[0].activity_refs), 2)
        self.assertEqual(result.matches[0].comparisons, ())

    def test_multiple_sessions_do_not_choose_one(self):
        def mutate(x):
            x['training_plan']['sessions'].append(dict(x['training_plan']['sessions'][0], id='other'))
        match = build_analysis_facts(snapshot(mutate=mutate)).matches[0]
        self.assertEqual(match.state, MatchState.AMBIGUOUS_MULTIPLE)
        self.assertEqual(match.comparisons, ())

    def test_conflicting_confirmed_links_are_not_selected(self):
        def mutate(x):
            session = x['training_plan']['sessions'][0]
            session['completed_activity_id'] = 'synthetic-g1'
            x['training_plan']['sessions'].append(dict(session, id='other'))
        match = build_analysis_facts(snapshot(mutate=mutate)).matches[0]
        self.assertEqual(match.state, MatchState.AMBIGUOUS_MULTIPLE)

    def test_invalid_link_does_not_become_candidate(self):
        def mutate(x):
            x['training_plan']['sessions'][0]['completed_activity_id'] = 'missing'
        match = build_analysis_facts(snapshot(mutate=mutate)).matches[0]
        self.assertEqual(match.state, MatchState.INSUFFICIENT_DATA)

    def test_all_comparable_dimensions_must_be_plausible(self):
        def mutate(x):
            x['training_plan']['sessions'][0]['distance_km'] = 20
        match = build_analysis_facts(snapshot(mutate=mutate)).matches[0]
        self.assertEqual(match.state, MatchState.IMPLAUSIBLE_SINGLE)
        self.assertEqual(len(match.comparisons), 2)
        self.assertTrue(all(c.percent is None for c in match.comparisons))

    def test_bad_duration_is_not_zero_or_a_pace(self):
        for bad in [0, -1, float('nan'), float('inf'), True]:
            with self.subTest(bad=bad):
                result = build_analysis_facts(snapshot(mutate=lambda x: x['recent_activities'][0].update(duration_s=bad)))
                self.assertEqual(result.matches[0].state, MatchState.INSUFFICIENT_DATA)
                self.assertFalse(any(f.metric == 'pace_s_per_km' for f in result.facts))

    def test_reversed_plan_range_is_not_compared(self):
        def mutate(x):
            x['training_plan']['sessions'][0].update(duration_min=45, duration_max=35)
        result = build_analysis_facts(snapshot(mutate=mutate))
        self.assertEqual(result.matches[0].state, MatchState.INSUFFICIENT_DATA)
        self.assertIn('INVALID_PLAN_RANGE', result.limitations)

    def test_incomplete_range_does_not_become_scalar_target(self):
        def mutate(x):
            x['training_plan']['sessions'][0].pop('duration_max')
        result = build_analysis_facts(snapshot(mutate=mutate))
        self.assertEqual(result.matches[0].state, MatchState.INSUFFICIENT_DATA)
        self.assertEqual(result.matches[0].comparisons, ())

    def test_coverage_error_is_not_no_activity(self):
        result = build_analysis_facts(snapshot('E07'))
        self.assertNotIn('ACTIVITY_NOT_RECORDED', result.limitations)
        self.assertIn('DATA_COVERAGE_INCOMPLETE', result.limitations)
        self.assertEqual(result.matches[0].state, MatchState.INSUFFICIENT_DATA)

    def test_absence_requires_explicit_period_coverage(self):
        def mutate(x):
            x['activity_provider_status'] = {
                'garmin': {'status': 'ok', 'records_received': 0,
                           'last_success_at': '2026-10-03T21:00:00+02:00',
                           'period_start': '2026-10-03', 'period_end': '2026-10-03'},
                'strava': {'status': 'disabled'}, 'zepp': {'status': 'disabled'}}
        snap = snapshot('E07', mutate=mutate)
        self.assertIn('ACTIVITY_NOT_RECORDED', build_analysis_facts(snap).limitations)
        statuses = {k: dict(v) for k, v in snap.provider_status.items()}
        statuses['garmin.activities']['period_end'] = '2026-10-02'
        result = build_analysis_facts(replace(snap, provider_status=freeze(statuses)))
        self.assertNotIn('ACTIVITY_NOT_RECORDED', result.limitations)

    def test_symptom_and_wellness_preserve_source(self):
        result = build_analysis_facts(snapshot('E10'))
        pain = next(f for f in result.facts if f.metric == 'pain')
        self.assertIs(pain.value, True)
        self.assertEqual(pain.source, 'checkin')
        sleep = next(f for f in result.facts if f.metric == 'total_minutes')
        self.assertEqual((sleep.value, sleep.unit, sleep.source), (430, Unit.MINUTES, 'zepp'))
        self.assertIn('WELLNESS_BASELINE_NOT_ESTABLISHED', result.limitations)

    def test_stale_wellness_is_not_borrowed_into_today(self):
        result = build_analysis_facts(snapshot('E06'))
        self.assertFalse(any(f.metric == 'total_minutes' for f in result.facts))
        self.assertIn('DATA_COVERAGE_INCOMPLETE', result.limitations)

    def test_component_scope_and_utc_midnight(self):
        snap = snapshot(question='analiza hoy y dime qué hacer mañana',
                        now=datetime(2026, 10, 3, 22, 30, tzinfo=timezone.utc))
        result = build_analysis_facts(snap)
        self.assertEqual(result.observed_dates, (date(2026, 10, 4),))
        self.assertEqual(result.facts, ())
        advice = build_analysis_facts(snap, component_index=1)
        self.assertEqual(advice.facts, ())
        self.assertIn('NO_OBSERVED_SCOPE', advice.limitations)

    def test_latest_activity_tie_not_chosen_by_id(self):
        result = build_analysis_facts(snapshot('MATCH-multiple', question='analiza la última actividad'))
        self.assertIn('INCOMPARABLE_ACTIVITY_TIME', result.limitations)
        self.assertEqual(result.facts, ())

    def test_latest_cycling_uses_utc_order_even_across_local_dates(self):
        def mutate(x):
            x['recent_activities'] = [
                {'id': 'bike-a', 'source': 'garmin', 'sport': 'cycling',
                 'date': '2026-10-13', 'local_date': '2026-10-13',
                 'started_at_utc': '2026-10-13T22:55:00Z', 'time_context': 'Europe/Madrid',
                 'duration_s': 1800, 'km': 8},
                {'id': 'bike-b', 'source': 'strava', 'sport': 'cycling',
                 'date': '2026-10-14', 'local_date': '2026-10-14',
                 'started_at_utc': '2026-10-13T23:50:00+01:00', 'time_context': 'Europe/Madrid',
                 'duration_s': 3600, 'km': 20},
                {'id': 'run-newer', 'source': 'garmin', 'sport': 'running',
                 'date': '2026-10-14', 'local_date': '2026-10-14',
                 'started_at_utc': '2026-10-14T00:00:00+01:00', 'time_context': 'Europe/Madrid',
                 'duration_s': 2400, 'km': 7},
            ]
        result = build_analysis_facts(snapshot(question='analiza mi última actividad de bici', mutate=mutate,
            now=datetime(2026, 10, 15, tzinfo=timezone.utc)))
        self.assertEqual(result.observed_dates, (date(2026, 10, 13),))
        self.assertEqual({ref for f in result.facts for ref in f.source_refs}, {'activity:bike-a'})

    def test_legacy_latest_activity_clarifies_instead_of_using_input_order(self):
        def mutate(x):
            x['recent_activities'] = [
                {'id': 'old-a', 'source': 'garmin', 'sport': 'cycling',
                 'date': '2026-10-13', 'duration_s': 1800, 'km': 8},
                {'id': 'old-b', 'source': 'strava', 'sport': 'cycling',
                 'date': '2026-10-12', 'duration_s': 2400, 'km': 10},
            ]
        result = build_analysis_facts(snapshot(question='analiza mi última actividad de bici', mutate=mutate,
            now=datetime(2026, 10, 15, tzinfo=timezone.utc)))
        self.assertEqual(result.facts, ())
        self.assertIn('INCOMPARABLE_ACTIVITY_TIME', result.limitations)

    def test_naive_local_times_order_only_in_the_same_known_context(self):
        rows = [
            {'id': 'bike-early', 'source': 'garmin', 'sport': 'cycling', 'date': '2026-10-13',
             'local_date': '2026-10-13', 'started_at': '2026-10-13T07:00:00',
             'time_context': 'Europe/Madrid', 'duration_s': 1800, 'km': 8},
            {'id': 'bike-late', 'source': 'strava', 'sport': 'cycling', 'date': '2026-10-13',
             'local_date': '2026-10-13', 'started_at': '2026-10-13T08:00:00',
             'time_context': 'Europe/Madrid', 'duration_s': 2400, 'km': 10},
        ]
        result = build_analysis_facts(snapshot(question='analiza mi última actividad de bici',
            mutate=lambda x: x.update(recent_activities=rows),
            now=datetime(2026, 10, 15, tzinfo=timezone.utc)))
        self.assertEqual({ref for f in result.facts for ref in f.source_refs}, {'activity:bike-late'})
        rows[0]['time_context'] = 'America/New_York'
        incomparable = build_analysis_facts(snapshot(question='analiza mi última actividad de bici',
            mutate=lambda x: x.update(recent_activities=rows),
            now=datetime(2026, 10, 15, tzinfo=timezone.utc)))
        self.assertIn('INCOMPARABLE_ACTIVITY_TIME', incomparable.limitations)
        self.assertEqual(incomparable.facts, ())

    def test_latest_sport_is_limited_to_120_days_and_needs_complete_coverage_for_absence(self):
        def mutate(x):
            x['recent_activities'] = []
            x['activity_provider_status'] = {
                'garmin': {'status': 'ok', 'records_received': 0,
                           'last_success_at': '2026-10-15T01:00:00+02:00',
                           'period_start': '2026-06-16', 'period_end': '2026-10-15'},
                'strava': {'status': 'ok', 'records_received': 0,
                           'last_success_at': '2026-10-15T01:00:00+02:00',
                           'period_start': '2026-06-16', 'period_end': '2026-10-15'},
                'zepp': {'status': 'disabled'},
            }
        result = build_analysis_facts(snapshot(question='analiza mi última actividad de bici', mutate=mutate,
            now=datetime(2026, 10, 15, tzinfo=timezone.utc)))
        self.assertIn('CYCLING_NOT_RECORDED_IN_WINDOW', result.limitations)
        partial = build_analysis_facts(snapshot(question='analiza mi última actividad de bici',
            mutate=lambda x: x.update(activity_provider_status={'garmin': {'status': 'ok',
                'records_received': 0, 'last_success_at': '2026-10-15T01:00:00+02:00',
                'period_start': '2026-08-01', 'period_end': '2026-10-15'}}),
            now=datetime(2026, 10, 15, tzinfo=timezone.utc)))
        self.assertNotIn('CYCLING_NOT_RECORDED_IN_WINDOW', partial.limitations)
        self.assertIn('DATA_COVERAGE_INCOMPLETE', partial.limitations)

        def outside_window(x):
            mutate(x)
            x['recent_activities'] = [{'id': 'old-bike', 'source': 'garmin', 'sport': 'cycling',
                'date': '2026-06-16', 'local_date': '2026-06-16',
                'started_at_utc': '2026-06-16T06:00:00Z', 'time_context': 'Europe/Madrid',
                'duration_s': 3600, 'km': 20}]
        outside = build_analysis_facts(snapshot(question='analiza mi última actividad de bici',
            mutate=outside_window, now=datetime(2026, 10, 15, tzinfo=timezone.utc)))
        self.assertIn('CYCLING_NOT_RECORDED_IN_WINDOW', outside.limitations)
        self.assertEqual(outside.facts, ())

    def test_identical_utc_starts_are_not_broken_by_id(self):
        def mutate(x):
            x['recent_activities'] = [
                {'id': 'bike-a', 'sport': 'cycling', 'date': '2026-10-13', 'local_date': '2026-10-13',
                 'started_at_utc': '2026-10-13T22:00:00Z', 'time_context': 'Europe/Madrid',
                 'duration_s': 1800, 'km': 8},
                {'id': 'bike-z', 'sport': 'cycling', 'date': '2026-10-13', 'local_date': '2026-10-13',
                 'started_at_utc': '2026-10-14T00:00:00+02:00', 'time_context': 'Europe/Madrid',
                 'duration_s': 2400, 'km': 10},
            ]
        result = build_analysis_facts(snapshot(question='analiza mi última actividad de bici', mutate=mutate,
            now=datetime(2026, 10, 15, tzinfo=timezone.utc)))
        self.assertIn('INCOMPARABLE_ACTIVITY_TIME', result.limitations)
        self.assertEqual(result.facts, ())

    def test_latest_multisport_newer_than_cycling_requires_confirmation(self):
        def mutate(x):
            x['recent_activities'] = [
                {'id': 'bike', 'source': 'garmin', 'sport': 'cycling', 'date': '2026-10-13',
                 'local_date': '2026-10-13', 'started_at_utc': '2026-10-13T06:00:00Z',
                 'time_context': 'Europe/Madrid', 'duration_s': 1800, 'km': 8},
                {'id': 'triathlon', 'source': 'garmin', 'sport': 'multisport', 'date': '2026-10-14',
                 'local_date': '2026-10-14', 'started_at_utc': '2026-10-14T06:00:00Z',
                 'time_context': 'Europe/Madrid', 'duration_s': 7200},
            ]
        result = build_analysis_facts(snapshot(question='analiza mi última actividad de bici', mutate=mutate,
            now=datetime(2026, 10, 15, tzinfo=timezone.utc)))
        self.assertEqual(result.facts, ())
        self.assertIn('MULTISPORT_ACTIVITY_CONFIRMATION', result.limitations)

    def test_plan_query_reads_future_sessions_and_filters_by_sport(self):
        def mutate(x):
            x['recent_activities'] = []
            x['training_plan']['sessions'] = [
                {'id': 'bike-plan', 'date': '2026-10-04', 'status': 'planned',
                 'sport': 'cycling', 'duration_min': 60, 'duration_max': 90},
                {'id': 'run-plan', 'date': '2026-10-04', 'status': 'planned',
                 'sport': 'running', 'duration_min': 30, 'duration_max': 45},
            ]
        result = build_analysis_facts(snapshot(question='qué sesión de bici tengo mañana', mutate=mutate,
            now=datetime(2026, 10, 3, 12, tzinfo=timezone.utc)))
        self.assertEqual({f.source_refs[0] for f in result.facts if f.source == 'training_plan'},
                         {'session:bike-plan'})
        self.assertEqual(result.matches, ())
        self.assertNotIn('ACTIVITY_NOT_RECORDED', result.limitations)

    def test_plan_query_with_unknown_sport_requires_confirmation(self):
        def mutate(x):
            x['recent_activities'] = []
            x['training_plan']['sessions'] = [
                {'id': 'unknown-plan', 'date': '2026-10-04', 'status': 'planned',
                 'duration_min': 60, 'duration_max': 90},
            ]
        result = build_analysis_facts(snapshot(question='qué sesión de bici tengo mañana', mutate=mutate,
            now=datetime(2026, 10, 3, 12, tzinfo=timezone.utc)))
        self.assertIn('PLAN_SESSION_SPORT_UNKNOWN', result.limitations)
        self.assertEqual(result.matches, ())

    def test_plan_query_without_matching_sport_is_explicit(self):
        def mutate(x):
            x['recent_activities'] = []
            x['training_plan']['sessions'] = [
                {'id': 'run-plan', 'date': '2026-10-04', 'status': 'planned',
                 'sport': 'running', 'duration_min': 30, 'duration_max': 45},
            ]
        result = build_analysis_facts(snapshot(question='qué sesión de bici tengo mañana', mutate=mutate,
            now=datetime(2026, 10, 3, 12, tzinfo=timezone.utc)))
        self.assertIn('PLAN_SPORT_NOT_PLANNED', result.limitations)
        self.assertFalse(any(f.sport == 'running' for f in result.facts))

    def test_same_day_activities_remain_separate(self):
        def mutate(x):
            x['recent_activities'] = [
                {'id': 'ride-a', 'source': 'garmin', 'sport': 'cycling', 'date': '2026-10-03',
                 'local_date': '2026-10-03', 'started_at_utc': '2026-10-03T07:00:00Z',
                 'time_context': 'Europe/Madrid', 'duration_s': 1800, 'km': 8},
                {'id': 'ride-b', 'source': 'garmin', 'sport': 'cycling', 'date': '2026-10-03',
                 'local_date': '2026-10-03', 'started_at_utc': '2026-10-03T10:00:00Z',
                 'time_context': 'Europe/Madrid', 'duration_s': 2400, 'km': 12},
            ]
            x['training_plan']['sessions'] = []
        result = build_analysis_facts(snapshot(question='analiza las actividades de bici de hoy', mutate=mutate))
        self.assertEqual({ref for f in result.facts if f.metric in {'duration_s', 'distance_km'}
                          for ref in f.source_refs},
                         {'activity:ride-a', 'activity:ride-b'})

    def test_max_hr_facts_preserve_all_valid_source_values_and_scope(self):
        def mutate(x):
            x['recent_activities'] = [{
                'id': 'run-dedup', 'source': 'garmin', 'sport': 'running',
                'date': '2026-10-03', 'local_date': '2026-10-03',
                'started_at_utc': '2026-10-03T07:00:00Z', 'time_context': 'Europe/Madrid',
                'duration_s': 1800, 'km': 5, 'avg_hr': 140, 'max_hr': 188,
                'source_records': [
                    {'source': 'garmin', 'source_activity_id': 'g-run', 'metrics': {'max_hr': 188}},
                    {'source': 'strava', 'source_activity_id': 's-run', 'metrics': {'max_hr': 176}},
                ],
            }]
        result = build_analysis_facts(snapshot(question='¿Cuál fue mi FC máxima en la carrera de hoy?',
            mutate=mutate, now=datetime(2026, 10, 3, 12, tzinfo=timezone.utc)))
        heart_rates = [fact for fact in result.facts if fact.metric == 'max_hr']
        self.assertEqual({(fact.value, fact.source, fact.date, fact.sport, fact.source_refs[0])
                          for fact in heart_rates}, {
            (188, 'garmin', date(2026, 10, 3), 'running', 'activity:run-dedup'),
            (176, 'strava', date(2026, 10, 3), 'running', 'activity:run-dedup'),
        })

    def test_invalid_or_missing_max_hr_is_not_replaced_by_average_hr(self):
        for invalid in (0, None, float('nan'), 29, 251):
            with self.subTest(invalid=invalid):
                def mutate(x):
                    row = {'id': 'run', 'source': 'garmin', 'sport': 'running',
                           'date': '2026-10-03', 'local_date': '2026-10-03',
                           'started_at_utc': '2026-10-03T07:00:00Z',
                           'time_context': 'Europe/Madrid', 'avg_hr': 141}
                    if invalid is not None:
                        row['max_hr'] = invalid
                    x['recent_activities'] = [row]
                result = build_analysis_facts(snapshot(question='FC máxima de mi carrera de hoy',
                    mutate=mutate, now=datetime(2026, 10, 3, 12, tzinfo=timezone.utc)))
                self.assertFalse(any(fact.metric == 'max_hr' for fact in result.facts))
                self.assertIn('ACTIVITY_METRIC_UNAVAILABLE', result.limitations)

    def test_max_hr_facts_for_multiple_same_day_activities_keep_separate_refs(self):
        def mutate(x):
            x['recent_activities'] = [
                {'id': 'run-a', 'source': 'garmin', 'sport': 'running', 'date': '2026-10-03',
                 'local_date': '2026-10-03', 'started_at_utc': '2026-10-03T07:00:00Z',
                 'time_context': 'Europe/Madrid', 'max_hr': 175},
                {'id': 'run-b', 'source': 'strava', 'sport': 'running', 'date': '2026-10-03',
                 'local_date': '2026-10-03', 'started_at_utc': '2026-10-03T10:00:00Z',
                 'time_context': 'Europe/Madrid', 'max_hr': 181},
            ]
        result = build_analysis_facts(snapshot(question='pulso máximo en mis actividades de carrera de hoy',
            mutate=mutate, now=datetime(2026, 10, 3, 12, tzinfo=timezone.utc)))
        facts = [fact for fact in result.facts if fact.metric == 'max_hr']
        self.assertEqual({ref for fact in facts for ref in fact.source_refs},
                         {'activity:run-a', 'activity:run-b'})

    def test_deep_immutability_determinism_and_operand_references(self):
        snap = snapshot('MATCH-confirmed')
        before = snap.public_context()
        result = build_analysis_facts(snap)
        self.assertEqual(result, build_analysis_facts(snap))
        self.assertEqual(before, snap.public_context())
        ids = {f.id for f in result.facts}
        self.assertEqual(len(ids), len(result.facts))
        for fact in result.facts:
            self.assertTrue(set(fact.operand_refs) <= ids)
            self.assertIs(type(fact.date), date)
            for ref in fact.source_refs:
                self.assertTrue(ref in snap.evidence or ref.removeprefix('session:') in snap.sessions)
        with self.assertRaises(FrozenInstanceError):
            result.facts[0].value = 0
        with self.assertRaises(TypeError):
            result.provider_status['garmin.activities']['state'] = 'available'

    def test_mixed_sports_not_summed(self):
        result = build_analysis_facts(snapshot('E09'))
        self.assertIn('MULTISPORT_COMPONENTS_SEPARATE', result.limitations)
        self.assertEqual({f.sport for f in result.facts if f.metric == 'duration_s'},
                         {'running', 'cycling', 'strength'})

    def test_decimal_context_does_not_change_facts(self):
        snap = snapshot('R01')
        expected = build_analysis_facts(snap)
        with localcontext() as ctx:
            ctx.prec = 6
            ctx.rounding = ROUND_UP
            self.assertEqual(build_analysis_facts(snap), expected)

    def test_secondary_provenance_is_detached_and_immutable(self):
        def mutate(x):
            x['recent_activities'][0]['source_records'] = [
                {'source': 'garmin', 'source_activity_id': 'synthetic-g1'},
                {'source': 'strava', 'source_activity_id': 'secondary'}]
        result = build_analysis_facts(snapshot(mutate=mutate))
        duration = next(f for f in result.facts if f.metric == 'duration_s')
        self.assertEqual(duration.source_records[1]['source'], 'strava')
        with self.assertRaises(TypeError):
            duration.source_records[1]['source'] = 'unknown'
        self.assertEqual(duration.coverage, 'unknown')

    def test_no_plan_available_vs_no_plan_context(self):
        result = build_analysis_facts(snapshot('E08'))
        self.assertEqual(result.matches[0].state, MatchState.NONE)
        result = build_analysis_facts(snapshot(mutate=lambda x: x.pop('training_plan')))
        self.assertEqual(result.matches[0].state, MatchState.INSUFFICIENT_DATA)

    def test_two_analysis_components_keep_own_dates(self):
        result = snapshot(question='analiza ayer y analiza hoy')
        yesterday = build_analysis_facts(result, 0)
        today = build_analysis_facts(result, 1)
        self.assertEqual(yesterday.facts, ())
        self.assertTrue(today.facts)
        self.assertTrue(all(f.date == date(2026, 10, 3) for f in today.facts))
        self.assertTrue(all(f.id.startswith('c1:') for f in today.facts))

    def test_dst_day_preserves_local_date(self):
        def mutate(x):
            x['recent_activities'][0]['date'] = '2026-10-25'
            x['training_plan']['sessions'][0]['date'] = '2026-10-25'
        for hour in (0, 1):
            result = build_analysis_facts(snapshot(mutate=mutate,
                now=datetime(2026, 10, 25, hour, 30, tzinfo=timezone.utc)))
            self.assertEqual(result.observed_dates, (date(2026, 10, 25),))
            self.assertEqual(result.matches[0].state, MatchState.IMPLAUSIBLE_SINGLE)


if __name__ == '__main__':
    unittest.main()
