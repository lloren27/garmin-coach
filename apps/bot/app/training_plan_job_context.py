"""Capture the plan state visible to a newly created job in one MVCC snapshot."""


def capture(conn, job_id: str, owner_id: str):
    has_components = conn.execute("SELECT to_regclass('planned_session_components')").fetchone()[0] is not None
    component_fields = """, 'component_context_version', 1,
        'components', COALESCE((SELECT jsonb_agg(jsonb_build_object('id', c.id, 'position', c.position, 'sport', c.sport) ORDER BY c.position)
            FROM planned_session_components c WHERE c.owner_id=s.owner_id AND c.session_id=s.id), '[]'::jsonb),
        'component_links', COALESCE((SELECT jsonb_agg(jsonb_build_object('activity_id', l.activity_id,
            'component_id', l.component_id, 'substitution_confirmed', l.substitution_confirmed) ORDER BY l.position)
            FROM planned_session_activities l WHERE l.owner_id=s.owner_id AND l.session_id=s.id), '[]'::jsonb)""" if has_components else ''
    row = conn.execute("""
        INSERT INTO training_plan_job_contexts (job_id, owner_id, captured_at, plans)
        SELECT %s, %s, clock_timestamp(), COALESCE(jsonb_agg(plan ORDER BY created_at, id), '[]'::jsonb)
        FROM (
            SELECT p.id, p.created_at,
                (CASE WHEN jsonb_typeof(p.document) = 'object' THEN p.document ELSE '{}'::jsonb END)
                || jsonb_build_object(
                    'id', p.id, 'owner_id', p.owner_id, 'status', p.status,
                    'revision', p.revision, 'start_date', p.start_date, 'end_date', p.end_date,
                    'objective', p.objective, 'mode', p.mode, 'source_sync_at', p.source_sync_at,
                    'created_at', p.created_at, 'updated_at', p.updated_at,
                    'sessions', COALESCE((
                        SELECT jsonb_agg(
                            (CASE WHEN jsonb_typeof(s.document) = 'object' THEN s.document ELSE '{}'::jsonb END)
                            || jsonb_build_object(
                                'id', s.id, 'training_plan_id', s.training_plan_id, 'owner_id', s.owner_id,
                                'date', s.session_date, 'sequence', s.sequence, 'sport', s.sport,
                                'session_type', s.session_type, 'status', s.status, 'optional', s.optional,
                                'completed_activity_id', s.completed_activity_id,
                                'created_at', s.created_at, 'updated_at', s.updated_at,
                                'activity_ids', COALESCE((
                                    SELECT jsonb_agg(l.activity_id ORDER BY l.position)
                                    FROM planned_session_activities l
                                    WHERE l.owner_id=s.owner_id AND l.session_id=s.id
                                ), '[]'::jsonb),
                                'activity_sources', COALESCE((
                                    SELECT jsonb_object_agg(l.activity_id::text, COALESCE((
                                        SELECT jsonb_agg(jsonb_build_object('source', r.source,
                                            'source_activity_id', r.source_activity_id)
                                            ORDER BY r.source, r.source_activity_id)
                                        FROM activity_source_records r
                                        WHERE r.owner_id=l.owner_id AND r.activity_id=l.activity_id
                                    ), '[]'::jsonb))
                                    FROM planned_session_activities l
                                    WHERE l.owner_id=s.owner_id AND l.session_id=s.id
                                ), '{}'::jsonb)
                            """ + component_fields + """
                            ) ORDER BY s.session_date, s.sequence, s.id)
                        FROM planned_sessions s WHERE s.owner_id=p.owner_id AND s.training_plan_id=p.id
                    ), '[]'::jsonb)
                ) AS plan
            FROM training_plans p WHERE p.owner_id=%s
        ) visible_plans
        RETURNING captured_at, plans
    """, (job_id, owner_id, owner_id)).fetchone()
    return row
