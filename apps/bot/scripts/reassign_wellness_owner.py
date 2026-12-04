"""One-time, guarded correction of historical wellness ownership.

Run from apps/bot with DATABASE_URL and WEB_SYNC_OWNER_ID set. Dry-run is the
default; --apply changes only owner_id in wellness_daily inside one transaction.
"""
from __future__ import annotations

import argparse
import json
import os

import psycopg


def reassign_wellness_owner(
    conn: psycopg.Connection, target_owner: str, expected_count: int, *, apply: bool = False
) -> dict[str, int | bool]:
    if not target_owner or target_owner == "default" or expected_count <= 0:
        raise ValueError("a non-default owner and positive expected count are required")
    if apply:
        conn.execute("LOCK TABLE wellness_daily IN SHARE ROW EXCLUSIVE MODE")

    account_query = "select id from web_accounts where owner_id=%s and disabled_at is null"
    if apply:
        account_query += " for share"
    if len(conn.execute(account_query, (target_owner,)).fetchall()) != 1:
        raise ValueError("expected exactly one active web account for target owner")

    counts = conn.execute(
        """select
               count(*) filter (where owner_id='default'),
               count(*) filter (where owner_id=%s),
               count(*) filter (where owner_id not in ('default', %s))
           from wellness_daily""",
        (target_owner, target_owner),
    ).fetchone()
    source_count, target_count, other_count = counts
    result: dict[str, int | bool] = {
        "source_count": source_count,
        "target_count": target_count,
        "other_count": other_count,
        "moved_count": 0,
        "already_applied": False,
    }
    if other_count:
        raise ValueError("unexpected wellness owner present")
    if source_count == 0 and target_count == expected_count:
        result["already_applied"] = True
        return result
    if source_count != expected_count:
        raise ValueError("source wellness count differs from expected count")

    overlap = conn.execute(
        """select count(*) from wellness_daily source
           join wellness_daily target
             on target.owner_id=%s
            and target.wellness_date=source.wellness_date
            and target.source=source.source
           where source.owner_id='default'""",
        (target_owner,),
    ).fetchone()[0]
    if overlap:
        raise ValueError("wellness date/source collision with target owner")
    if not apply:
        return result

    before = conn.execute(
        """select wellness_date, source, md5(document::text), updated_at
           from wellness_daily where owner_id='default'
           order by wellness_date, source"""
    ).fetchall()
    moved = conn.execute(
        """update wellness_daily set owner_id=%s where owner_id='default'
           returning wellness_date, source, md5(document::text), updated_at""",
        (target_owner,),
    ).fetchall()
    if sorted(moved) != before or len(moved) != expected_count:
        raise ValueError("wellness rows changed unexpectedly; transaction must roll back")
    result["moved_count"] = len(moved)
    return result


def main() -> None:
    parser = argparse.ArgumentParser(description="Check or correct historical wellness owner")
    parser.add_argument("--expected-count", type=int, required=True)
    parser.add_argument("--apply", action="store_true", help="commit the guarded owner correction")
    args = parser.parse_args()
    url = os.getenv("DATABASE_URL")
    owner = os.getenv("WEB_SYNC_OWNER_ID")
    if not url or not owner:
        parser.error("DATABASE_URL and WEB_SYNC_OWNER_ID are required")
    with psycopg.connect(url) as conn:
        if not args.apply:
            conn.execute("SET TRANSACTION READ ONLY")
        conn.execute("SET LOCAL lock_timeout = '5s'")
        conn.execute("SET LOCAL statement_timeout = '30s'")
        result = reassign_wellness_owner(conn, owner, args.expected_count, apply=args.apply)
    print(json.dumps({"applied": args.apply, **result}))


if __name__ == "__main__":
    main()
