import datetime as dt

from gazette_admin import db
from gazette_admin.companies import CompanyProfile
from gazette_admin.gazette import CompanyMention
from tests.conftest import make_notice


def test_upsert_notice_reports_new_updated_and_unchanged(conn):
    notice = make_notice("10")
    assert db.upsert_notice(conn, notice) == "new"
    assert db.upsert_notice(conn, notice) == "unchanged"
    notice.content_hash = "changed"
    notice.companies[0].nature_of_business = "Bakery only"
    assert db.upsert_notice(conn, notice) == "updated"
    row = conn.execute("SELECT * FROM notice_companies WHERE notice_id='10'").fetchone()
    assert row["nature_of_business"] == "Bakery only"
    assert conn.execute("SELECT COUNT(*) FROM notice_companies").fetchone()[0] == 1


def test_upsert_notice_preserves_first_seen(conn):
    notice = make_notice("11")
    db.upsert_notice(conn, notice)
    first_seen = conn.execute(
        "SELECT first_seen_at FROM notices WHERE notice_id='11'"
    ).fetchone()[0]
    notice.content_hash = "new-hash"
    db.upsert_notice(conn, notice)
    row = conn.execute(
        "SELECT first_seen_at, last_seen_at FROM notices WHERE notice_id='11'"
    ).fetchone()
    assert row["first_seen_at"] == first_seen
    assert row["last_seen_at"] >= first_seen


def test_upsert_notice_stores_date_parts_for_both_bases(conn):
    db.upsert_notice(conn, make_notice("12"))
    row = conn.execute("SELECT * FROM notices WHERE notice_id='12'").fetchone()
    assert (row["appointment_year"], row["appointment_month"]) == (2024, 3)
    assert (row["published_year"], row["published_month"]) == (2024, 3)


def test_removed_company_mentions_are_replaced_not_duplicated(conn):
    notice = make_notice("13")
    notice.companies.append(
        CompanyMention(seq=2, company_name="SECOND LTD", company_number="00000002")
    )
    db.upsert_notice(conn, notice)
    assert conn.execute("SELECT COUNT(*) FROM notice_companies").fetchone()[0] == 2
    notice.companies.pop()
    notice.content_hash = "shrunk"
    db.upsert_notice(conn, notice)
    rows = conn.execute("SELECT company_name FROM notice_companies").fetchall()
    assert [row["company_name"] for row in rows] == ["ALPHA LIMITED"]


def test_sic_reference_backfills_missing_descriptions(conn):
    db.upsert_notice(conn, make_notice("14"))
    db.upsert_company(
        conn,
        CompanyProfile(
            company_number="01234567",
            company_type="Private Limited Company",
            registered_address="1 High St",
            sic_codes=[("41201", None)],
        ),
    )
    assert conn.execute(
        "SELECT sic_description FROM company_sic WHERE sic_code='41201'"
    ).fetchone()[0] is None

    db.store_sic_reference(conn, [("41201", "Construction of commercial buildings")])
    row = conn.execute(
        "SELECT sic_description, sic_section FROM company_sic WHERE sic_code='41201'"
    ).fetchone()
    assert row["sic_description"] == "Construction of commercial buildings"
    assert row["sic_section"] == "F"


def test_companies_needing_enrichment_tracks_gaps(conn):
    db.upsert_notice(conn, make_notice("15", company_number="01234567"))
    db.upsert_notice(conn, make_notice("16", company_number="07654321"))
    assert db.companies_needing_enrichment(conn) == ["01234567", "07654321"]

    db.upsert_company(
        conn,
        CompanyProfile(company_number="01234567", registered_address="1 High St"),
    )
    assert db.companies_needing_enrichment(conn) == ["07654321"]
    assert db.companies_needing_enrichment(conn, limit=1) == ["07654321"]

    future = dt.datetime.now(dt.timezone.utc).isoformat()
    assert "01234567" in db.companies_needing_enrichment(conn, refresh_before=future)


def test_state_and_run_log(conn):
    db.set_state(conn, "last_update_through", "2024-03-20")
    assert db.get_state(conn, "last_update_through") == "2024-03-20"
    assert db.get_state(conn, "missing", "fallback") == "fallback"

    run_id = db.start_run(conn, "update", dt.date(2024, 3, 1), dt.date(2024, 3, 20))
    db.finish_run(conn, run_id, "completed", notices_seen=5, notices_new=2, requests=7)
    run = db.recent_runs(conn, 1)[0]
    assert (run["status"], run["notices_seen"], run["notices_new"], run["requests"]) == (
        "completed",
        5,
        2,
        7,
    )


def test_stats_summarise_coverage(seeded):
    data = db.stats(seeded)
    assert data["notices"] == 3
    assert data["company_rows"] == 3
    assert data["distinct_companies"] == 3
    assert data["companies_enriched"] == 3
    assert data["missing_appointment_date"] == 1
    assert data["earliest_published"] == "2023-11-02"
