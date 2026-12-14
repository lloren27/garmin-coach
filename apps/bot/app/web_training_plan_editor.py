from __future__ import annotations

import uuid
from datetime import timedelta

import psycopg
from psycopg.types.json import Jsonb

from . import config, store
from .web_activities import project_activity
from .web_training_plans import _project_plan


class NotFound(Exception):
    pass


class Conflict(Exception):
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


def snapshot(conn, owner, plan_id, revision, actor, summary):
    # The migration may already have saved the same pre-change revision.
    conn.execute("""
        INSERT INTO training_plan_revisions (plan_id, owner_id, revision, snapshot, actor_id, change_summary)
        SELECT p.id, p.owner_id, p.revision,
          jsonb_build_object('plan', to_jsonb(p), 'sessions', COALESCE((
            SELECT jsonb_agg(to_jsonb(s) || jsonb_build_object('activity_ids', COALESCE((
              SELECT jsonb_agg(a.activity_id ORDER BY a.position)
              FROM planned_session_activities a WHERE a.owner_id=s.owner_id AND a.session_id=s.id
            ), '[]'::jsonb)) ORDER BY s.session_date, s.sequence, s.id)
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
        for item in result['plan']['sessions']:
            links = conn.execute("""SELECT a.id, COALESCE((a.started_at_utc AT TIME ZONE 'Europe/Madrid')::date, a.activity_date),
                a.started_at_utc, a.sport, a.document, a.last_seen_at,
                EXISTS (SELECT 1 FROM activity_conflicts c WHERE c.owner_id=a.owner_id AND a.id=ANY(c.activity_ids))
                FROM planned_session_activities l JOIN activities a ON a.owner_id=l.owner_id AND a.id=l.activity_id
                WHERE l.owner_id=%s AND l.session_id=%s ORDER BY l.position""", (owner, item['id'])).fetchall()
            item['activities'] = [_activity_projection({
                'id': a[0], 'activity_date': a[1], 'started_at_utc': a[2], 'sport': a[3],
                'document': a[4], 'last_seen_at': a[5], 'has_conflict': a[6],
            }) for a in links]
        return result


def suggestions(owner, plan_id, session_id):
    with psycopg.connect(store.DATABASE_URL) as conn:
        _plan(conn, owner, plan_id)
        session = _session(conn, owner, plan_id, session_id)
        rows = conn.execute('''SELECT a.id, COALESCE((a.started_at_utc AT TIME ZONE 'Europe/Madrid')::date, a.activity_date) AS madrid_date,
            a.started_at_utc, a.sport, a.document, a.last_seen_at,
            EXISTS (SELECT 1 FROM activity_conflicts c WHERE c.owner_id=a.owner_id AND a.id=ANY(c.activity_ids))
            FROM activities a
            WHERE a.owner_id=%s AND lower(trim(a.sport))=lower(trim(%s))
            AND COALESCE((a.started_at_utc AT TIME ZONE 'Europe/Madrid')::date, a.activity_date) BETWEEN %s AND %s
            AND NOT EXISTS (SELECT 1 FROM planned_session_activities l WHERE l.owner_id=a.owner_id AND l.activity_id=a.id)
            ORDER BY abs(COALESCE((a.started_at_utc AT TIME ZONE 'Europe/Madrid')::date, a.activity_date)-%s), madrid_date DESC, a.id''',
            (owner, session[2], session[3]-timedelta(days=7), session[3]+timedelta(days=7), session[3])).fetchall()
        return {'activities': [_activity_projection({
            'id': r[0], 'activity_date': r[1], 'started_at_utc': r[2], 'sport': r[3],
            'document': r[4], 'last_seen_at': r[5], 'has_conflict': r[6],
        }) for r in rows]}


def mutate(owner, actor, plan_id, session_id, expected_revision, action, value):
    if not config.settings.training_plan_activity_writes_enabled:
        raise WritesDisabled()
    if not isinstance(expected_revision, int) or isinstance(expected_revision, bool) or expected_revision < 1:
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
                if status != 'planned' or activity[0].strip().lower() != session[2].strip().lower():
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
