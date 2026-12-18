from __future__ import annotations

import uuid
from datetime import timedelta

import psycopg
from psycopg.types.json import Jsonb

from . import config, store
from .planning import workouts
from .web_activities import project_activity
from .web_training_plans import _project_plan


class NotFound(Exception):
    pass


class Conflict(Exception):
    pass


class MultiComponentDisabled(Conflict):
    pass


class Invalid(Exception):
    pass


class WritesDisabled(Exception):
    pass


def _activity_projection(row):
    projected = project_activity(row)
    return {key: projected[key] for key in (
        'id', 'date', 'started_at', 'sport', 'duration_minutes', 'distance_km', 'has_conflict',
    )}



def _has_components(conn):
    return conn.execute("SELECT to_regclass('planned_session_components')").fetchone()[0] is not None


def _sport(value):
    value = (value or '').strip().lower()
    groups = {
        'running': {'running', 'trail_running', 'track_running', 'treadmill_running', 'run'},
        'cycling': {'cycling', 'road_biking', 'mountain_biking', 'gravel_cycling', 'indoor_cycling', 'virtual_ride', 'bike', 'cycling_virtual'},
        'swimming': {'lap_swimming', 'open_water_swimming', 'swimming', 'pool_swimming'},
        'strength': {'strength_training', 'strength'},
        'multisport': {'multisport', 'multi_sport', 'triathlon', 'duathlon', 'brick'},
    }
    return next((name for name, aliases in groups.items() if value in aliases), value)


def _components(conn, owner, session_id):
    return conn.execute('SELECT id, sport, position FROM planned_session_components WHERE owner_id=%s AND session_id=%s ORDER BY position', (owner, session_id)).fetchall()


def _stage2b_enabled():
    return config.settings.training_plan_components_enabled

def snapshot(conn, owner, plan_id, revision, actor, summary):
    # The migration may already have saved the same pre-change revision.
    components = """ || jsonb_build_object('components', COALESCE((SELECT jsonb_agg(
        jsonb_build_object('id', c.id, 'position', c.position, 'sport', c.sport) ORDER BY c.position)
        FROM planned_session_components c WHERE c.owner_id=s.owner_id AND c.session_id=s.id), '[]'::jsonb),
        'component_links', COALESCE((SELECT jsonb_agg(jsonb_build_object('activity_id', l.activity_id,
        'component_id', l.component_id, 'substitution_confirmed', l.substitution_confirmed) ORDER BY l.position)
        FROM planned_session_activities l WHERE l.owner_id=s.owner_id AND l.session_id=s.id), '[]'::jsonb))""" if _has_components(conn) else ''
    conn.execute("""
        INSERT INTO training_plan_revisions (plan_id, owner_id, revision, snapshot, actor_id, change_summary)
        SELECT p.id, p.owner_id, p.revision,
          jsonb_build_object('plan', to_jsonb(p), 'sessions', COALESCE((
            SELECT jsonb_agg(to_jsonb(s) || jsonb_build_object('activity_ids', COALESCE((
              SELECT jsonb_agg(a.activity_id ORDER BY a.position)
              FROM planned_session_activities a WHERE a.owner_id=s.owner_id AND a.session_id=s.id
            ), '[]'::jsonb)) """ + components + """ ORDER BY s.session_date, s.sequence, s.id)
            FROM planned_sessions s WHERE s.owner_id=p.owner_id AND s.training_plan_id=p.id
          ), '[]'::jsonb)), %s, %s
        FROM training_plans p WHERE p.owner_id=%s AND p.id=%s AND p.revision=%s
        ON CONFLICT (plan_id, revision) DO NOTHING
    """, (actor, summary, owner, plan_id, revision))


def _plan(conn, owner, plan_id, lock=False):
    row = conn.execute('SELECT id, revision, start_date, end_date, objective, mode, status, document FROM training_plans WHERE owner_id=%s AND id=%s' + (' FOR UPDATE' if lock else ''), (owner, plan_id)).fetchone()
    if row is None:
        raise NotFound()
    return row


def _session(conn, owner, plan_id, session_id, lock=False):
    row = conn.execute('SELECT id, status, sport, session_date FROM planned_sessions WHERE owner_id=%s AND training_plan_id=%s AND id=%s' + (' FOR UPDATE' if lock else ''), (owner, plan_id, session_id)).fetchone()
    if row is None:
        raise NotFound()
    return row


def _activity_id(value):
    try:
        return uuid.UUID(value)
    except (ValueError, TypeError, AttributeError):
        raise Invalid() from None


def history(owner):
    with psycopg.connect(store.DATABASE_URL) as conn:
        rows = conn.execute('SELECT id, revision, start_date, end_date, objective, mode, status FROM training_plans WHERE owner_id=%s ORDER BY created_at DESC, id', (owner,)).fetchall()
        return {'plans': [{'id': r[0], 'revision': r[1], 'start_date': r[2].isoformat(), 'end_date': r[3].isoformat(), 'objective': r[4], 'mode': r[5], 'status': r[6]} for r in rows]}


def detail(owner, plan_id):
    with psycopg.connect(store.DATABASE_URL) as conn:
        row = _plan(conn, owner, plan_id)
        data = dict(row[7] or {})
        data.update(dict(id=row[0], revision=row[1], start_date=row[2].isoformat(), end_date=row[3].isoformat(), objective=row[4], mode=row[5]))
        sessions = conn.execute('SELECT id, session_date, sequence, sport, session_type, status, optional, document FROM planned_sessions WHERE owner_id=%s AND training_plan_id=%s ORDER BY session_date, sequence, id', (owner, plan_id)).fetchall()
        data['sessions'] = []
        for s in sessions:
            item = dict(s[7] or {})
            item.update(id=s[0], date=s[1].isoformat(), sequence=s[2], sport=s[3], session_type=s[4], status=s[5], optional=s[6])
            data['sessions'].append(item)
        result = _project_plan(data)
        result['plan']['status'] = row[6]
        enabled = _stage2b_enabled() and _has_components(conn)
        for item in result['plan']['sessions']:
            if enabled:
                item['components'] = [{'id': str(c[0]), 'sport': c[1], 'position': c[2]} for c in _components(conn, owner, item['id'])]
            link_component = 'l.component_id, l.substitution_confirmed' if enabled else 'NULL::uuid, false'
            links = conn.execute(f"""SELECT a.id, COALESCE((a.started_at_utc AT TIME ZONE 'Europe/Madrid')::date, a.activity_date),
                a.started_at_utc, a.sport, a.document, a.last_seen_at,
                EXISTS (SELECT 1 FROM activity_conflicts c WHERE c.owner_id=a.owner_id AND a.id=ANY(c.activity_ids)),
                {link_component}
                FROM planned_session_activities l JOIN activities a ON a.owner_id=l.owner_id AND a.id=l.activity_id
                WHERE l.owner_id=%s AND l.session_id=%s ORDER BY l.position""", (owner, item['id'])).fetchall()
            item['activities'] = [_activity_projection({
                'id': a[0], 'activity_date': a[1], 'started_at_utc': a[2], 'sport': a[3],
                'document': a[4], 'last_seen_at': a[5], 'has_conflict': a[6],
            }) for a in links]
            if enabled:
                for projected, row in zip(item['activities'], links):
                    projected['component_id'] = str(row[7]) if row[7] else None
                    projected['substitution_confirmed'] = row[8]
        return result


def suggestions(owner, plan_id, session_id, component_id=None, include_other_sports=False):
    with psycopg.connect(store.DATABASE_URL) as conn:
        _plan(conn, owner, plan_id)
        session = _session(conn, owner, plan_id, session_id)
        sport = session[2]
        if component_id is not None or include_other_sports:
            if not _stage2b_enabled() or not _has_components(conn):
                raise WritesDisabled()
        if _stage2b_enabled() and _has_components(conn):
            components = _components(conn, owner, session_id)
            if component_id is None and len(components) == 1:
                component_id = components[0][0]
            elif component_id is not None:
                component_id = _activity_id(component_id)
            selected = next((c for c in components if c[0] == component_id), None)
            if selected is None or _sport(selected[1]) in {'recovery','none','multisport'}:
                raise Invalid()
            sport = selected[1]
        rows = conn.execute('''SELECT a.id, COALESCE((a.started_at_utc AT TIME ZONE 'Europe/Madrid')::date, a.activity_date) AS madrid_date,
            a.started_at_utc, a.sport, a.document, a.last_seen_at,
            EXISTS (SELECT 1 FROM activity_conflicts c WHERE c.owner_id=a.owner_id AND a.id=ANY(c.activity_ids))
            FROM activities a
            WHERE a.owner_id=%s
            AND COALESCE((a.started_at_utc AT TIME ZONE 'Europe/Madrid')::date, a.activity_date) BETWEEN %s AND %s
            AND NOT EXISTS (SELECT 1 FROM planned_session_activities l WHERE l.owner_id=a.owner_id AND l.activity_id=a.id)
            ORDER BY abs(COALESCE((a.started_at_utc AT TIME ZONE 'Europe/Madrid')::date, a.activity_date)-%s), madrid_date DESC, a.id''',
            (owner, session[3]-timedelta(days=7), session[3]+timedelta(days=7), session[3])).fetchall()
        rows = [r for r in rows if _sport(r[3]) != 'multisport' and (_sport(r[3]) != _sport(sport) if include_other_sports else _sport(r[3]) == _sport(sport))]
        return {'activities': [_activity_projection({
            'id': r[0], 'activity_date': r[1], 'started_at_utc': r[2], 'sport': r[3],
            'document': r[4], 'last_seen_at': r[5], 'has_conflict': r[6],
        }) for r in rows]}


def mutate(owner, actor, plan_id, session_id, expected_revision, action, value, component_id=None, confirm_substitution=False):
    if not config.settings.training_plan_activity_writes_enabled:
        raise WritesDisabled()
    if not isinstance(expected_revision, int) or isinstance(expected_revision, bool) or expected_revision < 1:
        raise Invalid()
    with psycopg.connect(store.DATABASE_URL) as conn:
        migrated = _has_components(conn)
    if migrated:
        return _mutate_components(owner, actor, plan_id, session_id, expected_revision, action, value, component_id, confirm_substitution)
    if component_id is not None or confirm_substitution or value == 'substituted':
        raise Invalid()
    activity_id = _activity_id(value) if action in ('linked', 'unlinked') else None
    if action == 'result_changed' and (not isinstance(value, str) or value not in {'planned', 'completed_as_planned', 'partially_completed', 'manually_completed', 'skipped'}):
        raise Invalid()
    try:
        with psycopg.connect(store.DATABASE_URL) as conn:
            plan = _plan(conn, owner, plan_id, lock=True)
            session = _session(conn, owner, plan_id, session_id, lock=True)
            if plan[1] != expected_revision:
                raise Conflict()
            links = conn.execute('SELECT activity_id FROM planned_session_activities WHERE owner_id=%s AND session_id=%s ORDER BY position', (owner, session_id)).fetchall()
            ids = [r[0] for r in links]
            status = session[1]
            if action == 'linked':
                activity = conn.execute('SELECT sport FROM activities WHERE owner_id=%s AND id=%s', (owner, activity_id)).fetchone()
                if activity is None:
                    raise NotFound()
                if status != 'planned' or _sport(activity[0]) != _sport(session[2]):
                    raise Conflict()
                if conn.execute('SELECT 1 FROM planned_session_activities WHERE owner_id=%s AND activity_id=%s', (owner, activity_id)).fetchone():
                    raise Conflict()
            elif action == 'unlinked':
                if status != 'planned':
                    raise Conflict()
                if activity_id not in ids:
                    raise NotFound()
            else:
                if value == status:
                    return {'revision': plan[1]}
                valid = (status == 'planned' and value in {'completed_as_planned', 'partially_completed', 'manually_completed', 'skipped'}) or (value == 'planned' and status in {'completed_as_planned', 'partially_completed', 'manually_completed', 'skipped'}) or (status == 'completed_as_planned' and value == 'partially_completed') or (status == 'partially_completed' and value in {'completed_as_planned', 'manually_completed', 'skipped'})
                if not valid or (value == 'completed_as_planned' and not ids) or (value in {'manually_completed', 'skipped'} and ids):
                    raise Invalid()
            snapshot(conn, owner, plan_id, plan[1], actor, action)
            if action == 'linked':
                conn.execute('INSERT INTO planned_session_activities(owner_id,session_id,activity_id,position) VALUES (%s,%s,%s,(SELECT COALESCE(MAX(position),-1)+1 FROM planned_session_activities WHERE session_id=%s))', (owner, session_id, activity_id, session_id))
            elif action == 'unlinked':
                conn.execute('DELETE FROM planned_session_activities WHERE owner_id=%s AND session_id=%s AND activity_id=%s', (owner, session_id, activity_id))
            else:
                conn.execute('UPDATE planned_sessions SET status=%s, updated_at=now() WHERE owner_id=%s AND id=%s', (value, owner, session_id))
            revision = plan[1] + 1
            conn.execute('UPDATE training_plans SET revision=%s, updated_at=now() WHERE owner_id=%s AND id=%s', (revision, owner, plan_id))
            conn.execute('INSERT INTO training_plan_activity_audit(id,owner_id,plan_id,session_id,activity_id,actor_id,action,details) VALUES (%s,%s,%s,%s,%s,%s,%s,%s)', (str(uuid.uuid4()), owner, plan_id, session_id, activity_id, actor, action, Jsonb({'revision': revision, 'previous_status': status, 'status': value if action == 'result_changed' else status})))
            return {'revision': revision}
    except psycopg.errors.UniqueViolation as exc:
        raise Conflict() from exc


def _finish_change(conn, owner, actor, plan_id, session_id, revision, action, activity_id, details):
    next_revision = revision + 1
    conn.execute('UPDATE training_plans SET revision=%s, updated_at=now() WHERE owner_id=%s AND id=%s', (next_revision, owner, plan_id))
    conn.execute('INSERT INTO training_plan_activity_audit(id,owner_id,plan_id,session_id,activity_id,actor_id,action,details) VALUES (%s,%s,%s,%s,%s,%s,%s,%s)',
                 (str(uuid.uuid4()), owner, plan_id, session_id, activity_id, actor, action, Jsonb({**details, 'revision': next_revision})))
    return {'revision': next_revision}


def _mutate_components(owner, actor, plan_id, session_id, expected_revision, action, value, component_id, confirm_substitution):
    if action not in {'linked', 'unlinked', 'result_changed'} or not isinstance(confirm_substitution, bool):
        raise Invalid()
    enabled = _stage2b_enabled()
    if (component_id is not None or confirm_substitution or value == 'substituted') and not enabled:
        raise WritesDisabled()
    activity_id = _activity_id(value) if action in {'linked', 'unlinked'} else None
    component_id = _activity_id(component_id) if component_id is not None else None
    allowed = {'planned', 'completed_as_planned', 'partially_completed', 'manually_completed', 'skipped'} | ({'substituted'} if enabled else set())
    if action == 'result_changed' and (not isinstance(value, str) or value not in allowed):
        raise Invalid()
    try:
        with psycopg.connect(store.DATABASE_URL) as conn:
            plan = _plan(conn, owner, plan_id, lock=True)
            session = _session(conn, owner, plan_id, session_id, lock=True)
            if plan[1] != expected_revision:
                raise Conflict()
            components = _components(conn, owner, session_id)
            if not components:
                raise Conflict()
            # When the capability is disabled, multi-component sessions remain readable
            # but cannot be changed through the legacy single-session contract.
            if not enabled and len(components) != 1:
                raise MultiComponentDisabled()
            links = conn.execute('SELECT l.activity_id,l.component_id,l.substitution_confirmed,a.sport FROM planned_session_activities l JOIN activities a ON a.owner_id=l.owner_id AND a.id=l.activity_id WHERE l.owner_id=%s AND l.session_id=%s ORDER BY l.position', (owner, session_id)).fetchall()
            ids = [row[0] for row in links]
            status = session[1]
            details = {'previous_status': status}
            if action == 'linked':
                if status != 'planned':
                    raise Conflict()
                if component_id is None and len(components) == 1:
                    component_id = components[0][0]
                component = next((c for c in components if c[0] == component_id), None)
                if component is None or _sport(component[1]) in {'recovery', 'none', 'multisport'}:
                    raise Invalid()
                activity = conn.execute('SELECT sport FROM activities WHERE owner_id=%s AND id=%s', (owner, activity_id)).fetchone()
                if activity is None:
                    raise NotFound()
                if _sport(activity[0]) == 'multisport':
                    raise Invalid()
                substitute = _sport(activity[0]) != _sport(component[1])
                if substitute != confirm_substitution or (substitute and not enabled):
                    raise Invalid()
                if conn.execute('SELECT 1 FROM planned_session_activities WHERE owner_id=%s AND activity_id=%s', (owner, activity_id)).fetchone():
                    raise Conflict()
                details.update(component_id=str(component_id), substitution_confirmed=substitute)
            elif action == 'unlinked':
                if status != 'planned':
                    raise Conflict()
                if activity_id not in ids:
                    raise NotFound()
            else:
                if value == status:
                    return {'revision': plan[1]}
                valid = (status == 'planned' and value in allowed - {'planned'}) or (value == 'planned' and status in allowed | {'substituted'} - {'planned'}) or (status == 'completed_as_planned' and value == 'partially_completed') or (status == 'partially_completed' and value in {'completed_as_planned','manually_completed','skipped','substituted'})
                if not valid or (value in {'manually_completed','skipped'} and ids):
                    raise Invalid()
                required = {c[0] for c in components if _sport(c[1]) not in {'recovery','none'}}
                covered = {row[1] for row in links}
                mismatch = [row for row in links if _sport(row[3]) != _sport(next(c[1] for c in components if c[0] == row[1]))]
                if value in {'completed_as_planned','substituted'} and (not required or not required.issubset(covered)):
                    raise Invalid()
                if value == 'completed_as_planned' and mismatch:
                    raise Invalid()
                if value == 'substituted' and (not mismatch or any(not row[2] for row in mismatch)):
                    raise Invalid()
                details['status'] = value
            snapshot(conn, owner, plan_id, plan[1], actor, action)
            if action == 'linked':
                conn.execute('INSERT INTO planned_session_activities(owner_id,session_id,activity_id,position,component_id,substitution_confirmed) VALUES (%s,%s,%s,(SELECT COALESCE(MAX(position),-1)+1 FROM planned_session_activities WHERE session_id=%s),%s,%s)', (owner,session_id,activity_id,session_id,component_id,substitute))
            elif action == 'unlinked':
                conn.execute('DELETE FROM planned_session_activities WHERE owner_id=%s AND session_id=%s AND activity_id=%s', (owner,session_id,activity_id))
            else:
                conn.execute('UPDATE planned_sessions SET status=%s, updated_at=now() WHERE owner_id=%s AND id=%s', (value,owner,session_id))
            return _finish_change(conn,owner,actor,plan_id,session_id,plan[1],action,activity_id,details)
    except psycopg.errors.UniqueViolation as exc:
        raise Conflict() from exc


def mutate_component(owner, actor, plan_id, session_id, revision, action, sport=None, component_id=None, before_id=None):
    if not config.settings.training_plan_activity_writes_enabled or not _stage2b_enabled():
        raise WritesDisabled()
    if isinstance(revision, bool) or not isinstance(revision, int) or revision < 1 or action not in {'add','remove'}:
        raise Invalid()
    if action == 'add' and sport not in {'running','cycling','swimming','strength','other'}:
        raise Invalid()
    component_id = _activity_id(component_id) if component_id is not None else None
    before_id = _activity_id(before_id) if before_id is not None else None
    with psycopg.connect(store.DATABASE_URL) as conn:
        plan = _plan(conn, owner, plan_id, lock=True)
        session = _session(conn, owner, plan_id, session_id, lock=True)
        if plan[1] != revision:
            raise Conflict()
        components = _components(conn, owner, session_id)
        if session[1] != 'planned' or conn.execute('SELECT 1 FROM planned_session_activities WHERE owner_id=%s AND session_id=%s', (owner,session_id)).fetchone():
            raise Conflict()
        if not components or _sport(components[0][1]) in {'recovery','none'}:
            raise Invalid()
        if action == 'add':
            before = next((c for c in components if c[0] == before_id), None)
            if before_id is not None and before is None:
                raise Invalid()
            position = before[2] if before else components[-1][2] + 1
        else:
            found = next((c for c in components if c[0] == component_id), None)
            if len(components) <= 1 or found is None:
                raise Invalid()
            position = found[2]
        snapshot(conn,owner,plan_id,revision,actor,'component_'+action)
        if action == 'add':
            conn.execute('UPDATE planned_session_components SET position=position+1 WHERE owner_id=%s AND session_id=%s AND position >= %s', (owner,session_id,position))
            component_id = conn.execute('INSERT INTO planned_session_components(owner_id,session_id,position,sport) VALUES (%s,%s,%s,%s) RETURNING id', (owner,session_id,position,sport)).fetchone()[0]
        else:
            conn.execute('DELETE FROM planned_session_components WHERE owner_id=%s AND session_id=%s AND id=%s', (owner,session_id,component_id))
            conn.execute('UPDATE planned_session_components SET position=position-1 WHERE owner_id=%s AND session_id=%s AND position > %s', (owner,session_id,position))
        sports = {_sport(c[1]) for c in _components(conn,owner,session_id)}
        conn.execute('UPDATE planned_sessions SET sport=%s, updated_at=now() WHERE owner_id=%s AND id=%s', (next(iter(sports)) if len(sports)==1 else 'multisport',owner,session_id))
        return _finish_change(conn,owner,actor,plan_id,session_id,revision,'component_added' if action == 'add' else 'component_removed',None,{'component_id':str(component_id),'position':position})


def _session_document(conn, owner, plan_id, session_id, lock=False):
    row = conn.execute('SELECT id, session_date, sequence, sport, session_type, status, optional, document FROM planned_sessions WHERE owner_id=%s AND training_plan_id=%s AND id=%s' + (' FOR UPDATE' if lock else ''), (owner, plan_id, session_id)).fetchone()
    if row is None:
        raise NotFound()
    item = dict(row[7] or {})
    item.update(id=row[0], date=row[1].isoformat(), sequence=row[2], sport=row[3], session_type=row[4], status=row[5], optional=row[6])
    return item, dict(row[7] or {})


def set_environment(owner, actor, plan_id, session_id, expected_revision, environment):
    """Choose indoor (rodillo) or outdoor (exterior) for a cycling session. Both count as the same session."""
    if not isinstance(expected_revision, int) or isinstance(expected_revision, bool) or expected_revision < 1:
        raise Invalid()
    if environment not in workouts.ENVIRONMENTS:
        raise Invalid()
    with psycopg.connect(store.DATABASE_URL) as conn:
        plan = _plan(conn, owner, plan_id, lock=True)
        session, document = _session_document(conn, owner, plan_id, session_id, lock=True)
        if plan[1] != expected_revision:
            raise Conflict()
        if not workouts.exportable(session):
            raise Invalid()
        if workouts.environment(session) == environment:
            return {'revision': plan[1]}
        snapshot(conn, owner, plan_id, plan[1], actor, 'environment_changed')
        updated = workouts.apply_environment({**document, 'sport': session['sport'], 'session_type': session['session_type']}, environment)
        updated.pop('sport', None)
        updated.pop('session_type', None)
        conn.execute('UPDATE planned_sessions SET document=%s, updated_at=now() WHERE owner_id=%s AND id=%s', (Jsonb(updated), owner, session_id))
        # The activity audit only records links and results; the revision snapshot keeps the previous version.
        revision = plan[1] + 1
        conn.execute('UPDATE training_plans SET revision=%s, updated_at=now() WHERE owner_id=%s AND id=%s', (revision, owner, plan_id))
        return {'revision': revision, 'environment': environment, 'duration_min': updated['duration_min']}


def workout_file(owner, plan_id, session_id, fmt, environment=None):
    """Export file of a cycling session: (bytes, file name, content type)."""
    if fmt not in workouts.FORMATS or (environment is not None and environment not in workouts.ENVIRONMENTS):
        raise Invalid()
    with psycopg.connect(store.DATABASE_URL) as conn:
        _plan(conn, owner, plan_id)
        session, _ = _session_document(conn, owner, plan_id, session_id)
    if not workouts.exportable(session):
        raise Invalid()
    return workouts.export(session, fmt, environment), workouts.file_name(session, fmt), workouts.CONTENT_TYPES[fmt]
