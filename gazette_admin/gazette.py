"""Read administration notices (code 2410) from The Gazette."""
from __future__ import annotations

import datetime as dt
import hashlib
import json
import logging
import re
from dataclasses import dataclass, field
from typing import Iterable, Iterator

from lxml import html as lxml_html

from .config import NOTICE_CODE
from .http_client import HttpClient

LOG = logging.getLogger(__name__)

BASE = "https://www.thegazette.co.uk"
FEED_URL = f"{BASE}/all-notices/notice/data.json"
NOTICE_URL = f"{BASE}/notice/{{notice_id}}"

_MONTHS = {
    m.lower(): i
    for i, m in enumerate(
        [
            "January",
            "February",
            "March",
            "April",
            "May",
            "June",
            "July",
            "August",
            "September",
            "October",
            "November",
            "December",
        ],
        start=1,
    )
}
_ISSUE_RE = re.compile(r"/(London|Edinburgh|Belfast)/issue/(\d+)")


class FeedFilterError(RuntimeError):
    """The feed returned notices outside the requested notice code."""


@dataclass
class CompanyMention:
    seq: int
    company_name: str | None = None
    company_number: str | None = None
    nature_of_business: str | None = None
    registered_office: str | None = None
    principal_trading_address: str | None = None


@dataclass
class Notice:
    notice_id: str
    notice_code: str = NOTICE_CODE
    status: str | None = None
    published_date: dt.date | None = None
    updated_date: str | None = None
    appointment_date: dt.date | None = None
    court_name: str | None = None
    court_case: str | None = None
    edition: str | None = None
    issue_number: str | None = None
    administrators: list[dict] = field(default_factory=list)
    companies: list[CompanyMention] = field(default_factory=list)
    notice_text: str = ""
    notice_url: str = ""
    content_hash: str = ""

    @property
    def primary(self) -> CompanyMention:
        return self.companies[0] if self.companies else CompanyMention(seq=0)


def parse_uk_date(value: str | None) -> dt.date | None:
    """Parse the date spellings The Gazette uses ("5 February 2018", ISO, slashes)."""
    if not value:
        return None
    text = re.sub(r"\s+", " ", value).strip().strip(".")
    if not text:
        return None
    try:
        return dt.date.fromisoformat(text[:10])
    except ValueError:
        pass
    text = re.sub(r"(\d+)(st|nd|rd|th)\b", r"\1", text, flags=re.I)
    match = re.search(r"(\d{1,2}) ([A-Za-z]+),? (\d{4})", text)
    if match:
        month = _MONTHS.get(match.group(2).lower()[:3]) or _MONTHS.get(
            match.group(2).lower()
        )
        if month is None:
            for name, number in _MONTHS.items():
                if name.startswith(match.group(2).lower()[:3]):
                    month = number
                    break
        if month:
            try:
                return dt.date(int(match.group(3)), month, int(match.group(1)))
            except ValueError:
                return None
    match = re.search(r"(\d{1,2})[/-](\d{1,2})[/-](\d{4})", text)
    if match:
        try:
            return dt.date(int(match.group(3)), int(match.group(2)), int(match.group(1)))
        except ValueError:
            return None
    return None


def month_ranges(start: dt.date, end: dt.date) -> Iterator[tuple[dt.date, dt.date]]:
    """Yield (first, last) day pairs for each calendar month between two dates."""
    cursor = start.replace(day=1)
    while cursor <= end:
        if cursor.month == 12:
            next_month = cursor.replace(year=cursor.year + 1, month=1)
        else:
            next_month = cursor.replace(month=cursor.month + 1)
        last = next_month - dt.timedelta(days=1)
        yield max(cursor, start), min(last, end)
        cursor = next_month


def _entries(payload: dict) -> list[dict]:
    entry = payload.get("entry")
    if entry is None:
        return []
    return entry if isinstance(entry, list) else [entry]


def _field(entry: dict, key: str) -> str | None:
    value = entry.get(key)
    if isinstance(value, dict):
        value = value.get("#text")
    return value


def iter_feed(
    client: HttpClient,
    start: dt.date,
    end: dt.date,
    notice_codes: Iterable[str] = (NOTICE_CODE,),
    page_size: int = 100,
) -> Iterator[dict]:
    """Yield feed entries for a published-date range, one page at a time.

    The working query parameter is `noticetypes` (plural); `noticetype` is accepted
    by the server but silently ignored, so every page is checked against the
    requested codes rather than trusted.
    """
    codes = {str(code) for code in notice_codes}
    page = 1
    seen = 0
    while True:
        url = (
            f"{FEED_URL}?noticetypes={'+'.join(sorted(codes))}"
            f"&start-publish-date={start.isoformat()}"
            f"&end-publish-date={end.isoformat()}"
            f"&results-page-size={page_size}&results-page={page}&sort-by=oldest-date"
        )
        payload = client.get(url, accept="application/json").json()
        total = int(payload.get("f:total") or 0)
        entries = _entries(payload)
        if not entries:
            break
        for entry in entries:
            code = _field(entry, "f:notice-code")
            if code not in codes:
                raise FeedFilterError(
                    f"feed returned notice code {code!r} for a {sorted(codes)} query; "
                    "the notice-code filter may have changed"
                )
            yield {
                "notice_id": str(entry["id"]).rstrip("/").rsplit("/", 1)[-1],
                "notice_code": code,
                "status": _field(entry, "f:status"),
                "title": entry.get("title"),
                "published": _field(entry, "published"),
                "updated": _field(entry, "updated"),
                "feed_total": total,
            }
        seen += len(entries)
        if seen >= total:
            break
        page += 1


def feed_total(
    client: HttpClient,
    start: dt.date,
    end: dt.date,
    notice_codes: Iterable[str] = (NOTICE_CODE,),
) -> int:
    codes = "+".join(sorted(str(c) for c in notice_codes))
    url = (
        f"{FEED_URL}?noticetypes={codes}&start-publish-date={start.isoformat()}"
        f"&end-publish-date={end.isoformat()}&results-page-size=1"
    )
    payload = client.get(url, accept="application/json").json()
    return int(payload.get("f:total") or 0)


def parse_html(html_text: str | bytes):
    """Parse a Gazette page.

    Notice pages are served as XHTML with an `<?xml ... encoding="UTF-8"?>`
    declaration, which lxml refuses to read from a `str`, so the markup is always
    handed over as bytes with an explicit parser encoding.
    """
    if isinstance(html_text, str):
        html_text = html_text.encode("utf-8", "replace")
    return lxml_html.fromstring(html_text, parser=lxml_html.HTMLParser(encoding="utf-8"))


def _text(element) -> str:
    return re.sub(r"\s+", " ", element.text_content()).strip()


def _prop(scope, name: str) -> str | None:
    found = scope.xpath(f'.//*[@property="{name}"]')
    for node in found:
        value = _text(node)
        if value:
            return value
        content = node.get("content")
        if content:
            return re.sub(r"\s+", " ", content).strip()
    return None


def _address(scope, relation: str) -> str | None:
    for node in scope.xpath(f'.//*[@property="{relation}"]'):
        label = _prop(node, "vcard:label")
        if label:
            return label
        value = _text(node)
        if value:
            return re.sub(r"^[^:]{0,40}:\s*", "", value)
    return None


def _administrators(root) -> list[dict]:
    people = []
    for node in root.xpath('.//*[@property="insolvency:hasAdministrator"]'):
        name = _prop(node, "foaf:name")
        if not name:
            first = _prop(node, "foaf:firstName") or ""
            family = _prop(node, "foaf:familyName") or ""
            name = f"{first} {family}".strip()
        firm = None
        firms = node.xpath('.//*[@typeof="gazorg:ForProfitOrganisation"]')
        if firms:
            firm = _prop(firms[0], "gazorg:name") or _text(firms[0]) or None
        ip_number = None
        for ip_node in node.xpath('.//*[@property="person:hasIPnum"]'):
            ip_number = ip_node.get("content") or _text(ip_node) or None
            if ip_number:
                break
        if name or firm:
            people.append({"name": name or None, "ip_number": ip_number, "firm": firm})
    return people


def parse_notice(html_text: str, notice_id: str) -> Notice:
    """Extract company, address and appointment data from a notice page's RDFa."""
    document = parse_html(html_text)
    articles = document.xpath('//article[contains(@class, "notice")]')
    root = articles[0] if articles else document

    notice = Notice(
        notice_id=notice_id,
        notice_url=NOTICE_URL.format(notice_id=notice_id),
        notice_text=_text(root),
        content_hash=hashlib.sha256(
            _text(root).encode("utf-8", "replace")
        ).hexdigest(),
    )

    code_nodes = root.xpath('.//*[@data-gazettes-type]')
    if code_nodes:
        notice.notice_code = code_nodes[0].get("data-gazettes-type") or NOTICE_CODE

    notice.court_name = _prop(root, "court:courtName")
    notice.court_case = _prop(root, "court:caseCode")
    notice.appointment_date = parse_uk_date(_prop(root, "insolvency:dateOfAppointment"))
    notice.administrators = _administrators(root)

    for seq, node in enumerate(
        root.xpath('.//*[@data-gazettes="Company"]')
        or root.xpath('.//*[@typeof="gazorg:LimitedCompany"]'),
        start=1,
    ):
        number = _prop(node, "gazorg:companyNumber")
        if not number:
            resource = node.get("resource") or ""
            match = re.search(r"/company/([A-Z0-9]+)", resource)
            number = match.group(1) if match else None
        notice.companies.append(
            CompanyMention(
                seq=seq,
                company_name=_prop(node, "gazorg:name"),
                company_number=normalise_company_number(number),
                nature_of_business=_prop(node, "gazorg:natureOfBusiness"),
                registered_office=_address(node, "gazorg:hasRegisteredOffice"),
                principal_trading_address=_address(
                    node, "gazorg:hasPrincipalTradingAddress"
                ),
            )
        )

    match = _ISSUE_RE.search(html_text)
    if match:
        notice.edition, notice.issue_number = match.group(1), match.group(2)
    return notice


def normalise_company_number(number: str | None) -> str | None:
    """Companies House numbers are 8 characters, zero padded (SC/NI keep prefixes)."""
    if not number:
        return None
    value = re.sub(r"[^A-Za-z0-9]", "", number).upper()
    if not value:
        return None
    if value.isdigit():
        return value.zfill(8)
    prefix = re.match(r"^([A-Z]{2})(\d+)$", value)
    if prefix:
        return prefix.group(1) + prefix.group(2).zfill(6)
    return value


def fetch_notice(client: HttpClient, notice_id: str) -> Notice:
    response = client.get(NOTICE_URL.format(notice_id=notice_id))
    return parse_notice(response.text, notice_id)


def notice_to_json(notice: Notice) -> str:
    return json.dumps(
        {
            "administrators": notice.administrators,
            "companies": [vars(company) for company in notice.companies],
        },
        ensure_ascii=False,
    )
