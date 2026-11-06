import csv
import io

import pytest

from gazette_admin.web import create_app


@pytest.fixture()
def client(seeded, tmp_path):
    # Reuse the seeded in-memory dataset by copying it into a file the app can open.
    import sqlite3

    path = tmp_path / "test.sqlite3"
    target = sqlite3.connect(path)
    seeded.backup(target)
    target.close()
    app = create_app(path)
    app.config.update(TESTING=True)
    return app.test_client()


def test_index_lists_every_record(client):
    response = client.get("/")
    body = response.get_data(as_text=True)
    assert response.status_code == 200
    assert "<strong>3</strong>" in body and "matching company records" in body
    assert "ALPHA LIMITED" in body and "GAMMA LLP" in body
    assert "56102 - Unlicensed restaurants and cafes" in body


def test_index_applies_year_month_and_industry_filters(client):
    body = client.get("/?year=2024&month=3").get_data(as_text=True)
    assert "<strong>1</strong>" in body
    assert "ALPHA LIMITED" in body and "BETA CONSTRUCTION" not in body

    body = client.get("/?sic_section=F").get_data(as_text=True)
    assert "BETA CONSTRUCTION LIMITED" in body and "ALPHA LIMITED" not in body

    body = client.get("/?company_type=Limited+Liability+Partnership").get_data(as_text=True)
    assert "GAMMA LLP" in body and "ALPHA LIMITED" not in body


def test_filter_dropdowns_are_populated(client):
    body = client.get("/").get_data(as_text=True)
    assert "Administration date" in body and "Publication date" in body
    assert ">2024<" in body and ">2023<" in body
    assert "F — Construction" in body
    assert "Private Limited Company (2)" in body


def test_pagination_links_do_not_duplicate_offset(client):
    body = client.get("/?limit=2&sort=name_asc").get_data(as_text=True)
    assert "offset=2" in body
    assert body.count("offset=") == 1
    page_two = client.get("/?limit=2&sort=name_asc&offset=2").get_data(as_text=True)
    assert "GAMMA LLP" in page_two


def test_csv_export_respects_filters(client):
    response = client.get("/export.csv?year=2023")
    assert response.status_code == 200
    assert "attachment" in response.headers["Content-Disposition"]
    assert response.data.startswith(b"\xef\xbb\xbf")
    rows = list(csv.DictReader(io.StringIO(response.data.decode("utf-8-sig"))))
    assert len(rows) == 1
    assert rows[0]["company_name"] == "BETA CONSTRUCTION LIMITED"
    assert rows[0]["sic_codes"] == "41201 - Construction of commercial buildings"
    assert rows[0]["current_registered_address"] == "9 Builder Rd, Manchester, M1 2AB"


def test_export_tolerates_a_bad_max_rows_value(client):
    response = client.get("/export.csv?max_rows=lots")
    assert response.status_code == 200
    assert len(list(csv.DictReader(io.StringIO(response.data.decode("utf-8-sig"))))) == 3


def test_api_search_returns_json(client):
    payload = client.get("/api/search?q=cafe").get_json()
    assert payload["total"] == 1
    record = payload["results"][0]
    assert record["company_name"] == "ALPHA LIMITED"
    assert record["administration_date"] == "2024-03-18"
    assert record["sic_codes"].startswith("56102")
    assert record["company_type"] == "Private Limited Company"


def test_notice_detail_and_missing_notice(client):
    body = client.get("/notice/1").get_data(as_text=True)
    assert "ALPHA LIMITED" in body
    assert "1 High St, Leeds, LS1 1AA" in body
    assert client.get("/notice/nope").status_code == 404


def test_status_page_shows_coverage(client):
    body = client.get("/status").get_data(as_text=True)
    assert "notices" in body and "missing appointment date" in body


def test_incomplete_history_warning_is_visible(client):
    assert "Historical download is incomplete" in client.get("/").get_data(as_text=True)
    assert "Historical download is incomplete" in client.get("/status").get_data(as_text=True)
