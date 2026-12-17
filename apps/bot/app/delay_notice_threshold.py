"""Dependency-free parser for COACH_DELAY_NOTICE_SECONDS.

Kept separate from ``delay_notices`` so the local worker can read the threshold
without importing PostgreSQL or Telegram dependencies.
"""

from __future__ import annotations

import re

MAX_DELAY_NOTICE_SECONDS = 604800


def parse_delay_notice_seconds(raw: str | None) -> int | None:
    """Parse the opt-in threshold. ``None`` means disabled or invalid."""
    if raw is None:
        return None
    value = raw.strip()
    if value in ("", "0") or not re.fullmatch(r"[0-9]+", value):
        return None
    seconds = int(value)
    if not 1 <= seconds <= MAX_DELAY_NOTICE_SECONDS:
        return None
    return seconds
