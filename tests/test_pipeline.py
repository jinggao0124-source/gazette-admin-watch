import datetime as dt
from datetime import time

import pytest

from gazette_admin import db
from gazette_admin.config import Config, ConfigError
from tests.conftest import make_notice
from gazette_admin.http_client import CrawlWindow
from gazette_admin.pipeline import Pipeline, RequestBudgetExhausted

NOTICE_HTML = """
<article class="notice">
  <div data-gazettes-type="2410">
    <div data-gazettes="Company" typeof="gazorg:LimitedCompany">
      <span property="gazorg:name">{name}</span>
      <span property="gazorg:companyNumber">{number}</span>
      <p property="gazorg:natureOfBusiness">{nature}</p>
      <p property="gazorg:hasRegisteredOffice"><span property="vcard:label">{address}</span></p>
    </div>
    <p property="insolvency:dateOfAppointment">{appointed}</p>
  </div>
</article>
"""

COMPANY_HTML = """
<html><body><h1>{name}</h1>
<dl class="company-profile">
  <div><dt>Registered address:</dt><dd>{address}</dd></div>
  <div><dt>Nature of business (SIC):</dt><dd><ul><li>41201 - Construction of commercial buildings</li></ul></dd></div>
  <div><dt>Company type:</dt><dd>Private Limited Company</dd></div>
  <div><dt>Incorporated on:</dt><dd>1 May 2010</dd></div>
</dl></body></html>
"""


class FakeResponse:
    def __init__(self, payload=None, text=""):
        self._payload = payload
        self.text = text

    def json(self):
        return self._payload


class FakeGazette:
    """Serves a two-notice feed plus notice and company pages."""

    def __init__(self, updated="2024-03-21T09:00:00Z"):
        self.updated = updated
        self.calls = []
        self.before_request = None
        self.retry_budget = None

    def get(self, url, accept="text/html", auth=None, max_retries=None):
        if self.before_request:
            self.before_request(url)
        self.calls.append(url)
        if "/notice/data.json" in url:
            entries = [
                {
                    "id": f"https://www.thegazette.co.uk/id/notice/{nid}",
                    "f:notice-code": "2410",
                    "f:status": "published",
                    "title": name,
                    "published": "2024-03-20T10:00:00",
                    "updated": self.updated,
                }
                for nid, name in (("101", "ALPHA LIMITED"), ("102", "BETA LIMITED"))
            ]
            return FakeResponse(payload={"f:total": "2", "entry": entries})
        if "/company/" in url:
            number = url.rstrip("/").rsplit("/", 1)[-1]
            return FakeResponse(
                text=COMPANY_HTML.format(name="ALPHA LIMITED", address=f"{number} High St, Leeds, LS1 1AA")
            )
        notice_id = url.rstrip("/").rsplit("/", 1)[-1]
        return FakeResponse(
            text=NOTICE_HTML.format(
                name="ALPHA LIMITED" if notice_id == "101" else "BETA LIMITED",
                number="01234567" if notice_id == "101" else "07654321",
                nature="Construction",
                address="1 High St, Leeds, LS1 1AA",
                appointed="18 March 2024",
            )
        )


def build_pipeline(conn, fake, **kwargs):
    config = Config(contact="tests@example.org", request_interval=2.0, enforce_window=False)
    pipeline = Pipeline(config, conn, ignore_window=True, **kwargs)
    pipeline.client = fake
    pipeline.enricher.gazette.client = fake
    fake.before_request = pipeline._before_request
    return pipeline


def test_ingest_range_stores_notices_and_companies(conn):
    fake = FakeGazette()
    pipeline = build_pipeline(conn, fake)
    pipeline.ingest_range(dt.date(2024, 3, 1), dt.date(2024, 3, 31))

    assert pipeline.counters.notices_seen == 2
    assert pipeline.counters.notices_new == 2
    rows = conn.execute(
        "SELECT company_name, company_number, nature_of_business FROM notice_companies ORDER BY company_name"
    ).fetchall()
    assert [row["company_name"] for row in rows] == ["ALPHA LIMITED", "BETA LIMITED"]
    notice = conn.execute("SELECT * FROM notices WHERE notice_id='101'").fetchone()
    assert notice["appointment_date"] == "2024-03-18"
    assert notice["published_date"] == "2024-03-20"
    assert notice["status"] == "published"


def test_second_run_skips_unchanged_notices(conn):
    fake = FakeGazette()
    pipeline = build_pipeline(conn, fake)
    pipeline.ingest_range(dt.date(2024, 3, 1), dt.date(2024, 3, 31))
    requests_after_first = len(fake.calls)

    second = build_pipeline(conn, FakeGazette())
    second.ingest_range(dt.date(2024, 3, 1), dt.date(2024, 3, 31))
    assert second.counters.notices_skipped == 2
    assert second.counters.notices_new == 0
    assert len(second.client.calls) == 1  # feed only, no notice pages
    assert requests_after_first == 3


def test_amended_notice_is_refetched_when_feed_timestamp_changes(conn):
    build_pipeline(conn, FakeGazette()).ingest_range(dt.date(2024, 3, 1), dt.date(2024, 3, 31))
    amended = build_pipeline(conn, FakeGazette(updated="2024-04-01T09:00:00Z"))
    amended.ingest_range(dt.date(2024, 3, 1), dt.date(2024, 3, 31))
    assert amended.counters.notices_skipped == 0
    row = conn.execute("SELECT updated_date FROM notices WHERE notice_id='101'").fetchone()
    assert row["updated_date"] == "2024-04-01T09:00:00Z"


def test_enrichment_fills_address_sic_and_legal_form(conn):
    pipeline = build_pipeline(conn, FakeGazette())
    pipeline.ingest_range(dt.date(2024, 3, 1), dt.date(2024, 3, 31))
    assert pipeline.enrich_companies() == 2

    company = conn.execute(
        "SELECT * FROM companies WHERE company_number='01234567'"
    ).fetchone()
    assert company["company_type"] == "Private Limited Company"
    assert "High St" in company["registered_address"]
    assert company["incorporation_date"] == "2010-05-01"
    sic = conn.execute(
        "SELECT sic_code, sic_section FROM company_sic WHERE company_number='01234567'"
    ).fetchone()
    assert (sic["sic_code"], sic["sic_section"]) == ("41201", "F")
    assert db.companies_needing_enrichment(conn) == []


def test_backfill_records_run_and_cursor(conn):
    pipeline = build_pipeline(conn, FakeGazette())
    pipeline.backfill(start=dt.date(2024, 3, 1), end=dt.date(2024, 3, 31))

    run = db.recent_runs(conn, 1)[0]
    assert run["kind"] == "backfill"
    assert run["status"] == "completed"
    assert run["notices_new"] == 2
    assert db.get_state(conn, "backfill_cursor") == "2024-04-01"
    assert db.get_state(conn, "last_update_through") == "2024-03-31"


def test_backfill_pauses_on_request_budget_and_resumes(conn):
    pipeline = build_pipeline(conn, FakeGazette(), max_requests=2)
    pipeline.backfill(start=dt.date(2024, 3, 1), end=dt.date(2024, 3, 31))
    run = db.recent_runs(conn, 1)[0]
    assert run["status"] == "paused"
    assert "request budget" in run["message"]
    assert conn.execute("SELECT COUNT(*) FROM notices").fetchone()[0] == 1

    resumed = build_pipeline(conn, FakeGazette())
    resumed.backfill(start=dt.date(2024, 3, 1), end=dt.date(2024, 3, 31))
    assert conn.execute("SELECT COUNT(*) FROM notices").fetchone()[0] == 2


def test_update_uses_lookback_window_and_stores_cursor(conn):
    db.set_state(conn, "last_update_through", "2024-03-25")
    fake = FakeGazette()
    pipeline = build_pipeline(conn, fake)
    pipeline.update(lookback_days=10)

    feed_calls = [url for url in fake.calls if "/notice/data.json" in url]
    assert "start-publish-date=2024-03-15" in feed_calls[0]
    assert db.get_state(conn, "last_update_through") == dt.datetime.now().date().isoformat()


def test_request_budget_raises_before_the_request_is_made(conn):
    pipeline = build_pipeline(conn, FakeGazette(), max_requests=0)
    with pytest.raises(RequestBudgetExhausted):
        pipeline._before_request("https://example.org")


def test_crawl_window_covers_overnight_range():
    window = CrawlWindow(time(21, 0), time(7, 0))
    assert window.is_open(dt.datetime(2024, 3, 1, 23, 0, tzinfo=dt.timezone.utc))
    assert window.is_open(dt.datetime(2024, 3, 1, 3, 0, tzinfo=dt.timezone.utc))
    assert not window.is_open(dt.datetime(2024, 3, 1, 12, 0, tzinfo=dt.timezone.utc))
    wait = window.seconds_until_open(dt.datetime(2024, 3, 1, 12, 0, tzinfo=dt.timezone.utc))
    assert 8 * 3600 <= wait <= 10 * 3600
    assert CrawlWindow(time(21, 0), time(7, 0), enforced=False).is_open(
        dt.datetime(2024, 3, 1, 12, 0, tzinfo=dt.timezone.utc)
    )


def test_config_requires_a_real_contact_and_polite_interval():
    with pytest.raises(ConfigError):
        Config(contact="").validate_for_crawling()
    with pytest.raises(ConfigError):
        Config(contact="set-your-email@example.com").validate_for_crawling()
    with pytest.raises(ConfigError):
        Config(contact="me@example.org", request_interval=0.1).validate_for_crawling()
    Config(contact="me@example.org", request_interval=10.0).validate_for_crawling()


def test_user_agent_identifies_app_and_contact():
    config = Config(contact="me@example.org")
    assert config.user_agent == "GazetteAdminWatch/1.0 (+me@example.org)"


def test_failed_company_lookup_is_recorded_and_not_retried_next_week(conn):
    class FailingGazette(FakeGazette):
        def get(self, url, accept="text/html", auth=None, max_retries=None):
            if "/company/" in url:
                self.retry_budget = max_retries
                raise RuntimeError("HTTP 500")
            return super().get(url, accept=accept, auth=auth, max_retries=max_retries)

    fake = FailingGazette()
    pipeline = build_pipeline(conn, fake)
    pipeline.ingest_range(dt.date(2024, 3, 1), dt.date(2024, 3, 31))
    assert pipeline.enrich_companies() == 0
    # Company pages get a short retry budget; a persistent 500 must not burn the ladder.
    assert fake.retry_budget == 2

    row = conn.execute(
        "SELECT attempts, last_error, registered_address FROM companies WHERE company_number='01234567'"
    ).fetchone()
    assert row["attempts"] == 1
    assert "500" in row["last_error"]
    assert row["registered_address"] is None

    # The weekly run should leave these alone rather than re-requesting every time.
    assert db.companies_needing_enrichment(conn) == []


def test_failed_lookup_is_retried_after_the_cooling_off_period(conn):
    db.upsert_notice(conn, make_notice("201", company_number="01234567"))
    db.record_enrich_attempt(conn, "01234567", "HTTP 500")
    assert db.companies_needing_enrichment(conn) == []

    stale = (
        dt.datetime.now(dt.timezone.utc)
        - dt.timedelta(days=db.FAILED_LOOKUP_RETRY_DAYS + 1)
    ).isoformat(timespec="seconds")
    conn.execute("UPDATE companies SET last_attempt_at = ?", (stale,))
    conn.commit()
    assert db.companies_needing_enrichment(conn) == ["01234567"]


def test_enriched_companies_are_not_counted_as_unavailable(conn):
    pipeline = build_pipeline(conn, FakeGazette())
    pipeline.ingest_range(dt.date(2024, 3, 1), dt.date(2024, 3, 31))
    pipeline.enrich_companies()
    stats = db.stats(conn)
    assert stats["companies_enriched"] == 2
    assert stats["companies_unavailable"] == 0


def test_completed_months_are_not_rewalked_on_a_later_run(conn):
    first = build_pipeline(conn, FakeGazette())
    first.backfill(start=dt.date(2024, 3, 1), end=dt.date(2024, 3, 31))
    assert db.get_state(conn, "backfill_cursor") == "2024-04-01"

    second = build_pipeline(conn, FakeGazette())
    second.backfill(start=dt.date(2024, 3, 1), end=dt.date(2024, 3, 31))
    assert second.counters.requests == 0  # nothing left to load, not even a feed page
    assert db.recent_runs(conn, 1)[0]["status"] == "completed"


def test_force_rereads_months_behind_the_cursor(conn):
    build_pipeline(conn, FakeGazette()).backfill(
        start=dt.date(2024, 3, 1), end=dt.date(2024, 3, 31)
    )
    forced = build_pipeline(conn, FakeGazette())
    forced.backfill(start=dt.date(2024, 3, 1), end=dt.date(2024, 3, 31), force=True)
    assert forced.counters.notices_seen == 2
    assert forced.counters.notices_skipped == 0
