from __future__ import annotations

import os
from dataclasses import dataclass


@dataclass(frozen=True)
class Settings:
    telegram_bot_token: str | None = os.getenv("TELEGRAM_BOT_TOKEN")
    telegram_allowed_user_id: str | None = os.getenv("TELEGRAM_ALLOWED_USER_ID")
    sync_secret: str | None = os.getenv("SYNC_SECRET")
    public_base_url: str | None = os.getenv("PUBLIC_BASE_URL")
    coach_delay_notice_seconds: str | None = os.getenv("COACH_DELAY_NOTICE_SECONDS")
    coach_alias_routing_enabled: str | None = os.getenv("COACH_ALIAS_ROUTING_ENABLED")
    web_wellness_enabled: bool = os.getenv("WEB_WELLNESS_ENABLED", "false").lower() == "true"
    web_enabled: bool = os.getenv("WEB_ENABLED", "false").lower() == "true"
    web_public_origin: str | None = os.getenv("WEB_PUBLIC_ORIGIN")
    web_trusted_proxy_ips: str = os.getenv("WEB_TRUSTED_PROXY_IPS", "")
    web_sync_owner_id: str | None = os.getenv("WEB_SYNC_OWNER_ID")
    training_plan_activity_links_enabled: bool = os.getenv("TRAINING_PLAN_ACTIVITY_LINKS_ENABLED", "false").lower() == "true"
    training_plan_activity_writes_enabled: bool = os.getenv("TRAINING_PLAN_ACTIVITY_WRITES_ENABLED", "false").lower() == "true"
    training_plan_components_enabled: bool = os.getenv("TRAINING_PLAN_COMPONENTS_ENABLED", "false").lower() == "true"
    goals_enabled: bool = os.getenv("GOALS_ENABLED", "false").lower() == "true"
    web_chat_pending_limit: int = int(os.getenv("WEB_CHAT_PENDING_LIMIT", "2"))
    web_chat_ttl_hours: int = int(os.getenv("WEB_CHAT_TTL_HOURS", "24"))

    def __post_init__(self) -> None:
        if self.training_plan_components_enabled and not self.training_plan_activity_links_enabled:
            raise ValueError("Training plan components require activity-link reads")
        if self.training_plan_activity_writes_enabled and not self.training_plan_activity_links_enabled:
            raise ValueError("Training plan activity writes require activity-link reads")


settings = Settings()
