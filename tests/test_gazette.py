import datetime as dt
import json
from pathlib import Path

import pytest

from gazette_admin.gazette import (
    FeedFilterError,
    iter_feed,
    month_ranges,
    normalise_company_number,
    parse_notice,
    parse_uk_date,
)

FIXTURES = Path(__file__).parent / "fixtures"


def load(name: str) -> str:
    return (FIXTURES / name).read_text(encoding="utf-8")


def test_parse_notice_extracts_company_description_and_dates():
    notice = parse_notice(load("notice_2963272.html"), "2963272")

    assert notice.notice_code == "2410"
    assert notice.appointment_date == dt.date(2018, 2, 1)
    assert len(notice.companies) == 1
    company = notice.primary
    assert company.company_name == "CELLA ENERGY LIMITED"
    assert company.company_number == "09019506"
    assert company.nature_of_business == (
        "Other research and experimental development on natural sciences and engineering"
    )
    assert "Harwell Campus" in company.registered_office
    assert notice.court_name
    assert notice.administrators
    assert notice.administrators[0]["name"]
    assert notice.notice_url == "https://www.thegazette.co.uk/notice/2963272"
    assert notice.content_hash


def test_parse_notice_handles_several_companies_in_one_notice():
    html = """
    <article class="notice">
      <div data-gazettes-type="2410">
        <div data-gazettes="Company" typeof="gazorg:LimitedCompany">
          <span property="gazorg:name">ALPHA LIMITED</span>
          <span property="gazorg:companyNumber">1234567</span>
          <p property="gazorg:natureOfBusiness">Bakery</p>
          <p property="gazorg:hasRegisteredOffice"><span property="vcard:label">1 High St, Leeds, LS1 1AA</span></p>
        </div>
        <div data-gazettes="Company" typeof="gazorg:LimitedCompany">
          <span property="gazorg:name">BETA LIMITED</span>
          <span property="gazorg:companyNumber">SC12345</span>
          <p property="gazorg:hasPrincipalTradingAddress"><span property="vcard:label">2 Low St, Glasgow</span></p>
        </div>
        <p property="insolvency:dateOfAppointment">14 March 2024</p>
      </div>
    </article>
    """
    notice = parse_notice(html, "abc")
    assert [c.company_name for c in notice.companies] == ["ALPHA LIMITED", "BETA LIMITED"]
    assert notice.companies[0].company_number == "01234567"
    assert notice.companies[1].company_number == "SC012345"
    assert notice.companies[1].principal_trading_address == "2 Low St, Glasgow"
    assert notice.appointment_date == dt.date(2024, 3, 14)


@pytest.mark.parametrize(
    "value,expected",
    [
        ("1 February 2018", dt.date(2018, 2, 1)),
        ("05 February 2018", dt.date(2018, 2, 5)),
        ("21st December 2020", dt.date(2020, 12, 21)),
        ("2019-07-04", dt.date(2019, 7, 4)),
        ("4/7/2019", dt.date(2019, 7, 4)),
        ("Sept 2019", None),
        (None, None),
        ("", None),
    ],
)
def test_parse_uk_date(value, expected):
    assert parse_uk_date(value) == expected


def test_month_ranges_covers_every_month_once():
    ranges = list(month_ranges(dt.date(2018, 1, 15), dt.date(2018, 3, 10)))
    assert ranges == [
        (dt.date(2018, 1, 15), dt.date(2018, 1, 31)),
        (dt.date(2018, 2, 1), dt.date(2018, 2, 28)),
        (dt.date(2018, 3, 1), dt.date(2018, 3, 10)),
    ]


def test_month_ranges_crosses_year_boundary():
    ranges = list(month_ranges(dt.date(2019, 12, 1), dt.date(2020, 1, 31)))
    assert ranges[0][1] == dt.date(2019, 12, 31)
    assert ranges[-1] == (dt.date(2020, 1, 1), dt.date(2020, 1, 31))


class FakeResponse:
    def __init__(self, payload):
        self._payload = payload

    def json(self):
        return self._payload

    @property
    def text(self):
        return json.dumps(self._payload)


class FakeClient:
    def __init__(self, pages):
        self.pages = pages
        self.urls = []

    def get(self, url, accept="text/html", auth=None, max_retries=None):
        self.urls.append(url)
        return FakeResponse(self.pages[len(self.urls) - 1])


def _entry(notice_id, code="2410"):
    return {
        "id": f"https://www.thegazette.co.uk/id/notice/{notice_id}",
        "f:notice-code": code,
        "f:status": "published",
        "title": "SOME LIMITED",
        "published": "2024-01-05T17:30:52",
        "updated": "2024-01-08T10:52:34Z",
    }


def test_iter_feed_follows_pagination():
    pages = [
        {"f:total": "3", "entry": [_entry("1"), _entry("2")]},
        {"f:total": "3", "entry": _entry("3")},
    ]
    client = FakeClient(pages)
    entries = list(iter_feed(client, dt.date(2024, 1, 1), dt.date(2024, 1, 31), page_size=2))
    assert [e["notice_id"] for e in entries] == ["1", "2", "3"]
    assert "noticetypes=2410" in client.urls[0]
    assert "results-page=2" in client.urls[1]


def test_iter_feed_rejects_unfiltered_results():
    client = FakeClient([{"f:total": "1", "entry": [_entry("9", code="2450")]}])
    with pytest.raises(FeedFilterError):
        list(iter_feed(client, dt.date(2024, 1, 1), dt.date(2024, 1, 31)))


@pytest.mark.parametrize(
    "raw,expected",
    [("1234567", "01234567"), ("SC12345", "SC012345"), ("  09019506 ", "09019506"), (None, None)],
)
def test_normalise_company_number(raw, expected):
    assert normalise_company_number(raw) == expected
