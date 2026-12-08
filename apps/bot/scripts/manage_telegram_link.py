"""Inspect, create or revoke an explicitly verified Telegram account link."""
from __future__ import annotations

import argparse

from app.telegram_links import (
    link_telegram_user,
    revoke_telegram_link,
    telegram_link_status,
)


def main() -> None:
    parser = argparse.ArgumentParser(description="Manage the initial Telegram account link")
    commands = parser.add_subparsers(dest="action", required=True)
    for action in ("status", "create", "revoke"):
        command = commands.add_parser(action)
        command.add_argument("--account-id", required=True)
        command.add_argument("--telegram-user-id", required=True)
        command.add_argument("--owner-id", required=True)
    args = parser.parse_args()
    if args.action == "status":
        print(telegram_link_status(args.account_id, args.telegram_user_id, args.owner_id))
    elif args.action == "create":
        link_telegram_user(args.account_id, args.telegram_user_id, args.owner_id)
        print("Telegram account linked")
    else:
        if telegram_link_status(args.account_id, args.telegram_user_id, args.owner_id) != "active":
            parser.error("active link for expected owner not found")
        if not revoke_telegram_link(args.telegram_user_id, args.account_id):
            parser.error("active link not found")
        print("Telegram account link revoked")


if __name__ == "__main__":
    main()
