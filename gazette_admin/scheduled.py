"""Hourly launcher: history on available nights, then a weekly top-up."""
import datetime as dt
import logging

from . import db
from .http_client import UK, CrawlWindow
from .pipeline import Pipeline, WindowClosed, RequestBudgetExhausted

LOG = logging.getLogger(__name__)


def run_scheduled(config, conn, now=None):
    now = now or dt.datetime.now(UK)
    # This command always honours the window, even if an environment override
    # disables it for interactive commands.
    if not CrawlWindow(config.window_start, config.window_end).is_open(now):
        LOG.info("Outside 21:00-07:00 UK. Will try at the next scheduled check.")
        return 0
    config.enforce_window = True
    pipeline = Pipeline(config, conn, stop_outside_window=True)
    through = db.get_state(conn, "last_update_through")
    if not through:
        pipeline.backfill(end=now.astimezone(UK).date())
    else:
        last = db.get_state(conn, "automatic_last_success")
        if last and now - dt.datetime.fromisoformat(last) < dt.timedelta(days=7):
            return 0
        pipeline.update()
    run = db.recent_runs(conn, 1)[0]
    if run["status"] == "failed":
        return 1
    if run["status"] != "completed":
        return 0
    # A prior interruption can leave company profiles behind the history cursor.
    try:
        pipeline.enrich_companies()
    except (WindowClosed, RequestBudgetExhausted):
        return 0
    db.set_state(conn, "automatic_last_success", now.isoformat())
    return 0
