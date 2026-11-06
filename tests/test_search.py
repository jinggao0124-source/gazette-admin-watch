import csv
import datetime as dt
import io

from gazette_admin import db
from gazette_admin.search import (  # noqa: F401
    EXPORT_COLUMNS,
    SearchFilters,
    count,
    facets,
    notice_detail,
    search,
    to_csv,
)
from tests.conftest import make_notice  # noqa: F401


def names(rows):
    return sorted(row["company_name"] for row in rows)


def test_search_by_year_uses_administration_date(seeded):
    rows = search(seeded, SearchFilters(year=2024, date_basis="appointment"))
    assert names(rows) == ["ALPHA LIMITED", "GAMMA LLP"]
    assert count(seeded, SearchFilters(year=2024, date_basis="appointment")) == 2


def test_search_by_year_and_month(seeded):
    rows = search(seeded, SearchFilters(year=2024, month=3))
    assert names(rows) == ["ALPHA LIMITED"]
    assert search(seeded, SearchFilters(year=2024, month=7)) == []


def test_publication_basis_differs_from_appointment_basis(seeded):
    # Notice 2 was appointed in October 2023 but published in November 2023.
    appointment = search(seeded, SearchFilters(year=2023, month=10, date_basis="appointment"))
    publication = search(seeded, SearchFilters(year=2023, month=10, date_basis="publication"))
    assert names(appointment) == ["BETA CONSTRUCTION LIMITED"]
    assert publication == []
    publication = search(seeded, SearchFilters(year=2023, month=11, date_basis="publication"))
    assert names(publication) == ["BETA CONSTRUCTION LIMITED"]


def test_notice_without_appointment_date_falls_back_to_publication(seeded):
    rows = search(seeded, SearchFilters(year=2024, month=1, date_basis="appointment"))
    assert names(rows) == ["GAMMA LLP"]
    assert rows[0]["appointment_date"] is None
    assert rows[0]["effective_date"] == "2024-01-09"


def test_filter_by_sic_section_and_code(seeded):
    assert names(search(seeded, SearchFilters(sic_section="F"))) == [
        "BETA CONSTRUCTION LIMITED"
    ]
    assert names(search(seeded, SearchFilters(sic_code="56102"))) == ["ALPHA LIMITED"]
    assert search(seeded, SearchFilters(sic_code="99999")) == []


def test_filter_by_legal_form(seeded):
    assert names(search(seeded, SearchFilters(company_type="Limited Liability Partnership"))) == [
        "GAMMA LLP"
    ]
    assert len(search(seeded, SearchFilters(company_type="Private Limited Company"))) == 2


def test_unknown_legal_form_matches_unenriched_companies(conn):
    db.upsert_notice(conn, make_notice("50", company_number="09999999", company_name="DELTA LTD"))
    conn.commit()
    rows = search(conn, SearchFilters(company_type="unknown"))
    assert names(rows) == ["DELTA LTD"]


def test_text_search_covers_name_description_number_and_sic_description(seeded):
    assert names(search(seeded, SearchFilters(q="cafe"))) == ["ALPHA LIMITED"]
    assert names(search(seeded, SearchFilters(q="House building"))) == [
        "BETA CONSTRUCTION LIMITED"
    ]
    assert names(search(seeded, SearchFilters(q="07654321"))) == [
        "BETA CONSTRUCTION LIMITED"
    ]
    assert names(search(seeded, SearchFilters(q="Solicitors"))) == ["GAMMA LLP"]


def test_postcode_filter(seeded):
    assert names(search(seeded, SearchFilters(postcode="M1"))) == [
        "BETA CONSTRUCTION LIMITED"
    ]
    assert names(search(seeded, SearchFilters(postcode="ec1a"))) == ["GAMMA LLP"]


def test_date_range_filter(seeded):
    rows = search(
        seeded, SearchFilters(date_from="2024-01-01", date_to="2024-02-01")
    )
    assert names(rows) == ["GAMMA LLP"]


def test_sorting_and_pagination(seeded):
    ascending = search(seeded, SearchFilters(sort="date_asc"))
    assert [row["company_name"] for row in ascending][0] == "BETA CONSTRUCTION LIMITED"
    page_one = search(seeded, SearchFilters(sort="name_asc", limit=2, offset=0))
    page_two = search(seeded, SearchFilters(sort="name_asc", limit=2, offset=2))
    assert len(page_one) == 2 and len(page_two) == 1
    assert not set(names(page_one)) & set(names(page_two))


def test_filters_are_normalised():
    filters = SearchFilters(date_basis="nonsense", sort="bogus", month=99, limit=250).normalised()
    assert (filters.date_basis, filters.sort, filters.month, filters.limit) == (
        "appointment",
        "date_desc",
        None,
        250,
    )


def test_facets_list_years_types_and_sections(seeded):
    data = facets(seeded)
    assert data["years"] == ["2024", "2023"]
    assert {entry["value"] for entry in data["company_types"]} == {
        "Private Limited Company",
        "Limited Liability Partnership",
    }
    assert {entry["value"] for entry in data["sic_sections"]} == {"I", "F", "M"}
    assert len(data["months"]) == 12


def test_csv_export_has_every_requested_field(seeded):
    rows = search(seeded, SearchFilters(year=2024, month=3))
    output = to_csv(rows)
    parsed = list(csv.DictReader(io.StringIO(output)))
    assert list(parsed[0]) == EXPORT_COLUMNS
    record = parsed[0]
    assert record["company_name"] == "ALPHA LIMITED"
    assert record["company_number"] == "01234567"
    assert record["administration_date"] == "2024-03-18"
    assert record["publication_date"] == "2024-03-20"
    assert record["nature_of_business"] == "Bakery and cafe"
    assert record["sic_codes"] == "56102 - Unlicensed restaurants and cafes"
    assert record["company_type"] == "Private Limited Company"
    assert record["current_registered_address"] == "1 High St, Leeds, LS1 1AA"
    assert record["registered_office_on_notice"] == "1 High St, Leeds, LS1 1AA"
    assert record["administrators"] == "Jo Smith (Smith LLP)"
    assert record["notice_url"].endswith("/notice/1")


def test_notice_detail_returns_companies(seeded):
    detail = notice_detail(seeded, "1")
    assert detail["notice"]["notice_id"] == "1"
    assert detail["companies"][0]["company_name"] == "ALPHA LIMITED"
    assert notice_detail(seeded, "missing") is None


def test_export_is_not_silently_capped_at_the_page_size(conn):
    from gazette_admin.search import MAX_LIMIT

    for index in range(1200):
        db.upsert_notice(
            conn,
            make_notice(
                f"bulk-{index}",
                company_name=f"BULK {index} LIMITED",
                company_number=f"{index:08d}",
            ),
        )
    conn.commit()

    rows = search(conn, SearchFilters(limit=MAX_LIMIT))
    assert len(rows) == 1200
    assert len(list(csv.DictReader(io.StringIO(to_csv(rows))))) == 1200
    # A hostile limit is still bounded.
    assert SearchFilters(limit=10**9).normalised().limit == MAX_LIMIT
