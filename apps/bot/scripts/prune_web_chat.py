#!/usr/bin/env python3
"""Dry-run-first retention for completed web chat and expired web auth rows."""
from __future__ import annotations

import argparse
import os

import psycopg


DATABASE_URL = os.getenv("DATABASE_URL")


def prune_finished_web_jobs(*, older_than_days: int = 90, apply: bool = False) -> dict[str, int]:
    if isinstance(older_than_days, bool) or not isinstance(older_than_days, int) or older_than_days < 1:
        raise ValueError("older_than_days must be a positive integer")
    if not DATABASE_URL:
        raise RuntimeError("DATABASE_URL is required")

    with psycopg.connect(DATABASE_URL) as conn:
        with conn.transaction():
            job_count = conn.execute(
                """select count(*) from coach_ai_jobs
                   where delivery_channel = 'web'
                     and status in ('completed', 'failed', 'expired')
                     and created_at < now() - (%s * interval '1 day')""",
                (older_than_days,),
            ).fetchone()[0]
            session_count = conn.execute(
                """select count(*) from web_sessions
                   where expires_at <= now() or revoked_at is not null"""
            ).fetchone()[0]
            account_attempt_count = conn.execute(
                """select count(*) from web_login_attempts
                   where retry_after is null or retry_after <= now()"""
            ).fetchone()[0]
            ip_attempt_count = conn.execute(
                """select count(*) from web_login_ip_attempts
                   where retry_after is null or retry_after <= now()"""
            ).fetchone()[0]
            eligible = job_count + session_count + account_attempt_count + ip_attempt_count
            if not apply:
                return {
                    "eligible": eligible,
                    "jobs_eligible": job_count,
                    "sessions_eligible": session_count,
                    "login_attempts_eligible": account_attempt_count + ip_attempt_count,
                    "deleted": 0,
                }

            conn.execute(
                """delete from coach_ai_jobs
                   where delivery_channel = 'web'
                     and status in ('completed', 'failed', 'expired')
                     and created_at < now() - (%s * interval '1 day')""",
                (older_than_days,),
            )
            conn.execute(
                "delete from web_sessions where expires_at <= now() or revoked_at is not null"
            )
            conn.execute(
                "delete from web_login_attempts where retry_after is null or retry_after <= now()"
            )
            conn.execute(
                "delete from web_login_ip_attempts where retry_after is null or retry_after <= now()"
            )
            return {
                "eligible": eligible,
                "jobs_eligible": job_count,
                "sessions_eligible": session_count,
                "login_attempts_eligible": account_attempt_count + ip_attempt_count,
                "deleted": eligible,
            }


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--older-than-days", type=int, default=90)
    parser.add_argument("--apply", action="store_true", help="delete eligible rows; default is dry-run")
    args = parser.parse_args()
    result = prune_finished_web_jobs(older_than_days=args.older_than_days, apply=args.apply)
    print(
        "eligible={eligible} jobs={jobs_eligible} sessions={sessions_eligible} "
        "login_attempts={login_attempts_eligible} deleted={deleted}".format(**result)
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())