"""Dry-run by default; run from apps/bot with python -m scripts.backfill_activities."""
from __future__ import annotations

import argparse
import json

from app.activity_repository import backfill_sync_history, ensure_activity_schema


def main() -> None:
    parser = argparse.ArgumentParser(description="Import synced activities into the history table")
    parser.add_argument("--owner-id", required=True, help="Existing athlete owner ID")
    parser.add_argument("--apply", action="store_true", help="Write the imported activities")
    args = parser.parse_args()
    if args.apply:
        ensure_activity_schema()
    result = backfill_sync_history(args.owner_id, dry_run=not args.apply)
    print(json.dumps(result, ensure_ascii=False))


if __name__ == "__main__":
    main()
