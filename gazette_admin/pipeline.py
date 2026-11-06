"""Orchestration: historical backfill, weekly update and company enrichment."""
from __future__ import annotations

import datetime as dt
import logging
from dataclasses import asdict, dataclass

from . import db
from .companies import CompanyEnricher, fetch_sic_reference
from .config import NOTICE_CODE, Config
from .gazette import fetch_notice, iter_feed, month_ranges
from .http_client import UK, CrawlPaused, CrawlWindow, HttpClient

LOG = logging.getLogger(__name__)


class WindowClosed(CrawlPaused):
    """Raised when crawling is paused because the crawl window is shut."""


class RequestBudgetExhausted(CrawlPaused):
    """Raised when a run hits its `--max-requests` ceiling."""


@dataclass
class Counters:
    notices_seen: int = 0
    notices_new: int = 0
    notices_updated: int = 0
    notices_skipped: int = 0
    companies_enriched: int = 0
    requests: int = 0


class Pipeline:
    def __init__(
        self,
        config: Config,
        conn,
        ignore_window: bool = False,
        stop_outside_window: bool = False,
        max_requests: int | None = None,
    ) -> None:
        config.validate_for_crawling()
        self.config = config
        self.conn = conn
        self.client = HttpClient(config)
        self.client.before_request = self._before_request
        self.enricher = CompanyEnricher(config, self.client)
        self.window = CrawlWindow(
            config.window_start,
            config.window_end,
            enforced=config.enforce_window and not ignore_window,
        )
        self.stop_outside_window = stop_outside_window
        self.max_requests = max_requests
        self.counters = Counters()

    # ---------------------------------------------------------------- guards
    def _before_request(self, url: str) -> None:
        if self.max_requests is not None and self.counters.requests >= self.max_requests:
            raise RequestBudgetExhausted(
                f"reached the {self.max_requests} request budget for this run"
            )
        self.counters.requests += 1
        if self.window.is_open():
            return
        if self.stop_outside_window:
            raise WindowClosed("crawl window is closed (21:00-07:00 UK by default)")
        wait = self.window.seconds_until_open()
        LOG.info(
            "Crawl window closed; pausing %.1f minutes until 21:00 UK time", wait / 60
        )
        import time as time_module

        while wait > 0:
            chunk = min(wait, 60.0)
            time_module.sleep(chunk)
            wait = self.window.seconds_until_open()

    # --------------------------------------------------------------- ingest
    def ingest_range(self, start: dt.date, end: dt.date, force: bool = False) -> None:
        """Fetch and store every 2410 notice published between two dates."""
        entries = list(iter_feed(self.client, start, end, notice_codes=(NOTICE_CODE,)))
        self.counters.notices_seen += len(entries)
        known = {
            row["notice_id"]: row
            for row in self.conn.execute(
                "SELECT notice_id, updated_date, content_hash FROM notices"
            ).fetchall()
        }
        LOG.info(
            "%s to %s: %d notices in the feed", start, end, len(entries)
        )
        for entry in entries:
            notice_id = entry["notice_id"]
            previous = known.get(notice_id)
            if (
                not force
                and previous is not None
                and previous["content_hash"]
                and previous["updated_date"] == entry["updated"]
            ):
                self.counters.notices_skipped += 1
                continue
            notice = fetch_notice(self.client, notice_id)
            notice.status = entry["status"] or notice.status
            notice.updated_date = entry["updated"]
            outcome = db.upsert_notice(self.conn, notice, published=entry["published"])
            if outcome == "new":
                self.counters.notices_new += 1
            elif outcome == "updated":
                self.counters.notices_updated += 1
            self.conn.commit()

    def backfill(
        self,
        start: dt.date | None = None,
        end: dt.date | None = None,
        enrich: bool = True,
        force: bool = False,
    ) -> Counters:
        start = start or self.config.start_date
        end = end or dt.datetime.now(UK).date()
        cursor = db.get_state(self.conn, "backfill_cursor")
        if cursor and not force:
            resume = dt.date.fromisoformat(cursor)
            if resume > start:
                LOG.info("Resuming backfill from %s", resume)
                start = resume
        run_id = db.start_run(self.conn, "backfill", start, end)
        status, message = "completed", None
        try:
            for month_start, month_end in month_ranges(start, end):
                self.ingest_range(month_start, month_end, force=force)
                # Resume after the month just finished; an interrupted month is left
                # behind the cursor so the next run repeats it.
                db.set_state(
                    self.conn,
                    "backfill_cursor",
                    (month_end + dt.timedelta(days=1)).isoformat(),
                )
                if enrich:
                    self.enrich_companies()
            # The cursor is the next date to load, so a finished range starts after it.
            db.set_state(
                self.conn, "backfill_cursor", (end + dt.timedelta(days=1)).isoformat()
            )
            db.set_state(self.conn, "last_update_through", end.isoformat())
        except (WindowClosed, RequestBudgetExhausted) as exc:
            status, message = "paused", str(exc)
            LOG.warning("Backfill paused: %s", exc)
        except Exception as exc:  # noqa: BLE001 - recorded in the run log
            status, message = "failed", f"{type(exc).__name__}: {exc}"
            LOG.exception("Backfill failed")
        finally:
            db.finish_run(self.conn, run_id, status, message=message, **asdict(self.counters))
        return self.counters

    def update(self, lookback_days: int = 14, enrich: bool = True) -> Counters:
        """Weekly top-up: re-read recent notices and store anything new or amended."""
        today = dt.datetime.now(UK).date()
        through = db.get_state(self.conn, "last_update_through")
        start = (
            dt.date.fromisoformat(through) - dt.timedelta(days=lookback_days)
            if through
            else self.config.start_date
        )
        start = max(start, self.config.start_date)
        run_id = db.start_run(self.conn, "update", start, today)
        status, message = "completed", None
        try:
            for month_start, month_end in month_ranges(start, today):
                self.ingest_range(month_start, month_end)
            if enrich:
                self.enrich_companies()
            db.set_state(self.conn, "last_update_through", today.isoformat())
        except (WindowClosed, RequestBudgetExhausted) as exc:
            status, message = "paused", str(exc)
        except Exception as exc:  # noqa: BLE001
            status, message = "failed", f"{type(exc).__name__}: {exc}"
            LOG.exception("Update failed")
        finally:
            db.finish_run(self.conn, run_id, status, message=message, **asdict(self.counters))
        return self.counters

    # -------------------------------------------------------------- enrich
    def enrich_companies(
        self, limit: int | None = None, refresh_before: str | None = None
    ) -> int:
        numbers = db.companies_needing_enrichment(
            self.conn, limit=limit, refresh_before=refresh_before
        )
        if not numbers:
            return 0
        LOG.info(
            "Enriching %d companies via %s", len(numbers), self.enricher.source_name
        )
        done = 0
        for number in numbers:
            profile = self.enricher.fetch(number)
            if profile is None:
                db.record_enrich_attempt(self.conn, number, self.enricher.last_error)
                continue
            db.upsert_company(self.conn, profile)
            if not profile.registered_address and not profile.sic_codes:
                db.record_enrich_attempt(self.conn, number, "profile had no usable fields")
                continue
            self.conn.commit()
            done += 1
            self.counters.companies_enriched += 1
        return done

    def refresh_sic_reference(self) -> int:
        rows = fetch_sic_reference(self.client)
        return db.store_sic_reference(self.conn, rows)
