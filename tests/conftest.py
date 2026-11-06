import datetime as dt
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from gazette_admin import db  # noqa: E402
from gazette_admin.companies import CompanyProfile  # noqa: E402
from gazette_admin.gazette import CompanyMention, Notice  # noqa: E402


def make_notice(
    notice_id="1",
    published=dt.date(2024, 3, 20),
    appointment=dt.date(2024, 3, 18),
    company_name="ALPHA LIMITED",
    company_number="01234567",
    nature="Bakery and cafe",
    registered_office="1 High St, Leeds, LS1 1AA",
):
    return Notice(
        notice_id=notice_id,
        published_date=published,
        appointment_date=appointment,
        court_name="High Court",
        court_case="CR-2024-001",
        administrators=[{"name": "Jo Smith", "ip_number": "123", "firm": "Smith LLP"}],
        companies=[
            CompanyMention(
                seq=1,
                company_name=company_name,
                company_number=company_number,
                nature_of_business=nature,
                registered_office=registered_office,
                principal_trading_address="Unit 4, Leeds",
            )
        ],
        notice_text=f"{company_name} administration notice",
        notice_url=f"https://www.thegazette.co.uk/notice/{notice_id}",
        content_hash=f"hash-{notice_id}",
        updated_date="2024-03-21T09:00:00Z",
    )


@pytest.fixture()
def conn():
    connection = db.connect(":memory:")
    db.init_db(connection)
    yield connection
    connection.close()


@pytest.fixture()
def seeded(conn):
    """A small dataset covering two years, two industries and two legal forms."""
    db.upsert_notice(conn, make_notice("1"))
    db.upsert_notice(
        conn,
        make_notice(
            "2",
            published=dt.date(2023, 11, 2),
            appointment=dt.date(2023, 10, 30),
            company_name="BETA CONSTRUCTION LIMITED",
            company_number="07654321",
            nature="House building",
            registered_office="9 Builder Rd, Manchester, M1 2AB",
        ),
    )
    undated = make_notice(
        "3",
        published=dt.date(2024, 1, 9),
        appointment=None,
        company_name="GAMMA LLP",
        company_number="OC333333",
        nature="Legal services",
    )
    db.upsert_notice(conn, undated)

    db.upsert_company(
        conn,
        CompanyProfile(
            company_number="01234567",
            company_name="ALPHA LIMITED",
            company_type="Private Limited Company",
            incorporation_date=dt.date(2010, 5, 1),
            registered_address="1 High St, Leeds, LS1 1AA",
            registered_postcode="LS1 1AA",
            sic_codes=[("56102", "Unlicensed restaurants and cafes")],
            source="gazette-company-profile",
        ),
    )
    db.upsert_company(
        conn,
        CompanyProfile(
            company_number="07654321",
            company_name="BETA CONSTRUCTION LIMITED",
            company_type="Private Limited Company",
            registered_address="9 Builder Rd, Manchester, M1 2AB",
            registered_postcode="M1 2AB",
            sic_codes=[("41201", "Construction of commercial buildings")],
            source="companies-house-api",
        ),
    )
    db.upsert_company(
        conn,
        CompanyProfile(
            company_number="OC333333",
            company_name="GAMMA LLP",
            company_type="Limited Liability Partnership",
            registered_address="3 Law Ct, London, EC1A 1BB",
            registered_postcode="EC1A 1BB",
            sic_codes=[("69102", "Solicitors")],
            source="gazette-company-profile",
        ),
    )
    conn.commit()
    return conn
