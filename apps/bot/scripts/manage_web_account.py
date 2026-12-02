"""Run from apps/bot with: python -m scripts.manage_web_account create|reset."""
from __future__ import annotations

import argparse
import getpass

from app.web_auth import (
    create_initial_account,
    ensure_web_schema,
    find_account_id,
    reset_password,
)


def main() -> None:
    parser = argparse.ArgumentParser(description="Manage the private web account")
    subcommands = parser.add_subparsers(dest="action", required=True)
    create = subcommands.add_parser("create")
    create.add_argument("--owner-id", required=True, help="Existing athlete owner ID")
    create.add_argument("--email", required=True)
    reset = subcommands.add_parser("reset")
    reset.add_argument("--email", required=True)
    args = parser.parse_args()
    password = getpass.getpass("New password (at least 12 characters): ")
    confirmation = getpass.getpass("Repeat password: ")
    if password != confirmation:
        parser.error("passwords do not match")
    ensure_web_schema()
    if args.action == "create":
        create_initial_account(args.owner_id, args.email, password)
        print("Initial web account created")
    else:
        account_id = find_account_id(args.email)
        if account_id is None:
            parser.error("account not found")
        reset_password(account_id, password)
        print("Password reset; sessions revoked and login delays cleared")


if __name__ == "__main__":
    main()
