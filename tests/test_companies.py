import datetime as dt
from pathlib import Path


import pytest

from gazette_admin.companies import (
    CH_TYPE_LABELS,
    parse_gazette_company_page,
    parse_sic_reference,
    sic_section,
)

FIXTURES = Path(__file__).parent / "fixtures"


def test_parse_gazette_company_page_reads_address_sic_and_legal_form():
    html = (FIXTURES / "company_05426676.html").read_text(encoding="utf-8")
    profile = parse_gazette_company_page(html, "05426676")

    assert profile.company_number == "05426676"
    assert profile.company_type == "Private Limited Company"
    assert profile.incorporation_date == dt.date(2005, 4, 18)
    assert "TEMPLE STREET, LIVERPOOL" in profile.registered_address
    assert "Check for latest address" not in profile.registered_address
    assert profile.registered_postcode == "L2 5RH"
    codes = dict(profile.sic_codes)
    assert set(codes) == {"26511", "32500"}
    assert codes["32500"] == "Manufacture of medical and dental instruments and supplies"
    assert profile.source == "gazette-company-profile"


def test_parse_gazette_company_page_without_sic_list():
    html = """
    <html><body><h1>EXAMPLE LTD</h1>
    <dl class="company-profile">
      <div><dt>Registered address:</dt><dd>1 Example Way, Bristol, BS1 2AA</dd></div>
      <div><dt>Company type:</dt><dd>Limited Liability Partnership</dd></div>
    </dl></body></html>
    """
    profile = parse_gazette_company_page(html, "OC123456")
    assert profile.company_name == "EXAMPLE LTD"
    assert profile.company_type == "Limited Liability Partnership"
    assert profile.sic_codes == []
    assert profile.registered_postcode == "BS1 2AA"


@pytest.mark.parametrize(
    "code,letter",
    [
        ("01110", "A"),
        ("26511", "C"),
        ("41201", "F"),
        ("47110", "G"),
        ("56101", "I"),
        ("62012", "J"),
        ("68100", "L"),
        ("70229", "M"),
        ("85200", "P"),
        ("86101", "Q"),
        ("93110", "R"),
        ("99999", "U"),
        (None, None),
    ],
)
def test_sic_section_mapping(code, letter):
    assert sic_section(code)[0] == letter


def test_sic_section_names_are_present():
    letter, name = sic_section("41201")
    assert (letter, name) == ("F", "Construction")


def test_parse_sic_reference_table():
    html = """
    <table><tbody>
      <tr><th>SIC Code</th><th>Description</th></tr>
      <tr><td>01110</td><td>Growing of cereals</td></tr>
      <tr><td>26511</td><td>Manufacture of electronic measuring equipment</td></tr>
      <tr><td>notacode</td><td>ignored</td></tr>
    </tbody></table>
    """
    rows = parse_sic_reference(html)
    assert rows == [
        ("01110", "Growing of cereals"),
        ("26511", "Manufacture of electronic measuring equipment"),
    ]


def test_companies_house_type_labels_align_with_gazette_labels():
    assert CH_TYPE_LABELS["ltd"] == "Private Limited Company"
    assert CH_TYPE_LABELS["llp"] == "Limited Liability Partnership"


class FakeCHResponse:
    def __init__(self, payload):
        self._payload = payload

    def json(self):
        return self._payload


class FakeCHClient:
    """Stands in for HttpClient with a realistic Companies House company profile."""

    PAYLOAD = {
        "company_name": "ARQUER DIAGNOSTICS LIMITED",
        "company_number": "05426676",
        "type": "ltd",
        "company_status": "dissolved",
        "date_of_creation": "2005-04-18",
        "sic_codes": ["26511", "32500"],
        "registered_office_address": {
            "care_of": "C/O BDO LLP",
            "address_line_1": "5 Temple Square",
            "address_line_2": "Temple Street",
            "locality": "Liverpool",
            "postal_code": "L2 5RH",
            "country": "England",
        },
    }

    def __init__(self):
        self.calls = []

    def get(self, url, accept="text/html", auth=None, max_retries=None):
        self.calls.append((url, auth, max_retries))
        return FakeCHResponse(self.PAYLOAD)


def test_companies_house_profile_is_mapped_to_our_fields():
    from gazette_admin.companies import CompaniesHouseClient
    from gazette_admin.config import Config

    client = CompaniesHouseClient(Config(contact="ops@example.org", companies_house_api_key="key"))
    client.client = FakeCHClient()
    profile = client.fetch("5426676")

    assert profile.company_number == "05426676"
    assert profile.company_name == "ARQUER DIAGNOSTICS LIMITED"
    assert profile.company_type == "Private Limited Company"  # from CH code "ltd"
    assert profile.company_status == "dissolved"
    assert profile.incorporation_date == dt.date(2005, 4, 18)
    assert profile.registered_address == (
        "C/O BDO LLP, 5 Temple Square, Temple Street, Liverpool, L2 5RH, England"
    )
    assert profile.registered_postcode == "L2 5RH"
    assert [code for code, _ in profile.sic_codes] == ["26511", "32500"]
    assert profile.source == "companies-house-api"

    url, auth, max_retries = client.client.calls[0]
    assert url.endswith("/company/05426676")
    assert auth == ("key", "")
    assert max_retries == 2


def test_enricher_prefers_companies_house_then_falls_back(monkeypatch):
    from gazette_admin.companies import CompanyEnricher
    from gazette_admin.config import Config
    from gazette_admin.http_client import HttpClient

    config = Config(contact="ops@example.org", companies_house_api_key="key")
    enricher = CompanyEnricher(config, HttpClient(config))
    enricher.companies_house.client = FakeCHClient()
    assert enricher.source_name == "companies-house-api"
    assert enricher.fetch("05426676").source == "companies-house-api"

    # When Companies House returns nothing usable, the Gazette profile is used.
    enricher.companies_house.fetch = lambda number: None
    enricher.gazette.fetch = lambda number: None
    assert enricher.fetch("05426676") is None
    assert enricher.last_error
