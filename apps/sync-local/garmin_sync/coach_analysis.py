"""Pure, component-scoped observations and plan comparisons.

No selector, rendering, model calls, storage or plan decisions live here.
The validated snapshot is the sole authority; missing information stays missing.
"""
from __future__ import annotations

from .coach_plan_links import activity_ids, has_links, matches_activity, result_confirmed, component_sports, has_multiple_components

from collections.abc import Mapping
from dataclasses import dataclass
from datetime import date, datetime, timedelta, timezone
from decimal import Context, Decimal, localcontext
from enum import Enum
from zoneinfo import ZoneInfo

from .coach_generation_context import ContextSnapshot, freeze
from .coach_intent import ActivityMetric, CoachIntent, DateSelector


class Unit(str, Enum):
    SECONDS = 's'
    MINUTES = 'min'
    KILOMETRES = 'km'
    SECONDS_PER_KM = 's/km'
    BPM = 'bpm'
    WATTS = 'W'
    SCORE = 'score'
    BOOLEAN = 'boolean'
    TRIMP = 'trimp'
    TSS = 'tss'
    MUSCULAR_LOAD = 'muscular_load'
    PERCENT = '%'


class MatchState(str, Enum):
    CONFIRMED = 'confirmed'
    PENDING = 'pending_result'
    RESULT_WITHOUT_ACTIVITY = 'result_without_activity'
    CANDIDATE = 'candidate'
    AMBIGUOUS_MULTIPLE = 'ambiguous_multiple'
    IMPLAUSIBLE_SINGLE = 'implausible_single'
    INSUFFICIENT_DATA = 'insufficient_data'
    NONE = 'none'


@dataclass(frozen=True)
class AnalysisFact:
    id: str
    metric: str
    value: Decimal | bool
    unit: Unit
    date: date
    sport: str | None
    source: str
    source_refs: tuple[str, ...]
    freshness: str
    source_records: tuple = ()
    operand_refs: tuple[str, ...] = ()
    formula: str | None = None
    coverage: str = 'unknown'


@dataclass(frozen=True)
class MagnitudeComparison:
    metric: str
    unit: Unit
    observed: Decimal
    lower: Decimal
    upper: Decimal
    reference: Decimal
    outside_band: bool
    operand_refs: tuple[str, ...]
    delta: Decimal | None = None
    percent: Decimal | None = None


@dataclass(frozen=True)
class PlanMatch:
    date: date
    sport: str | None
    state: MatchState
    activity_refs: tuple[str, ...]
    session_refs: tuple[str, ...]
    comparisons: tuple[MagnitudeComparison, ...] = ()
    result_status: str | None = None


@dataclass(frozen=True)
class AnalysisFacts:
    snapshot_id: str
    component_index: int
    observed_dates: tuple[date, ...]
    facts: tuple[AnalysisFact, ...]
    matches: tuple[PlanMatch, ...]
    limitations: tuple[str, ...]
    provider_status: Mapping


_UNITS = {
    'duration_s': Unit.SECONDS, 'distance_km': Unit.KILOMETRES,
    'duration_min': Unit.MINUTES, 'duration_max': Unit.MINUTES,
    'total_minutes': Unit.MINUTES, 'deep_minutes': Unit.MINUTES,
    'rem_minutes': Unit.MINUTES, 'light_minutes': Unit.MINUTES,
    'awake_minutes': Unit.MINUTES, 'sleep_seconds': Unit.SECONDS,
    'avg_hr': Unit.BPM, 'max_hr': Unit.BPM, 'resting_hr': Unit.BPM,
    'avg_power': Unit.WATTS, 'avg_power_w': Unit.WATTS,
    'score': Unit.SCORE, 'stress_avg': Unit.SCORE,
    'trimp': Unit.TRIMP, 'tss': Unit.TSS, 'load_score_7d': Unit.MUSCULAR_LOAD,
    'pain': Unit.BOOLEAN, 'soreness': Unit.BOOLEAN,
}
_POSITIVE = {'duration_s', 'duration_min', 'duration_max', 'distance_km'}


def _number(value) -> Decimal | None:
    if isinstance(value, bool) or not isinstance(value, (int, float, Decimal)):
        return None
    number = Decimal(str(value))
    return number if number.is_finite() else None


def _day(value) -> date | None:
    if type(value) is date:
        return value
    try:
        return date.fromisoformat(value) if isinstance(value, str) else None
    except ValueError:
        return None


def _covered_empty(snapshot: ContextSnapshot, day: date) -> bool:
    """Only explicit, fresh, date-bounded empty activity coverage proves absence."""
    statuses = [s for s in snapshot.provider_status.values()
                if s.get('scope') == 'activities' and s.get('state') != 'not_configured']
    return bool(statuses) and all(
        s.get('state') == 'no_activity'
        and (start := _day(s.get('period_start'))) is not None
        and (end := _day(s.get('period_end'))) is not None
        and start <= day <= end
        and day.isoformat() not in (s.get('failed_dates') or ())
        for s in statuses)


def _covered_interval(snapshot: ContextSnapshot, start: date, end: date) -> bool:
    providers = [s for s in snapshot.provider_status.values()
                 if s.get('scope') == 'activities' and s.get('state') != 'not_configured']
    return bool(providers) and all(
        s.get('state') in {'available', 'no_activity'}
        and (period_start := _day(s.get('period_start'))) is not None
        and (period_end := _day(s.get('period_end'))) is not None
        and period_start <= start and period_end >= end
        and not any(start <= failed <= end for value in (s.get('failed_dates') or ())
                    if (failed := _day(value)) is not None)
        for s in providers)


def _utc_instant(value):
    if not isinstance(value, str) or not value:
        return None
    try:
        parsed = datetime.fromisoformat(value.replace('Z', '+00:00'))
    except ValueError:
        return None
    if parsed.tzinfo is None or parsed.utcoffset() is None:
        return None
    return parsed.astimezone(timezone.utc)


def _local_context_instant(value, context):
    if not isinstance(value, str) or not isinstance(context, str) or not context:
        return None
    try:
        parsed = datetime.fromisoformat(value.replace('Z', '+00:00'))
        # `started_at` historically carried a synthesized offset for local
        # wall-clock values. Reapply the declared zone to the wall fields;
        # only `started_at_utc` is accepted as an absolute source timestamp.
        return parsed.replace(tzinfo=None).replace(tzinfo=ZoneInfo(context)).astimezone(timezone.utc)
    except (ValueError, KeyError):
        return None


def build_analysis_facts(snapshot: ContextSnapshot, component_index: int = 0) -> AnalysisFacts:
    """Build immutable facts for this component's observed dates only.

    Advice dates never become observations. Unresolved scope returns no facts.
    Decimal arithmetic uses a local precision independent of the caller's context.
    """
    if snapshot.now.tzinfo is None or snapshot.now.utcoffset() is None:
        raise ValueError('snapshot.now must be timezone-aware')
    if type(component_index) is not int or not 0 <= component_index < len(snapshot.intent.components):
        raise ValueError('invalid component index')
    with localcontext(Context(prec=28)):
        return _build(snapshot, component_index)


def _build(snapshot, index):
    component = snapshot.intent.components[index]
    today = snapshot.now.astimezone(ZoneInfo('Europe/Madrid')).date()
    limits, facts, matches = set(), [], []
    observed_dates = tuple(sorted(set(d for d in component.observed_dates if d <= today)))
    plan_dates = (component.advice_dates if component.intent is CoachIntent.CONSULT_PLAN else ())
    dates = tuple(sorted(set((*observed_dates, *plan_dates))))
    latest_refs = None
    if len(observed_dates) != len(component.observed_dates):
        limits.add('FUTURE_OBSERVATIONS_EXCLUDED')
    if component.selector in (DateSelector.LATEST_ACTIVITY, DateSelector.LATEST_TRAINING_DAY):
        window_start = today - timedelta(days=120)
        activities = [e for e in snapshot.evidence.values() if e.kind == 'activity'
                      and (d := _day(e.local_date or e.date)) is not None
                      and window_start <= d <= today]
        if component.selector is DateSelector.LATEST_TRAINING_DAY:
            dates = (max(_day(e.local_date or e.date) for e in activities),) if activities else ()
        else:
            requested_sport = component.sport.value if component.sport else None
            matching = [e for e in activities if requested_sport is None or e.sport == requested_sport]
            multisport = [e for e in activities if requested_sport is not None and e.sport == 'multisport']
            candidates = matching + multisport
            contexts = {e.time_context for e in candidates if e.time_context}
            has_local_only = any(_utc_instant(e.started_at_utc) is None for e in candidates)
            can_compare_local = (not has_local_only or (len(contexts) == 1
                                and all(e.time_context for e in candidates)))
            def instant(e):
                return _utc_instant(e.started_at_utc) or _local_context_instant(e.started_at_local, e.time_context)
            if matching and (not can_compare_local or any(instant(e) is None for e in matching)):
                limits.add('INCOMPARABLE_ACTIVITY_TIME')
                dates = ()
            elif matching:
                ordered = sorted(matching, key=instant, reverse=True)
                latest = instant(ordered[0])
                if len(ordered) > 1 and instant(ordered[1]) == latest:
                    limits.add('INCOMPARABLE_ACTIVITY_TIME')
                    dates = ()
                elif any(instant(e) is not None and instant(e) > latest for e in multisport):
                    limits.add('MULTISPORT_ACTIVITY_CONFIRMATION')
                    dates = ()
                else:
                    selected = ordered[0]
                    dates = (_day(selected.local_date or selected.date),)
                    latest_refs = {selected.id}
            elif multisport:
                limits.add('MULTISPORT_ACTIVITY_CONFIRMATION')
                dates = ()
            elif _covered_interval(snapshot, window_start, today):
                limits.add(f'{requested_sport.upper()}_NOT_RECORDED_IN_WINDOW' if requested_sport else 'ACTIVITY_NOT_RECORDED_IN_WINDOW')
                dates = ()
            else:
                limits.add('DATA_COVERAGE_INCOMPLETE')
                dates = ()
    if component.selector in (DateSelector.LATEST_ACTIVITY, DateSelector.LATEST_TRAINING_DAY):
        observed_dates = dates
    if not dates:
        limits.add('NO_OBSERVED_SCOPE')
    evidence = [e for e in snapshot.evidence.values() if _day(e.local_date or e.date) in observed_dates
                and e.kind != 'plan' and (component.metric is None or e.kind == 'activity')
                and (latest_refs is None or e.id in latest_refs)]
    evidence.sort(key=lambda e: e.id)
    sessions = {k: s for k, s in snapshot.sessions.items() if component.metric is None
                and _day(s.get('date')) in dates
                and (component.intent is not CoachIntent.CONSULT_PLAN
                     or s.get('status') in (None, 'planned') and not has_links(s))}
    if component.intent is CoachIntent.CONSULT_PLAN and component.sport:
        requested_sport = component.sport.value
        scoped_sessions = [s for s in sessions.values() if _day(s.get('date')) in dates]
        unknown_sport = [s for s in scoped_sessions if not component_sports(s)]
        sessions = {k: s for k, s in sessions.items()
                    if requested_sport in component_sports(s) or not component_sports(s)}
        if unknown_sport:
            limits.add('PLAN_SESSION_SPORT_UNKNOWN')
        elif 'sessions' in snapshot.plan and not any(
                requested_sport in component_sports(s) for s in scoped_sessions):
            limits.add('PLAN_SPORT_NOT_PLANNED')
    by_key = {}

    def add(ref, metric, value, unit, day, sport, source, freshness,
            source_records=(), operands=(), formula=None):
        identifier = f'c{index}:{ref}:{metric}'
        operand_facts = [by_key[r] for r in operands]
        refs = tuple(sorted({r for f in operand_facts for r in f.source_refs})) if operands else (ref,)
        if operands:
            freshnesses = {f.freshness for f in operand_facts}
            freshness = next(iter(freshnesses)) if len(freshnesses) == 1 else 'partial'
            coverages = {f.coverage for f in operand_facts}
            coverage = next(iter(coverages)) if len(coverages) == 1 else 'partial'
        elif ref.startswith('session:'):
            coverage = 'snapshot_only'
        else:
            record = snapshot.evidence[ref]
            scope = {'activity': 'activities', 'wellness': 'wellness'}.get(record.kind)
            coverage = snapshot.provider_status.get(f'{source}.{scope}', {}).get('state', 'unknown')
        fact = AnalysisFact(identifier, metric, value, unit, day, sport, source,
                            refs, freshness, freeze(source_records), operands, formula, coverage)
        facts.append(fact)
        by_key[identifier] = fact
        return fact

    def raw(ref, values, day, sport, source, freshness, records=()):
        for metric, unit in _UNITS.items():
            if metric == 'max_hr':
                continue
            value = values.get(metric)
            if value is None:
                continue
            if unit is Unit.BOOLEAN:
                if value not in (True, False, 0, 1):
                    limits.add('INVALID_MEASUREMENT')
                    continue
                number = bool(value)
            else:
                number = _number(value)
                if number is None or number < 0 or (metric in _POSITIVE and number == 0):
                    limits.add('INVALID_MEASUREMENT')
                    continue
            add(ref, metric, number, unit, day, sport, source, freshness, records)

    for e in evidence:
        raw(e.id, e.facts, _day(e.date), e.sport, e.source, e.freshness, e.source_records)
        if component.metric is ActivityMetric.MAX_HR and e.kind == 'activity':
            source_rows = list(e.source_records)
            if not source_rows:
                source_rows = [{'source': e.source, 'source_activity_id': e.id.removeprefix('activity:'),
                                'metrics': {'max_hr': e.facts.get('max_hr')}}]
            valid_values = 0
            for source_row in source_rows:
                source = source_row.get('source') or e.source
                metrics = source_row.get('metrics') or {}
                value = metrics.get('max_hr')
                if value is None and source == e.source:
                    value = e.facts.get('max_hr')
                number = _number(value)
                if number is None or not Decimal('30') <= number <= Decimal('250'):
                    continue
                source_id = str(source_row.get('source_activity_id') or e.id.removeprefix('activity:'))
                identifier = f'c{index}:{e.id}:max_hr:{source}:{source_id}'
                facts.append(AnalysisFact(identifier, 'max_hr', number, Unit.BPM, _day(e.date),
                    e.sport, source, (e.id,), e.freshness, freeze((source_row,))))
                valid_values += 1
            if not valid_values:
                limits.add('ACTIVITY_METRIC_UNAVAILABLE')
        duration = by_key.get(f'c{index}:{e.id}:duration_s')
        distance = by_key.get(f'c{index}:{e.id}:distance_km')
        if e.kind == 'activity' and e.sport in {'running', 'walking'} and duration and distance:
            add(e.id, 'pace_s_per_km', duration.value / distance.value, Unit.SECONDS_PER_KM,
                _day(e.date), e.sport, e.source, e.freshness, e.source_records,
                (duration.id, distance.id), 'duration_s / distance_km')
            limits.add('PACE_DURATION_BASIS_UNSPECIFIED')
        if e.kind == 'wellness':
            limits.add('WELLNESS_BASELINE_NOT_ESTABLISHED')

    for key, s in sorted(sessions.items()):
        ref = f'session:{key}'
        raw(ref, s, _day(s['date']), s.get('sport'), 'training_plan', 'unknown')
        for field in ('duration_min', 'duration_max'):
            fact = by_key.get(f'c{index}:{ref}:{field}')
            if fact:
                add(ref, field + '_s', fact.value * 60, Unit.SECONDS, fact.date, fact.sport,
                    'training_plan', 'unknown', operands=(fact.id,), formula=f'{field} * 60')

    def comparisons(activity, key):
        out = []
        specs = [('duration', 'duration_s', 'duration_min_s', 'duration_max_s', Unit.SECONDS),
                 ('distance', 'distance_km', 'distance_km', 'distance_km', Unit.KILOMETRES)]
        for metric, observed_key, low_key, high_key, unit in specs:
            obs = by_key.get(f'c{index}:{activity.id}:{observed_key}')
            low = by_key.get(f'c{index}:session:{key}:{low_key}')
            high = by_key.get(f'c{index}:session:{key}:{high_key}')
            if metric == 'duration' and bool(low) != bool(high):
                limits.add('INCOMPLETE_PLAN_RANGE')
            if low and high and low.value > high.value:
                limits.add('INVALID_PLAN_RANGE')
                continue
            if not (obs and low and high):
                continue
            reference = min(max(obs.value, low.value), high.value)
            ratio = obs.value / reference
            out.append(MagnitudeComparison(metric, unit, obs.value, low.value, high.value,
                       reference, not Decimal('0.5') <= ratio <= 2,
                       tuple(dict.fromkeys((obs.id, low.id, high.id)))))
        return tuple(out)

    def match(day, sport, activities, keys):
        refs = tuple(a.id for a in activities)
        keys = tuple(keys)

        def append(state, cs=(), selected_refs=None, selected_keys=None):
            selected_refs = refs if selected_refs is None else selected_refs
            selected_keys = keys if selected_keys is None else selected_keys
            matches.append(PlanMatch(day, sport, state, selected_refs,
                                     tuple('session:' + k for k in selected_keys), cs))

        multi = [key for key in keys if has_multiple_components(sessions[key])]
        if multi:
            # Session targets are not per-component targets; do not infer a
            # match or compare the full duration against a single activity.
            for key in multi:
                matches.append(PlanMatch(day, sport, MatchState.INSUFFICIENT_DATA, (), ('session:' + key,), (), sessions[key].get('status')))
            limits.add('MULTISPORT_COMPONENTS_SEPARATE')
            keys = tuple(key for key in keys if key not in multi)
            activities = [activity for activity in activities if not any(
                matches_activity(sessions[key], link, activity.id, activity.source_records)
                for key in multi for link in activity_ids(sessions[key]))]
            refs = tuple(a.id for a in activities)
            if not keys and not activities:
                return

        confirmed_without_links = [key for key in keys if 'activity_ids' in sessions[key]
                                   and result_confirmed(sessions[key]) and not activity_ids(sessions[key])]
        if confirmed_without_links:
            for key in confirmed_without_links:
                matches.append(PlanMatch(day, sport, MatchState.RESULT_WITHOUT_ACTIVITY, (),
                                         ('session:' + key,), (), sessions[key].get('status')))
            remaining = [key for key in keys if key not in confirmed_without_links]
            if activities or remaining:
                match(day, sport, activities, remaining)
            return

        linked = []
        for key in keys:
            for link in activity_ids(sessions[key]):
                selected = [a for a in activities if matches_activity(sessions[key], link, a.id, a.source_records)]
                if len(selected) != 1:
                    append(MatchState.INSUFFICIENT_DATA)
                    limits.add('INVALID_CONFIRMED_LINK')
                    return
                linked.append((selected[0], key))
        if len({a.id for a, _ in linked}) != len(linked):
            append(MatchState.AMBIGUOUS_MULTIPLE)
            return
        if linked:
            for activity, key in linked:
                state = MatchState.CONFIRMED if result_confirmed(sessions[key]) else MatchState.PENDING
                cs = final_comparisons(comparisons(activity, key), state, day, sport, key)
                matches.append(PlanMatch(day, sport, state, (activity.id,), ('session:' + key,), cs,
                                         sessions[key].get('status') if 'activity_ids' in sessions[key] else None))
            remaining_a = [a for a in activities if a.id not in {a.id for a, _ in linked}]
            remaining_s = [k for k in keys if k not in {k for _, k in linked}]
            if remaining_a or remaining_s:
                match(day, sport, remaining_a, remaining_s)
            return
        if not activities or not keys:
            absence_known = (not keys and 'sessions' in snapshot.plan) or (
                not activities and _covered_empty(snapshot, day))
            append(MatchState.NONE if absence_known else MatchState.INSUFFICIENT_DATA)
        elif sport is None:
            append(MatchState.INSUFFICIENT_DATA)
        elif len(activities) * len(keys) > 1:
            append(MatchState.AMBIGUOUS_MULTIPLE)
        else:
            cs = comparisons(activities[0], keys[0])
            state = (MatchState.INSUFFICIENT_DATA if not cs else
                     MatchState.IMPLAUSIBLE_SINGLE if any(c.outside_band for c in cs)
                     else MatchState.CANDIDATE)
            append(state, final_comparisons(cs, state, day, sport, keys[0]))

    def final_comparisons(cs, state, day, sport, key):
        if state not in (MatchState.CANDIDATE, MatchState.CONFIRMED, MatchState.PENDING):
            return cs
        result = []
        for c in cs:
            delta = c.observed - c.reference
            percent = delta / c.reference * 100
            add(f'comparison:{key}', c.metric + '_delta', delta, c.unit, day, sport,
                'derived', 'derived', operands=c.operand_refs,
                formula='observed - clamp(observed, lower, upper)')
            add(f'comparison:{key}', c.metric + '_percent', percent, Unit.PERCENT, day, sport,
                'derived', 'derived', operands=c.operand_refs,
                formula='100 * (observed - clamp(observed, lower, upper)) / clamp(observed, lower, upper)')
            result.append(MagnitudeComparison(c.metric, c.unit, c.observed, c.lower, c.upper,
                          c.reference, c.outside_band, c.operand_refs, delta, percent))
        return tuple(result)

    if component.intent is not CoachIntent.CONSULT_PLAN:
        for day in observed_dates:
            activities = [e for e in evidence if e.kind == 'activity' and _day(e.date) == day]
            keys = [k for k, s in sorted(sessions.items()) if _day(s.get('date')) == day]
            sports = {e.sport for e in activities} | {sport for k in keys for sport in component_sports(sessions[k])}
            if len({s for s in sports if s}) > 1:
                limits.add('MULTISPORT_COMPONENTS_SEPARATE')
            if not activities:
                limits.add('ACTIVITY_NOT_RECORDED' if _covered_empty(snapshot, day) else 'DATA_COVERAGE_INCOMPLETE')
            if component.metric is not None:
                continue
            for sport in sorted(sports or {None}, key=lambda s: s or ''):
                match(day, sport, [e for e in activities if e.sport == sport],
                      [k for k in keys if sport in component_sports(sessions[k])])
    if observed_dates and any(s.get('state') in {'provider_error', 'partial', 'stale'}
                     for s in snapshot.provider_status.values()):
        limits.add('DATA_COVERAGE_INCOMPLETE')
    return AnalysisFacts(snapshot.id, index, dates, tuple(facts), tuple(matches),
                         tuple(sorted(limits)), freeze(snapshot.provider_status))
