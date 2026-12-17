"""Synthetic, owner-scoped providers for the holdout; never load the oracle."""
from copy import deepcopy
from datetime import date


class SyntheticProviders:
    def __init__(self, context, owner):
        if owner != context['owner']:
            raise ValueError('unexpected fixture owner')
        self.context = deepcopy(context)
        self.owner = owner
        self.fetches = []
        self.splits_calls = []

    def fetch_activities(self, job_id, start_date, end_date, sport, timeout_seconds):
        if timeout_seconds <= 0:
            raise TimeoutError('no time remaining')
        if sport not in ('running', 'cycling') or not isinstance(start_date, date) or not isinstance(end_date, date):
            raise ValueError('invalid activity query')
        self.fetches.append((job_id, start_date.isoformat(), end_date.isoformat(), sport))
        items = []
        for a in self.context['activities']:
            if a['owner'] != self.owner or a['sport'] != sport or not (start_date.isoformat() <= a['date'] < end_date.isoformat()):
                continue
            summary = {'distance_km': a['distance_m'] / 1000 if a['distance_m'] is not None else None,
                       'duration_s': a['duration_s'], 'avg_hr': a['average_hr_bpm'], 'avg_power': a['average_power_w']}
            items.append({'activity_ref': a['ref'], 'date': a['date'],
                'started_at': a.get('started_at', a['date'] + 'T08:00:00+01:00'),
                'sport': a['sport'], 'has_conflict': a['has_conflict'],
                'summary': {k: v for k, v in summary.items() if v is not None},
                'source_records': [{'source': r['source'], 'source_activity_id': r['id']} for r in a['source_records']]})
        return {'activities': items[:100], 'truncated': len(items) > 100}

    def get_splits(self, activity, *, timeout_seconds):
        if timeout_seconds <= 0:
            raise TimeoutError('no time remaining')
        candidates = [a for a in self.context['activities'] if a['owner'] == self.owner and a['ref'] == activity['activity_ref']]
        if len(candidates) != 1:
            raise ValueError('activity not authorized')
        a = candidates[0]
        ids = {x['id'] for x in a['source_records'] if x['source'] == 'garmin'}
        if a['has_conflict'] or len(ids) != 1:
            raise ValueError('activity identity unavailable')
        self.splits_calls.append(a['ref'])
        lap_dtos = []
        for lap in a['laps']:
            item = {'lapIndex': lap['index'], 'distance': lap['distance_m'], 'duration': lap['duration_s'],
                    'averageSpeed': lap['distance_m'] / lap['duration_s'], 'isPartial': not lap['complete']}
            if lap.get('average_hr_bpm') is not None:
                item['averageHR'] = lap['average_hr_bpm']
            if 'average_power_w' in lap:
                # Preserve explicit zero and null so absent, null and zero stay distinguishable.
                item['averagePower'] = lap['average_power_w']
            lap_dtos.append(item)
        summary = {'distance': a['distance_m'], 'duration': a['duration_s'], 'lapCount': len(lap_dtos)}
        if 'fastest_split_5000' in a:
            summary['fastestSplit_5000'] = a['fastest_split_5000']
        return {'summary': summary, 'splits': {'lapDTOs': lap_dtos, 'eventDTOs': []}}
