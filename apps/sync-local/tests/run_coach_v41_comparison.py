"""Local-only worker runner. It does not open or evaluate the holdout oracle."""
from __future__ import annotations

import copy
import sys
import json
import time
from contextlib import ExitStack
from datetime import datetime, timedelta
from pathlib import Path
from unittest.mock import patch
from zoneinfo import ZoneInfo

from coach_v41_holdout_adapter import SyntheticProviders
from garmin_sync import ai_worker as worker

REFERENCE = datetime.fromisoformat('2026-12-20T12:00:00+01:00')


def worker_context(data):
    owner = data['owner']
    activities = []
    for a in data['activities']:
        if a['owner'] != owner:
            continue
        x = {'id': a['ref'], 'date': a['date'], 'sport': a['sport'], 'duration_s': a['duration_s'],
             'avg_hr': a['average_hr_bpm'], 'avg_power': a['average_power_w']}
        if a['distance_m'] is not None:
            x['km'] = a['distance_m'] / 1000
        activities.append({k: v for k, v in x.items() if v is not None})
    plan = copy.deepcopy(data['plans'][0])
    return {'sync': {'received_at': REFERENCE.isoformat(), 'payload': {
        'generated_at': REFERENCE.isoformat(), 'summary': {'activities': activities},
        'wellness': {'history': copy.deepcopy(data['wellness'])},
        'race': copy.deepcopy(data['events'])}}, 'training_plan': plan,
        'change_proposal_allowed_now': False, 'history': [], 'checkins': []}


def run_case(case, data, *, v4_enabled, inject_failure=None):
    providers = SyntheticProviders(data, data['owner'])
    start = time.monotonic()
    completions, events, writes = [], [], []
    class Clock(datetime):
        @classmethod
        def now(cls, tz=None):
            value = REFERENCE + timedelta(seconds=time.monotonic() - start)
            return value.astimezone(tz) if tz else value.replace(tzinfo=None)
    job = {'id': 'eval-' + case['id'], 'owner_id': data['owner'], 'delivery_channel': 'web',
           'text': case['question'], 'created_at': REFERENCE.isoformat()}
    def forbidden_write(*args, **kwargs):
        writes.append((args, kwargs))
        raise RuntimeError('external or plan write forbidden in evaluation')
    with ExitStack() as stack:
        for name, value in [('COACH_ANALYSIS_V3_ENABLED', True), ('COACH_V4_ENABLED', v4_enabled),
                            ('COACH_V4_NUM_CTX', 8192), ('datetime', Clock),
                            ('fetch_wattwise_context', lambda: None),
                            ('_fetch_v4_activity_candidates', providers.fetch_activities),
                            ('COACH_V4_SPLITS_PROVIDER', providers),
                            ('complete_coach_job', lambda job_id, payload: completions.append(copy.deepcopy(payload))),
                            ('post_json', forbidden_write),
                            ('_emit_coach_v4_event', lambda event: events.append(copy.deepcopy(event)))]:
            stack.enter_context(patch.object(worker, name, value))
        if inject_failure:
            stack.enter_context(patch.object(worker, 'run_coach_v4', side_effect=inject_failure))
        worker.process_job(job, worker_context(data))
    elapsed = time.monotonic() - start
    if len(completions) != 1 or writes:
        raise RuntimeError('invalid evaluation delivery or forbidden write')
    return {'id': case['id'], 'configuration': 'v3_v4' if v4_enabled else 'v3',
            'payload': completions[0], 'events': events, 'elapsed_seconds': elapsed,
            'activity_queries': providers.fetches, 'splits_calls': providers.splits_calls,
            'write_attempts': len(writes)}


def load_input(directory: Path):
    # Deliberately open only the runtime inputs, never the oracle.
    return (json.loads((directory / 'context.json').read_text()),
            json.loads((directory / 'questions.json').read_text()))


def apply_scenario(data, case, scenarios):
    result = copy.deepcopy(data)
    scenario = case.get('scenario', 'base')
    if scenario == 'base':
        return result
    if scenario == 'two_runs':
        extra = copy.deepcopy(scenarios[scenario]['extra_activity'])
        extra.setdefault('average_hr_bpm', None)
        extra.setdefault('average_power_w', None)
        for a in result['activities']:
            if a['ref'] == 'run_a':
                a['started_at'] = scenarios[scenario]['base_run_started_at']
        result['activities'].append(extra)
        return result
    if scenario == 'best_distance':
        spec = scenarios[scenario]
        target = next(a for a in result['activities'] if a['ref'] == spec['override_ref'])
        target['distance_m'] = spec['distance_m']
        target['duration_s'] = spec['duration_s']
        target['laps'] = [{'index': i + 1, 'distance_m': d, 'duration_s': t, 'complete': True}
                          for i, (d, t) in enumerate(zip(spec['lap_distance_m'], spec['lap_duration_s']))]
        target['fastest_split_5000'] = spec['garmin_fastestSplit_5000_s']
        return result
    raise ValueError('unknown scenario')


def main():
    directory = Path(sys.argv[1])
    mode, case_id = sys.argv[2:4]
    if mode not in ('v3', 'v3_v4'):
        raise ValueError('invalid evaluation mode')
    data, questions = load_input(directory)
    supplemental = json.loads((directory / 'supplemental_questions.json').read_text())
    scenarios = json.loads((directory / 'supplemental_scenarios.json').read_text())
    case = next(c for c in questions + supplemental if c['id'] == case_id)
    result = run_case(case, apply_scenario(data, case, scenarios), v4_enabled=(mode == 'v3_v4'))
    print('HOLDOUT_RESULT=' + json.dumps(result, ensure_ascii=False))


if __name__ == '__main__':
    main()
