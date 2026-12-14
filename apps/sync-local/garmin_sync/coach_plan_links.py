"""Resolve authoritative Stage 2 links, or the legacy single-link shape."""


def activity_ids(session):
    if 'activity_ids' in session:
        raw = session.get('activity_ids')
        values = raw if isinstance(raw, (list, tuple)) else ()
    else:
        legacy = session.get('completed_activity_id')
        values = (legacy,) if legacy else ()
    result = []
    seen = set()
    for value in values:
        if not isinstance(value, str) or not value.strip():
            continue
        value = value.strip()
        canonical = value.removeprefix('activity:')
        if canonical not in seen:
            seen.add(canonical)
            result.append(canonical)
    return tuple(result)


def has_links(session):
    return bool(activity_ids(session))


def matches_activity(session, link, evidence_id, source_records):
    if str(evidence_id).removeprefix('activity:') == link:
        return True
    expected = session.get('activity_sources') or {}
    identities = {(str(item.get('source')), str(item.get('source_activity_id')))
                  for item in expected.get(link, ()) if hasattr(item, 'get')}
    return any((str(item.get('source')), str(item.get('source_activity_id'))) in identities
               for item in (source_records or ()) if hasattr(item, 'get'))


def result_confirmed(session):
    if 'activity_ids' not in session:
        return bool(activity_ids(session))
    return session.get('status') in {'completed_as_planned', 'partially_completed', 'manually_completed', 'skipped', 'completed', 'partial'}
