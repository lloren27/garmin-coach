"""Immutable per-generation authority, detached from mutable worker context."""
from __future__ import annotations

from .coach_plan_links import has_links
from dataclasses import dataclass, field
from .provider_state import context_provider_states
from datetime import date, datetime
from types import MappingProxyType
from collections.abc import Mapping
from uuid import uuid4
from zoneinfo import ZoneInfo
import math
from .coach_generation_contracts import CoachGenerationResponse
from .coach_intent import (CoachIntent, IntentResolution, WeekAssessmentScope,
                           intent_enforcement_enabled, resolve_intent, resolve_week_assessment)
from .coach_validation import CoachValidationError, ValidationIssue, ValidationCode as Code, ValidationPhase as Phase, ValidationSeverity as Severity


def freeze(value):
    if isinstance(value, Mapping): return MappingProxyType({k: freeze(v) for k, v in value.items()})
    if isinstance(value, (list, tuple)): return tuple(freeze(v) for v in value)
    return value


def thaw(value):
    if isinstance(value, Mapping): return {k: thaw(v) for k, v in value.items()}
    if isinstance(value, tuple): return [thaw(v) for v in value]
    return value


@dataclass(frozen=True)
class EvidenceRecord:
    id: str
    kind: str
    source: str
    date: str | None
    facts: Mapping
    sport: str | None = None
    source_device: str | None = None
    source_records: tuple = ()
    collected_at: str | None = None
    freshness: str = 'unknown'
    duplicate_candidates: tuple = ()
    symptom_details: tuple[str, ...] = ()
    started_at_utc: str | None = None
    local_date: str | None = None
    time_context: str | None = None
    started_at_local: str | None = None
    activity_type: str | None = None


@dataclass(frozen=True)
class ContextSnapshot:
    id: str
    now: datetime
    sessions: Mapping
    evidence: Mapping
    intent: IntentResolution
    proposal_allowed: bool
    proposal_sources: tuple[str, ...]
    freshness: str
    plan: Mapping
    provider_status: Mapping = field(default_factory=dict)
    week_plans: tuple | None = None
    week_scope: WeekAssessmentScope | None = None
    week_context_status: str | None = None

    def public_context(self):
        components = [{
            'intent': item.intent.value,
            'selector': item.selector.value,
            'observed_dates': [day.isoformat() for day in item.observed_dates],
            'advice_dates': [day.isoformat() for day in item.advice_dates],
            'clarification_code': item.clarification_code.value if item.clarification_code else None,
            'sport': item.sport.value if item.sport else None,
            'metric': item.metric.value if item.metric else None,
        } for item in self.intent.components]
        scoped_dates = {day.isoformat() for day in (*self.intent.observed_dates, *self.intent.advice_dates)}
        return {'schema_version': '1', 'context_snapshot_id': self.id,
                'current_time': self.now.isoformat(),
                'intent': {'primary_intent': self.intent.primary_intent.value, 'components': components},
                'observed_dates': [day.isoformat() for day in self.intent.observed_dates],
                'advice_dates': [day.isoformat() for day in self.intent.advice_dates],
                'available_sessions': [thaw(s) for s in self.sessions.values()
                    if s.get('status') in (None, 'planned') and s.get('date') in scoped_dates],
                'available_evidence': [{'id': e.id, 'kind': e.kind, 'source': e.source,
                    'date': e.date, 'sport': e.sport, 'activity_type': e.activity_type,
                    'facts': thaw(e.facts),
                    'started_at_utc': e.started_at_utc, 'local_date': e.local_date,
                    'time_context': e.time_context, 'started_at_local': e.started_at_local,
                    'source_device': e.source_device, 'source_records': thaw(e.source_records),
                    'duplicate_candidates': thaw(e.duplicate_candidates),
                    'collected_at': e.collected_at, 'freshness': e.freshness} for e in self.evidence.values()],
                'provider_status': thaw(self.provider_status),
                'change_proposal_allowed_now': self.proposal_allowed,
                'proposal_evidence_sources': list(self.proposal_sources), 'freshness': self.freshness}


# Numeric fields have explicit units/meaning; unknown fields and prose are not facts.
FACT_FIELDS = frozenset({'distance_km', 'duration_s', 'duration_min', 'duration_max', 'avg_hr',
    'max_hr', 'avg_power', 'target_power_w', 'total_minutes', 'score', 'resting_hr', 'steps',
    'atl', 'ctl', 'tsb', 'trimp', 'sport_load', 'recovery_factor', 'stress_avg', 'deep_minutes', 'rem_minutes', 'light_minutes', 'awake_minutes', 'age', 'weight_kg',
    'height_cm', 'ftp', 'ftp_w', 'vo2max', 'km_28d', 'km_56d', 'km_7d', 'runs_count_28d',
    'avg_weekly_km_8w', 'tss', 'if', 'vi', 'pain', 'soreness',
    'intensity_factor', 'variability_index', 'moving_min', 'avg_power_w', 'vt1_hr', 'vt2_hr',
    'lactate_hr', 'sessions_7d', 'sessions_28d', 'sets_7d', 'volume_kg_7d', 'load_score_7d',
    'lower_sets_7d', 'hard_lower_sets_7d', 'today_sessions', 'today_sets', 'today_load_score',
    'acute_chronic_ratio', 'load_ratio', 'acute_load', 'sleep_seconds', 'deep_seconds',
    'light_seconds', 'rem_seconds', 'awake_seconds', 'last_night_avg', 'weekly_avg',
    'baseline_low', 'baseline_high', 'charged', 'drained', 'current'})
SESSION_FIELDS = frozenset({'id', 'date', 'status', 'sport', 'session_type', 'intensity',
    'duration_min', 'duration_max', 'distance_km', 'target_pace', 'target_power_w', 'optional', 'completed_activity_id', 'activity_ids', 'activity_sources', 'components', 'component_links', 'component_context_version', 'owner_id', 'training_plan_id'})


def _facts(row):
    return {k: v for k, v in row.items() if k in FACT_FIELDS and isinstance(v, (int, float))
            and (not isinstance(v, bool) or k in {'pain', 'soreness'}) and math.isfinite(v)}


def _date(value):
    try:
        text = str(value)
        if 'T' in text:
            instant = datetime.fromisoformat(text.replace('Z', '+00:00'))
            if instant.tzinfo is not None:
                return instant.astimezone(ZoneInfo('Europe/Madrid')).date().isoformat()
        return date.fromisoformat(text[:10]).isoformat()
    except ValueError: return None


def _aware_iso(value):
    if not isinstance(value, str) or not value:
        return False
    try:
        parsed = datetime.fromisoformat(value.replace('Z', '+00:00'))
        return parsed.tzinfo is not None and parsed.utcoffset() is not None
    except ValueError:
        return False


def _invalid_week_context() -> None:
    raise CoachValidationError([
        ValidationIssue(Code.INVALID_CONTEXT, Phase.RESOLUTION, 'week_plans', Severity.FATAL)
    ])


def _strict_week_date(value):
    if not isinstance(value, str):
        _invalid_week_context()
    try:
        parsed = date.fromisoformat(value)
    except ValueError:
        _invalid_week_context()
    if parsed.isoformat() != value:
        _invalid_week_context()
    return parsed


def _strict_week_instant(value):
    if not _aware_iso(value):
        _invalid_week_context()
    return datetime.fromisoformat(value.replace('Z', '+00:00'))


def _validated_week_context(question: str, extra: Mapping, now: datetime):
    keys = ('week_scope', 'week_owner_id', 'week_context_status', 'week_plans')
    if not any(key in extra for key in keys):
        return None, None, None
    raw_scope = extra.get('week_scope')
    owner_id = extra.get('week_owner_id')
    status = extra.get('week_context_status')
    if not isinstance(raw_scope, Mapping) or not isinstance(owner_id, str) or not owner_id:
        _invalid_week_context()
    try:
        scope = WeekAssessmentScope(
            _strict_week_date(raw_scope.get('monday')),
            _strict_week_date(raw_scope.get('sunday')),
            _strict_week_date(raw_scope.get('reference_day')),
        )
    except (TypeError, ValueError):
        _invalid_week_context()
    if resolve_week_assessment(question, now=now, factual_scope=None) != scope:
        _invalid_week_context()
    if status == 'unavailable':
        if extra.get('week_plans') is not None:
            _invalid_week_context()
        return None, scope, status
    if status != 'available':
        _invalid_week_context()

    payload = extra.get('week_plans')
    if not isinstance(payload, Mapping) or not isinstance(payload.get('plans'), list):
        _invalid_week_context()
    if (payload.get('owner_id') != owner_id
            or _strict_week_date(payload.get('week_start')) != scope.monday
            or _strict_week_date(payload.get('week_end')) != scope.sunday):
        _invalid_week_context()
    plan_ids, session_ids = set(), set()
    for plan in payload['plans']:
        if not isinstance(plan, Mapping):
            _invalid_week_context()
        identifier = plan.get('id')
        revision = plan.get('revision')
        if (not isinstance(identifier, str) or not identifier or len(identifier) > 100
                or identifier in plan_ids or plan.get('owner_id') != owner_id
                or type(revision) is not int or revision < 1):
            _invalid_week_context()
        plan_ids.add(identifier)
        start = _strict_week_date(plan.get('start_date'))
        end = _strict_week_date(plan.get('end_date'))
        created = _strict_week_instant(plan.get('created_at'))
        updated = _strict_week_instant(plan.get('updated_at'))
        if (start > end or start > scope.sunday or end < scope.monday
                or created > now or updated < created):
            _invalid_week_context()
        sessions = plan.get('sessions')
        if not isinstance(sessions, list):
            _invalid_week_context()
        for session in sessions:
            if not isinstance(session, Mapping):
                _invalid_week_context()
            session_id = session.get('id')
            if (not isinstance(session_id, str) or not session_id or len(session_id) > 100
                    or session_id in session_ids
                    or session.get('owner_id') != owner_id
                    or session.get('training_plan_id') != identifier):
                _invalid_week_context()
            session_ids.add(session_id)
            session_day = _strict_week_date(session.get('date'))
            session_created = _strict_week_instant(session.get('created_at'))
            session_updated = _strict_week_instant(session.get('updated_at'))
            if (session_day < start or session_day > end
                    or session_created < created or session_created > now
                    or session_updated < session_created):
                _invalid_week_context()
    return freeze(payload['plans']), scope, status


def build_snapshot(question: str, compact: dict, *, now: datetime) -> ContextSnapshot:
    if now.tzinfo is None:
        raise CoachValidationError([ValidationIssue(Code.INVALID_CONTEXT, Phase.RESOLUTION, '$', Severity.FATAL)])
    now = now.astimezone(ZoneInfo('Europe/Madrid'))
    extra = compact.get('extra_context') or {}
    week_plans, week_scope, week_context_status = _validated_week_context(question, extra, now)
    sessions, evidence = {}, {}
    for row in (extra.get('training_plan') or {}).get('sessions') or []:
        identifier = row.get('id')
        if not isinstance(identifier, str) or not identifier: continue
        if len(identifier) > 100 or not _date(row.get('date')):
            raise CoachValidationError([ValidationIssue(Code.INVALID_CONTEXT, Phase.RESOLUTION, 'sessions', Severity.FATAL)])
        if identifier in sessions:
            raise CoachValidationError([ValidationIssue(Code.INVALID_CONTEXT, Phase.RESOLUTION, 'sessions', Severity.FATAL)])
        sessions[identifier] = {k: v for k, v in row.items() if k in SESSION_FIELDS}
        sessions[identifier]['has_plan_detail'] = bool(row.get('description'))
    def add(kind, row, index, source, stamp=None):
        if not isinstance(row, Mapping) or row.get('status') in ('unavailable', 'error'): return
        row = dict(row)
        if kind == 'activity' and 'km' in row:
            row['distance_km'] = row['km']
        if kind == 'wellness' and 'value' in row:
            row[str(index)] = row.pop('value')
        symptom_details = ()
        if kind == 'checkin':
            symptom_details = tuple(' '.join(row[k].split())[:240] for k in ('pain', 'soreness')
                                    if isinstance(row.get(k), str) and row[k].strip().lower()
                                    not in {'', 'no', 'sin dolor', 'sin molestias', 'ninguno', 'ninguna'})
            for field in ('pain', 'soreness'):
                value = row.get(field)
                if isinstance(value, str) and value.strip():
                    row[field] = value.strip().lower() not in {'no', 'sin dolor', 'sin molestias', 'ninguno', 'ninguna'}
        facts = _facts(row)
        dated_week_activity = (kind == 'activity' and week_scope is not None
                               and (_date(row.get('local_date')) or _date(row.get('date'))))
        if not facts and not dated_week_activity: return
        origin = row.get('source', source)
        if origin not in {'garmin', 'zepp', 'strava', 'unknown', 'backend', 'profile', 'training_plan', 'checkin', 'strength', 'wattwise', 'lab_test'}:
            origin = 'unknown'
        key = f'{kind}:{row.get("id") or index}'
        # IDs repeated by separate sources must not silently replace a fact.
        if key in evidence or len(key) > 160:
            raise CoachValidationError([ValidationIssue(Code.INVALID_CONTEXT, Phase.REFERENCE, 'evidence', Severity.FATAL)])
        sport = row.get('sport')
        if sport not in ('running', 'cycling', 'strength', 'mobility', 'swimming', 'walking', 'multisport'):
            sport = None
        local_date = _date(row.get('local_date'))
        # Explicit local civil date is authoritative. Legacy `date` remains
        # readable for day-scoped requests but is never treated as an instant.
        observed = local_date or _date(row.get('date') or row.get('started_at') or row.get('end') or row.get('start') or row.get('created_at') or row.get('observed_at') or row.get('reference_date') or row.get('effective_date') or stamp)
        freshness = ('current' if observed == now.date().isoformat() else 'stale') if observed else 'unknown'
        origins = row.get('source_records') or ([dict(source=origin,
            source_activity_id=str(row.get('source_activity_id') or row.get('id') or index),
            source_device=row.get('source_device'))] if kind == 'activity' else [])
        evidence[key] = EvidenceRecord(key, kind, origin, observed, freeze(facts), sport,
            row.get('source_device'), freeze(origins), row.get('collected_at') or extra.get('generated_at'), freshness,
            freeze(row.get('duplicate_candidates') or []), symptom_details,
            row.get('started_at_utc') if _aware_iso(row.get('started_at_utc')) else None,
            local_date, row.get('time_context') if isinstance(row.get('time_context'), str) else None,
            row.get('started_at') if isinstance(row.get('started_at'), str) else None,
            row.get('type') if kind == 'activity' and isinstance(row.get('type'), str) else None)
    for i, row in enumerate(extra.get('recent_activities') or []): add('activity', row, i, 'unknown')
    wellness = extra.get('wellness') or {}
    effective = wellness.get('effective', wellness)
    if isinstance(effective, Mapping):
        for key, row in effective.items():
            if isinstance(row, Mapping):
                metric = dict(row)
                if key == 'stress' and 'avg' in metric: metric['stress_avg'] = metric.pop('avg')
                add('wellness', metric, key, 'garmin', effective.get('date'))
            elif isinstance(row, (int, float)): add('wellness', {key: row}, key, 'garmin')
    for kind, field, source in [('profile', 'profile', 'profile'), ('checkin', 'checkins', 'checkin'),
        ('lab_test', 'applied_lab_tests', 'lab_test'), ('strength', 'strength_manual', 'strength'),
        ('strength', 'strength_manual_current', 'strength'), ('wattwise', 'wattwise_snapshot', 'wattwise'),
        ('wattwise', 'wattwise_live', 'wattwise'), ('backend', 'summary', 'backend'), ('history', 'history', 'garmin'), ('physiology', 'physiology', 'garmin')]:
        rows = extra.get(field) or []
        if isinstance(rows, Mapping): rows = [rows]
        def walk(row, index, stamp=None, depth=0):
            if not isinstance(row, Mapping) or depth > 4 or row.get('status') in ('unavailable', 'error'):
                return
            stamp = row.get('date') or row.get('created_at') or row.get('generated_at') or row.get('reference_date') or row.get('effective_date') or row.get('observed_at') or stamp
            add(kind, row, index, source, stamp)
            # Only known containers; notes and arbitrary keys are not traversed.
            for key in ('summary', 'metrics', 'payload', 'profile', 'checkin', 'result', 'results',
                        'thresholds', 'physiology', 'today', 'week', 'fatigue', 'running_load', 'sessions',
                        'extracted', 'recent_activities', 'cycling_power_metrics', 'fitness_signature', 'latest_load'):
                nested = row.get(key)
                if isinstance(nested, Mapping): walk(nested, f'{index}:{key}', stamp, depth+1)
                elif isinstance(nested, (list, tuple)):
                    for j, item in enumerate(nested): walk(item, f'{index}:{key}:{j}', stamp, depth+1)
        for i, row in enumerate(rows if isinstance(rows, (list, tuple)) else []): walk(row, f'{field}:{i}')
    for key, row in sessions.items(): add('plan', row, key, 'training_plan', row.get('date'))
    intent = resolve_intent(question, now=now)
    provider_status = context_provider_states(extra, now)
    freshness = (extra.get('data_freshness') or {}).get('status', 'unknown')
    if any(e.kind == 'wellness' and e.freshness != 'current' for e in evidence.values()):
        freshness = 'partial'
    if any(s['state'] in {'provider_error', 'partial', 'stale'} for s in provider_status.values()):
        freshness = 'partial'
    return ContextSnapshot('ctx_' + uuid4().hex, now, freeze(sessions), freeze(evidence), intent,
        extra.get('change_proposal_allowed_now') is True, tuple(extra.get('proposal_evidence_sources') or []),
        freshness, freeze(extra.get('training_plan') or {}), freeze(provider_status),
        week_plans, week_scope, week_context_status)


def generation_schema(snapshot: ContextSnapshot, *, enforce_intent: bool | None = None) -> dict:
    if enforce_intent is None:
        enforce_intent = intent_enforcement_enabled()
    schema = CoachGenerationResponse.model_json_schema()
    schema['properties']['context_snapshot_id']['const'] = snapshot.id
    has_change_component = any(item.intent is CoachIntent.REQUEST_CHANGE for item in snapshot.intent.components)
    if not snapshot.proposal_allowed or (enforce_intent and not has_change_component):
        schema['properties']['change_proposal'] = {'type': 'null', 'default': None}
    refs = list(snapshot.evidence)
    for definition in [schema, *schema.get('$defs', {}).values()]:
        properties = definition.get('properties', {})
        if 'evidence_refs' in properties:
            if refs:
                properties['evidence_refs']['items']['enum'] = refs
            else:
                properties['evidence_refs']['maxItems'] = 0
    scoped_dates = ({day.isoformat() for day in snapshot.intent.advice_dates} if enforce_intent else
                    {day.isoformat() for day in (*snapshot.intent.observed_dates, *snapshot.intent.advice_dates)})
    sessions = [key for key, s in snapshot.sessions.items() if s.get('date') in scoped_dates
                and s.get('status') in (None, 'planned') and not has_links(s)]
    if sessions:
        schema['$defs']['KeepPlanDecision']['properties']['session_id']['enum'] = sessions
    else:
        items = schema['properties']['decisions']['items']
        items['oneOf'] = [v for v in items['oneOf'] if v.get('$ref') != '#/$defs/KeepPlanDecision']
        items['discriminator']['mapping'].pop('keep_plan', None)
    if enforce_intent:
        allowed_by_intent = {
            CoachIntent.ANALYZE_ACTIVITY: ['ask_user', 'information_only'],
            CoachIntent.ANALYZE_DAY: ['ask_user', 'information_only'],
            CoachIntent.CONSULT_PLAN: ['ask_user', 'information_only'],
            CoachIntent.RECOMMEND_NEXT: ['ask_user', 'information_only'],
            CoachIntent.REQUEST_CHANGE: ['ask_user', 'information_only'],
            CoachIntent.CLARIFY: ['ask_user', 'information_only'],
        }
        session_dates = {session.get('date') for session in snapshot.sessions.values()
                         if session.get('status') in (None, 'planned') and not has_links(session)}
        for index, component in enumerate(snapshot.intent.components):
            actions = list(allowed_by_intent[component.intent])
            component_advice = {day.isoformat() for day in component.advice_dates}
            component_sessions = {key for key, session in snapshot.sessions.items()
                                  if session.get('date') in component_advice
                                  and session.get('status') in (None, 'planned')
                                  and not has_links(session)}
            if component.intent is CoachIntent.CONSULT_PLAN and component_advice and component_sessions:
                actions.append('keep_plan')
            if component.intent is CoachIntent.RECOMMEND_NEXT and component.advice_dates:
                actions.extend(['rest', 'modify_session', 'recovery', 'cross_training', 'strength'])
            dates = sorted(day.isoformat() for day in (*component.observed_dates, *component.advice_dates))
            item_schema = schema['properties']['decisions']['items']
            condition = {'if': {'properties': {'component_index': {'const': index}},
                                'required': ['component_index']},
                         'then': {'properties': {'action': {'enum': actions}},
                                  'required': ['component_index']}}
            if dates:
                condition['then']['properties']['date'] = {'type': 'string', 'format': 'date', 'enum': dates}
                condition['then']['required'].append('date')
            if 'keep_plan' in actions:
                plan_dates = sorted(component_advice.intersection(session_dates))
                condition['then']['properties']['date']['enum'] = plan_dates
                condition['then'].setdefault('allOf', []).append({
                    'if': {'properties': {'action': {'const': 'keep_plan'}}, 'required': ['action']},
                    'then': {'properties': {'session_id': {'enum': sorted(component_sessions)}}},
                })
            item_schema.setdefault('allOf', []).append(condition)
        for definition in schema['$defs'].values():
            properties = definition.get('properties', {})
            if 'action' in properties and 'component_index' in properties:
                properties['component_index']['enum'] = list(range(len(snapshot.intent.components)))
                definition.setdefault('required', []).append('component_index')
        if snapshot.proposal_allowed and has_change_component:
            proposal_component_indexes = [index for index, item in enumerate(snapshot.intent.components)
                                          if item.intent is CoachIntent.REQUEST_CHANGE]
            proposal_schema = schema['$defs']['GenerationChangeProposal']
            proposal_schema['properties']['component_index']['enum'] = proposal_component_indexes
            proposal_schema.setdefault('required', []).append('component_index')
    return schema
