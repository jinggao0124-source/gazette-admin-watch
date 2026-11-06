"""Configuration for the Gazette administration notice tracker."""
from __future__ import annotations

import os
import json
from dataclasses import dataclass, field
from datetime import date, time
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parent.parent
DEFAULT_DB = PROJECT_ROOT / "data/gazette_admin.sqlite3"
SETTINGS_FILE = PROJECT_ROOT / "settings.json"

# Notice code 2410 = "Appointment of administrators" in The Gazette taxonomy.
NOTICE_CODE = "2410"

# The Gazette's robots.txt advertises `Crawl-delay: 10`, while the published fair
# use policy allows 5 requests per 10 seconds. The policy also requires crawlers to
# honour robots.txt, so the stricter value is the default and the faster one is opt-in.
ROBOTS_CRAWL_DELAY = 10.0
FAIR_USE_INTERVAL = 2.0

PLACEHOLDER_CONTACTS = {
    "",
    "set-your-email@example.com",
    "you@example.com",
    "changeme",
}


class ConfigError(RuntimeError):
    """Raised when the tracker is not configured well enough to crawl politely."""


@dataclass
class Config:
    db_path: Path = DEFAULT_DB
    app_name: str = "GazetteAdminWatch"
    app_version: str = "1.0"
    contact: str = field(default_factory=lambda: os.environ.get("GAZETTE_CONTACT", ""))
    request_interval: float = ROBOTS_CRAWL_DELAY
    timeout: float = 60.0
    max_retries: int = 4
    # Fair use policy: crawl in non-business hours, 21:00-07:00 UK.
    window_start: time = time(21, 0)
    window_end: time = time(7, 0)
    enforce_window: bool = True
    start_date: date = date(2018, 1, 1)
    companies_house_api_key: str | None = field(
        default_factory=lambda: os.environ.get("COMPANIES_HOUSE_API_KEY") or None
    )
    companies_house_interval: float = 0.4

    @classmethod
    def from_env(cls) -> "Config":
        cfg = cls()
        try:
            settings = json.loads(SETTINGS_FILE.read_text(encoding="utf-8-sig")) if SETTINGS_FILE.exists() else {}
            if not isinstance(settings, dict):
                raise ValueError("expected a JSON object")
            cfg.contact = str(settings.get("contact", ""))
            cfg.companies_house_api_key = settings.get("companies_house_api_key") or None
        except (OSError, ValueError) as exc:
            raise ConfigError(f"Cannot read {SETTINGS_FILE.name}: {exc}") from exc
        cfg.contact = os.environ.get("GAZETTE_CONTACT", cfg.contact)
        cfg.companies_house_api_key = os.environ.get(
            "COMPANIES_HOUSE_API_KEY", cfg.companies_house_api_key
        ) or None
        path = Path(os.environ.get("GAZETTE_DB", str(DEFAULT_DB)))
        cfg.db_path = path if path.is_absolute() else PROJECT_ROOT / path
        if os.environ.get("GAZETTE_REQUEST_INTERVAL"):
            cfg.request_interval = float(os.environ["GAZETTE_REQUEST_INTERVAL"])
        if os.environ.get("GAZETTE_ENFORCE_WINDOW"):
            cfg.enforce_window = os.environ["GAZETTE_ENFORCE_WINDOW"].lower() not in {
                "0",
                "false",
                "no",
            }
        if os.environ.get("GAZETTE_START_DATE"):
            cfg.start_date = date.fromisoformat(os.environ["GAZETTE_START_DATE"])
        return cfg

    @property
    def user_agent(self) -> str:
        return f"{self.app_name}/{self.app_version} (+{self.contact})"

    def validate_for_crawling(self) -> None:
        contact = (self.contact or "").strip()
        if contact.lower() in PLACEHOLDER_CONTACTS:
            raise ConfigError(
                "Set GAZETTE_CONTACT to your own email address or website before "
                "crawling. The Gazette fair use policy requires a contact method in "
                "the User-Agent."
            )
        if any(ch in contact for ch in "<>\"'") or not contact.isascii():
            raise ConfigError(
                "GAZETTE_CONTACT must be plain ASCII without HTML characters."
            )
        if self.request_interval < FAIR_USE_INTERVAL:
            raise ConfigError(
                f"request_interval {self.request_interval}s is faster than the fair "
                f"use allowance of one request every {FAIR_USE_INTERVAL}s."
            )
