"""Company-level enrichment: registered address, SIC codes and legal form.

Two sources are supported:

* The Companies House REST API, when `COMPANIES_HOUSE_API_KEY` is set. It returns
  structured data and is the authoritative source.
* The Gazette's own company profile page, which mirrors Companies House data and
  needs no API key. Used as the default fallback.
"""
from __future__ import annotations

import datetime as dt
import json
import logging
import re
from dataclasses import dataclass, field

from .config import Config
from .gazette import BASE, normalise_company_number, parse_html, parse_uk_date
from .http_client import CrawlPaused, HttpClient, RateLimiter

LOG = logging.getLogger(__name__)

CH_API = "https://api.company-information.service.gov.uk"
GAZETTE_COMPANY_URL = f"{BASE}/company/{{number}}"
SIC_LIST_URL = "https://resources.companieshouse.gov.uk/sic/"

# Companies House `type` codes mapped to the labels the Gazette profile pages use,
# so the legal-form filter behaves the same whichever source populated a row.
CH_TYPE_LABELS = {
    "ltd": "Private Limited Company",
    "plc": "Public Limited Company",
    "llp": "Limited Liability Partnership",
    "limited-partnership": "Limited Partnership",
    "private-unlimited": "Private Unlimited Company",
    "private-unlimited-nsc": "Private Unlimited Company",
    "old-public-company": "Old Public Company",
    "private-limited-guarant-nsc": "Private Limited by Guarantee without Share Capital",
    "private-limited-guarant-nsc-limited-exemption": (
        "Private Limited by Guarantee without Share Capital, use of 'Limited' exemption"
    ),
    "private-limited-shares-section-30-exemption": (
        "Private Limited Company, section 30 exemption"
    ),
    "oversea-company": "Overseas Company",
    "uk-establishment": "UK Establishment",
    "scottish-partnership": "Scottish Partnership",
    "charitable-incorporated-organisation": "Charitable Incorporated Organisation",
    "scottish-charitable-incorporated-organisation": (
        "Scottish Charitable Incorporated Organisation"
    ),
    "industrial-and-provident-society": "Industrial and Provident Society",
    "registered-society-non-jurisdictional": "Registered Society",
    "royal-charter": "Royal Charter Company",
    "investment-company-with-variable-capital": (
        "Investment Company with Variable Capital"
    ),
    "icvc-securities": "Investment Company with Variable Capital",
    "protected-cell-company": "Protected Cell Company",
    "assurance-company": "Assurance Company",
    "eeig": "European Economic Interest Grouping",
    "unregistered-company": "Unregistered Company",
    "northern-ireland": "Northern Ireland Company",
    "northern-ireland-other": "Northern Ireland Company (other)",
    "further-education-or-sixth-form-college-corporation": (
        "Further Education or Sixth Form College Corporation"
    ),
    "registered-overseas-entity": "Registered Overseas Entity",
}

# UK SIC 2007 sections, keyed by the division (first two digits of a SIC code).
SIC_SECTIONS: list[tuple[str, str, range]] = [
    ("A", "Agriculture, forestry and fishing", range(1, 4)),
    ("B", "Mining and quarrying", range(5, 10)),
    ("C", "Manufacturing", range(10, 34)),
    ("D", "Electricity, gas, steam and air conditioning supply", range(35, 36)),
    ("E", "Water supply, sewerage and waste management", range(36, 40)),
    ("F", "Construction", range(41, 44)),
    ("G", "Wholesale and retail trade; repair of motor vehicles", range(45, 48)),
    ("H", "Transportation and storage", range(49, 54)),
    ("I", "Accommodation and food service activities", range(55, 57)),
    ("J", "Information and communication", range(58, 64)),
    ("K", "Financial and insurance activities", range(64, 67)),
    ("L", "Real estate activities", range(68, 69)),
    ("M", "Professional, scientific and technical activities", range(69, 76)),
    ("N", "Administrative and support service activities", range(77, 83)),
    ("O", "Public administration and defence", range(84, 85)),
    ("P", "Education", range(85, 86)),
    ("Q", "Human health and social work activities", range(86, 89)),
    ("R", "Arts, entertainment and recreation", range(90, 94)),
    ("S", "Other service activities", range(94, 97)),
    ("T", "Activities of households as employers", range(97, 99)),
    ("U", "Activities of extraterritorial organisations", range(99, 100)),
]


def sic_section(code: str | None) -> tuple[str | None, str | None]:
    """Map a SIC code to its UK SIC 2007 section letter and name."""
    if not code:
        return None, None
    digits = re.sub(r"\D", "", str(code))
    if len(digits) < 2:
        return None, None
    division = int(digits[:2])
    if digits.startswith("999"):  # 99999 dormant / non-trading placeholder codes
        return "U", "Activities of extraterritorial organisations"
    for letter, name, divisions in SIC_SECTIONS:
        if division in divisions:
            return letter, name
    return None, None


@dataclass
class CompanyProfile:
    company_number: str
    company_name: str | None = None
    company_type: str | None = None
    company_status: str | None = None
    incorporation_date: dt.date | None = None
    registered_address: str | None = None
    registered_locality: str | None = None
    registered_postcode: str | None = None
    sic_codes: list[tuple[str, str | None]] = field(default_factory=list)
    source: str = ""
    raw: dict = field(default_factory=dict)


class CompaniesHouseClient:
    """Minimal read-only Companies House API client (600 requests / 5 minutes)."""

    def __init__(self, config: Config) -> None:
        if not config.companies_house_api_key:
            raise ValueError("Companies House API key is not configured")
        self.key = config.companies_house_api_key
        self.client = HttpClient(config, limiter=RateLimiter(config.companies_house_interval))

    def fetch(self, company_number: str) -> CompanyProfile | None:
        number = normalise_company_number(company_number)
        if not number:
            return None
        try:
            response = self.client.get(
                f"{CH_API}/company/{number}",
                max_retries=2,
                accept="application/json",
                auth=(self.key, ""),
            )
        except CrawlPaused:
            raise
        except Exception as exc:  # 404 for dissolved/unknown numbers is normal
            LOG.warning("Companies House lookup failed for %s: %s", number, exc)
            return None
        payload = response.json()
        address = payload.get("registered_office_address") or {}
        parts = [
            address.get("care_of"),
            address.get("po_box"),
            address.get("premises"),
            address.get("address_line_1"),
            address.get("address_line_2"),
            address.get("locality"),
            address.get("region"),
            address.get("postal_code"),
            address.get("country"),
        ]
        type_code = payload.get("type")
        return CompanyProfile(
            company_number=number,
            company_name=payload.get("company_name"),
            company_type=CH_TYPE_LABELS.get(
                type_code, (type_code or "").replace("-", " ").title() or None
            ),
            company_status=payload.get("company_status"),
            incorporation_date=parse_uk_date(payload.get("date_of_creation")),
            registered_address=", ".join(p for p in parts if p) or None,
            registered_locality=address.get("locality"),
            registered_postcode=address.get("postal_code"),
            sic_codes=[(str(code), None) for code in payload.get("sic_codes") or []],
            source="companies-house-api",
            raw=payload,
        )


def parse_gazette_company_page(html_text: str, company_number: str) -> CompanyProfile:
    """Read the `About the Company` definition list from a Gazette company page."""
    document = parse_html(html_text)
    profile = CompanyProfile(
        company_number=normalise_company_number(company_number) or company_number,
        source="gazette-company-profile",
    )

    headings = document.xpath('//h1')
    if headings:
        name = re.sub(r"\s+", " ", headings[0].text_content()).strip()
        profile.company_name = name or None

    for item in document.xpath('//dl[contains(@class, "company-profile")]//dt'):
        label = re.sub(r"\s+", " ", item.text_content()).strip().rstrip(":").lower()
        values = item.xpath('./following-sibling::dd[1]')
        if not values:
            continue
        value_node = values[0]
        bullets = [
            re.sub(r"\s+", " ", li.text_content()).strip()
            for li in value_node.xpath('.//li')
        ]
        text = re.sub(r"\s+", " ", value_node.text_content()).strip()

        if label.startswith("registered address"):
            text = re.sub(r"\(\s*Check for latest address.*?\)", "", text, flags=re.S)
            profile.registered_address = re.sub(r"\s+", " ", text).strip(" ,") or None
        elif label.startswith("nature of business"):
            for bullet in bullets or [text]:
                match = re.match(r"^(\d{4,5})\s*[-–]\s*(.*)$", bullet)
                if match:
                    profile.sic_codes.append(
                        (match.group(1), match.group(2).strip() or None)
                    )
                elif re.match(r"^\d{4,5}$", bullet):
                    profile.sic_codes.append((bullet, None))
        elif label.startswith("company type"):
            profile.company_type = text or None
        elif label.startswith("company status"):
            profile.company_status = text or None
        elif label.startswith("incorporated on"):
            profile.incorporation_date = parse_uk_date(text)

    if profile.registered_address:
        postcode = re.search(
            r"\b([A-Z]{1,2}\d[A-Z\d]?\s*\d[A-Z]{2})\b", profile.registered_address.upper()
        )
        profile.registered_postcode = postcode.group(1) if postcode else None
    return profile


class GazetteCompanyClient:
    # Profile pages for some older companies answer with a persistent HTTP 500, so
    # the retry budget is kept small instead of spending the default backoff ladder.
    MAX_RETRIES = 2

    def __init__(self, client: HttpClient) -> None:
        self.client = client
        self.last_error: str | None = None

    def fetch(self, company_number: str) -> CompanyProfile | None:
        self.last_error = None
        number = normalise_company_number(company_number)
        if not number:
            self.last_error = "unusable company number"
            return None
        try:
            response = self.client.get(
                GAZETTE_COMPANY_URL.format(number=number), max_retries=self.MAX_RETRIES
            )
        except CrawlPaused:
            raise
        except Exception as exc:
            self.last_error = str(exc)
            LOG.warning("Gazette company page failed for %s: %s", number, exc)
            return None
        return parse_gazette_company_page(response.text, number)


class CompanyEnricher:
    """Picks the best available source for company details."""

    def __init__(self, config: Config, gazette_client: HttpClient) -> None:
        self.config = config
        self.gazette = GazetteCompanyClient(gazette_client)
        self.last_error: str | None = None
        self.companies_house: CompaniesHouseClient | None = None
        if config.companies_house_api_key:
            try:
                self.companies_house = CompaniesHouseClient(config)
            except ValueError:
                self.companies_house = None

    @property
    def source_name(self) -> str:
        return "companies-house-api" if self.companies_house else "gazette-company-profile"

    def fetch(self, company_number: str) -> CompanyProfile | None:
        self.last_error = None
        if self.companies_house:
            profile = self.companies_house.fetch(company_number)
            if profile and (profile.sic_codes or profile.registered_address):
                return profile
        profile = self.gazette.fetch(company_number)
        if profile is None:
            self.last_error = self.gazette.last_error or "company profile unavailable"
        return profile


def parse_sic_reference(html_text: str) -> list[tuple[str, str]]:
    """Extract (code, description) pairs from the Companies House SIC code list."""
    document = parse_html(html_text)
    rows: list[tuple[str, str]] = []
    for row in document.xpath('//tr'):
        cells = [
            re.sub(r"\s+", " ", cell.text_content()).strip()
            for cell in row.xpath('./td')
        ]
        if len(cells) >= 2 and re.fullmatch(r"\d{4,5}", cells[0]) and cells[1]:
            rows.append((cells[0], cells[1]))
    if not rows:
        for match in re.finditer(r"\b(\d{5})\s*[-–]\s*([^<\n]{3,160})", html_text):
            rows.append((match.group(1), match.group(2).strip()))
    unique: dict[str, str] = {}
    for code, description in rows:
        unique.setdefault(code, description)
    return sorted(unique.items())


def fetch_sic_reference(client: HttpClient) -> list[tuple[str, str]]:
    response = client.get(SIC_LIST_URL)
    return parse_sic_reference(response.text)


def profile_to_json(profile: CompanyProfile) -> str:
    return json.dumps(profile.raw, ensure_ascii=False) if profile.raw else "{}"
