"""Polite HTTP access to thegazette.co.uk and the Companies House API."""
from __future__ import annotations

import logging
import threading
import time as time_module
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Callable
from zoneinfo import ZoneInfo

import requests

from .config import Config

LOG = logging.getLogger(__name__)
UK = ZoneInfo("Europe/London")


class RateLimiter:
    """Allows one request per `min_interval` seconds across threads."""

    def __init__(self, min_interval: float) -> None:
        self.min_interval = min_interval
        self._lock = threading.Lock()
        self._next_allowed = 0.0

    def acquire(self) -> None:
        with self._lock:
            now = time_module.monotonic()
            wait = self._next_allowed - now
            if wait > 0:
                time_module.sleep(wait)
                now = time_module.monotonic()
            self._next_allowed = now + self.min_interval


@dataclass
class CrawlWindow:
    """The 21:00-07:00 UK window the fair use policy asks crawlers to use."""

    start: object
    end: object
    enforced: bool = True

    def is_open(self, now: datetime | None = None) -> bool:
        if not self.enforced:
            return True
        now = (now or datetime.now(UK)).astimezone(UK)
        current = now.time()
        if self.start <= self.end:
            return self.start <= current < self.end
        return current >= self.start or current < self.end

    def seconds_until_open(self, now: datetime | None = None) -> float:
        if self.is_open(now):
            return 0.0
        now = (now or datetime.now(UK)).astimezone(UK)
        target = now.replace(
            hour=self.start.hour, minute=self.start.minute, second=0, microsecond=0
        )
        if target <= now:
            target += timedelta(days=1)
        return (target - now).total_seconds()


class TooManyRequests(RuntimeError):
    pass


class CrawlPaused(RuntimeError):
    """Control flow that profile lookup error handling must not swallow."""


class HttpClient:
    """Rate-limited GET client with 429/5xx backoff."""

    def __init__(self, config: Config, limiter: RateLimiter | None = None) -> None:
        self.config = config
        self.limiter = limiter or RateLimiter(config.request_interval)
        self.session = requests.Session()
        self.session.headers["User-Agent"] = config.user_agent
        self.request_count = 0
        self.before_request: Callable[[str], None] | None = None

    def get(
        self,
        url: str,
        accept: str = "text/html",
        auth=None,
        max_retries: int | None = None,
    ) -> requests.Response:
        last_error: Exception | None = None
        attempts = max_retries or self.config.max_retries
        for attempt in range(attempts):
            self.limiter.acquire()
            if self.before_request is not None:
                # Check after rate-limit waits, and again for every retry.
                self.before_request(url)
            self.request_count += 1
            try:
                response = self.session.get(
                    url,
                    headers={"Accept": accept},
                    timeout=self.config.timeout,
                    auth=auth,
                )
            except requests.RequestException as exc:  # transient network trouble
                last_error = exc
                sleep_for = min(60.0, 2.0**attempt * self.config.request_interval)
                LOG.warning("GET %s failed (%s); retrying in %.0fs", url, exc, sleep_for)
                time_module.sleep(sleep_for)
                continue

            if response.status_code == 429:
                retry_after = response.headers.get("Retry-After")
                sleep_for = _retry_after_seconds(retry_after, attempt, self.config)
                LOG.warning(
                    "429 Too Many Requests for %s; honouring Retry-After=%ss",
                    url,
                    retry_after or sleep_for,
                )
                time_module.sleep(sleep_for)
                last_error = TooManyRequests(url)
                continue

            if response.status_code >= 500:
                sleep_for = min(120.0, 2.0**attempt * self.config.request_interval)
                LOG.warning(
                    "HTTP %s for %s; retrying in %.0fs",
                    response.status_code,
                    url,
                    sleep_for,
                )
                last_error = requests.HTTPError(f"HTTP {response.status_code}")
                time_module.sleep(sleep_for)
                continue

            response.raise_for_status()
            return response

        raise RuntimeError(f"GET {url} failed after retries: {last_error}")


def _retry_after_seconds(header: str | None, attempt: int, config: Config) -> float:
    if header:
        try:
            return max(1.0, float(header))
        except ValueError:
            try:
                retry_at = datetime.strptime(header, "%a, %d %b %Y %H:%M:%S %Z")
                return max(1.0, (retry_at - datetime.utcnow()).total_seconds())
            except ValueError:
                pass
    return min(300.0, 2.0 ** (attempt + 1) * config.request_interval)
