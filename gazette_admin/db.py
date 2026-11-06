"""SQLite storage for administration notices and company details."""
from __future__ import annotations

import datetime as dt
import json
import sqlite3
from pathlib import Path

from .companies import CompanyProfile, profile_to_json, sic_section
from .gazette import Notice

SCHEMA = """
PRAGMA journal_mode=WAL;

CREATE TABLE IF NOT EXISTS notices (
    notice_id          TEXT PRIMARY KEY,
    notice_code        TEXT NOT NULL,
    status             TEXT,
    published_date     TEXT,
    published_year     INTEGER,
    published_month    INTEGER,
    appointment_date   TEXT,
    appointment_year   INTEGER,
    appointment_month  INTEGER,
    court_name         TEXT,
    court_case         TEXT,
    edition            TEXT,
    issue_number       TEXT,
    administrators_json TEXT,
    notice_text        TEXT,
    notice_url         TEXT,
    updated_date       TEXT,
    content_hash       TEXT,
    first_seen_at      TEXT,
    last_seen_at       TEXT
);

CREATE TABLE IF NOT EXISTS notice_companies (
    notice_id                 TEXT NOT NULL,
    seq                       INTEGER NOT NULL,
    company_name              TEXT,
    company_number            TEXT,
    nature_of_business        TEXT,
    registered_office         TEXT,
    principal_trading_address TEXT,
    PRIMARY KEY (notice_id, seq),
    FOREIGN KEY (notice_id) REFERENCES notices(notice_id) ON DELETE CASCADE
);

CREATE TABLE IF NOT EXISTS companies (
    company_number      TEXT PRIMARY KEY,
    company_name        TEXT,
    company_type        TEXT,
    company_status      TEXT,
    incorporation_date  TEXT,
    registered_address  TEXT,
    registered_locality TEXT,
    registered_postcode TEXT,
    source              TEXT,
    fetched_at          TEXT,
    raw_json            TEXT,
    attempts            INTEGER DEFAULT 0,
    last_attempt_at     TEXT,
    last_error          TEXT
);

CREATE TABLE IF NOT EXISTS company_sic (
    company_number   TEXT NOT NULL,
    sic_code         TEXT NOT NULL,
    sic_description  TEXT,
    sic_section      TEXT,
    sic_section_name TEXT,
    PRIMARY KEY (company_number, sic_code)
);

CREATE TABLE IF NOT EXISTS sic_reference (
    sic_code     TEXT PRIMARY KEY,
    description  TEXT,
    section      TEXT,
    section_name TEXT
);

CREATE TABLE IF NOT EXISTS sync_runs (
    id                 INTEGER PRIMARY KEY AUTOINCREMENT,
    kind               TEXT,
    started_at         TEXT,
    finished_at        TEXT,
    from_date          TEXT,
    to_date            TEXT,
    notices_seen       INTEGER DEFAULT 0,
    notices_new        INTEGER DEFAULT 0,
    notices_updated    INTEGER DEFAULT 0,
    companies_enriched INTEGER DEFAULT 0,
    requests           INTEGER DEFAULT 0,
    status             TEXT,
    message            TEXT
);

CREATE TABLE IF NOT EXISTS sync_state (
    key   TEXT PRIMARY KEY,
    value TEXT
);

CREATE INDEX IF NOT EXISTS idx_notices_appointment ON notices(appointment_year, appointment_month);
CREATE INDEX IF NOT EXISTS idx_notices_published ON notices(published_year, published_month);
CREATE INDEX IF NOT EXISTS idx_notices_published_date ON notices(published_date);
CREATE INDEX IF NOT EXISTS idx_nc_number ON notice_companies(company_number);
CREATE INDEX IF NOT EXISTS idx_nc_name ON notice_companies(company_name);
CREATE INDEX IF NOT EXISTS idx_company_sic_code ON company_sic(sic_code);
CREATE INDEX IF NOT EXISTS idx_company_sic_section ON company_sic(sic_section);
CREATE INDEX IF NOT EXISTS idx_companies_type ON companies(company_type);
"""


def connect(db_path: str | Path) -> sqlite3.Connection:
    path = Path(db_path)
    path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(str(path), timeout=30)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys=ON")
    return conn


MIGRATIONS = {
    "companies": [
        ("attempts", "INTEGER DEFAULT 0"),
        ("last_attempt_at", "TEXT"),
        ("last_error", "TEXT"),
    ],
}

# Failed profile lookups are retried, but only after this long.
FAILED_LOOKUP_RETRY_DAYS = 30


def init_db(conn: sqlite3.Connection) -> None:
    conn.executescript(SCHEMA)
    for table, columns in MIGRATIONS.items():
        existing = {
            row["name"] for row in conn.execute(f"PRAGMA table_info({table})").fetchall()
        }
        for name, definition in columns:
            if name not in existing:
                conn.execute(f"ALTER TABLE {table} ADD COLUMN {name} {definition}")
    conn.commit()


def _now() -> str:
    return dt.datetime.now(dt.timezone.utc).isoformat(timespec="seconds")


def upsert_notice(conn: sqlite3.Connection, notice: Notice, published: str | None = None) -> str:
    """Insert or update a notice and its company mentions. Returns 'new'|'updated'|'unchanged'."""
    published_date = published or (
        notice.published_date.isoformat() if notice.published_date else None
    )
    published_day = (published_date or "")[:10] or None
    pub = dt.date.fromisoformat(published_day) if published_day else None
    appointment = notice.appointment_date

    existing = conn.execute(
        "SELECT content_hash FROM notices WHERE notice_id = ?", (notice.notice_id,)
    ).fetchone()
    now = _now()
    row = (
        notice.notice_code,
        notice.status,
        published_day,
        pub.year if pub else None,
        pub.month if pub else None,
        appointment.isoformat() if appointment else None,
        appointment.year if appointment else None,
        appointment.month if appointment else None,
        notice.court_name,
        notice.court_case,
        notice.edition,
        notice.issue_number,
        json.dumps(notice.administrators, ensure_ascii=False),
        notice.notice_text,
        notice.notice_url,
        notice.updated_date,
        notice.content_hash,
        now,
        notice.notice_id,
    )
    if existing is None:
        conn.execute(
            """INSERT INTO notices (
                   notice_code, status, published_date, published_year, published_month,
                   appointment_date, appointment_year, appointment_month,
                   court_name, court_case, edition, issue_number, administrators_json,
                   notice_text, notice_url, updated_date, content_hash, last_seen_at,
                   notice_id, first_seen_at)
               VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
            row + (now,),
        )
        outcome = "new"
    else:
        conn.execute(
            """UPDATE notices SET
                   notice_code=?, status=?, published_date=?, published_year=?,
                   published_month=?, appointment_date=?, appointment_year=?,
                   appointment_month=?, court_name=?, court_case=?, edition=?,
                   issue_number=?, administrators_json=?, notice_text=?, notice_url=?,
                   updated_date=?, content_hash=?, last_seen_at=?
               WHERE notice_id=?""",
            row,
        )
        outcome = "unchanged" if existing["content_hash"] == notice.content_hash else "updated"

    conn.execute("DELETE FROM notice_companies WHERE notice_id = ?", (notice.notice_id,))
    conn.executemany(
        """INSERT INTO notice_companies (notice_id, seq, company_name, company_number,
               nature_of_business, registered_office, principal_trading_address)
           VALUES (?,?,?,?,?,?,?)""",
        [
            (
                notice.notice_id,
                company.seq,
                company.company_name,
                company.company_number,
                company.nature_of_business,
                company.registered_office,
                company.principal_trading_address,
            )
            for company in notice.companies
        ],
    )
    return outcome


def upsert_company(conn: sqlite3.Connection, profile: CompanyProfile) -> None:
    conn.execute(
        """INSERT INTO companies (company_number, company_name, company_type,
               company_status, incorporation_date, registered_address,
               registered_locality, registered_postcode, source, fetched_at, raw_json)
           VALUES (?,?,?,?,?,?,?,?,?,?,?)
           ON CONFLICT(company_number) DO UPDATE SET
               company_name=excluded.company_name,
               company_type=excluded.company_type,
               company_status=excluded.company_status,
               incorporation_date=excluded.incorporation_date,
               registered_address=excluded.registered_address,
               registered_locality=excluded.registered_locality,
               registered_postcode=excluded.registered_postcode,
               source=excluded.source,
               fetched_at=excluded.fetched_at,
               raw_json=excluded.raw_json""",
        (
            profile.company_number,
            profile.company_name,
            profile.company_type,
            profile.company_status,
            profile.incorporation_date.isoformat() if profile.incorporation_date else None,
            profile.registered_address,
            profile.registered_locality,
            profile.registered_postcode,
            profile.source,
            _now(),
            profile_to_json(profile),
        ),
    )
    conn.execute("DELETE FROM company_sic WHERE company_number = ?", (profile.company_number,))
    for code, description in profile.sic_codes:
        if not description:
            reference = conn.execute(
                "SELECT description FROM sic_reference WHERE sic_code = ?", (code,)
            ).fetchone()
            description = reference["description"] if reference else None
        letter, section_name = sic_section(code)
        conn.execute(
            """INSERT OR REPLACE INTO company_sic (company_number, sic_code,
                   sic_description, sic_section, sic_section_name)
               VALUES (?,?,?,?,?)""",
            (profile.company_number, code, description, letter, section_name),
        )


def record_enrich_attempt(
    conn: sqlite3.Connection, company_number: str, error: str | None
) -> None:
    """Note that a company lookup was tried, so failures are not retried every week."""
    conn.execute(
        """INSERT INTO companies (company_number, attempts, last_attempt_at, last_error)
           VALUES (?, 1, ?, ?)
           ON CONFLICT(company_number) DO UPDATE SET
               attempts = COALESCE(companies.attempts, 0) + 1,
               last_attempt_at = excluded.last_attempt_at,
               last_error = excluded.last_error""",
        (company_number, _now(), error),
    )
    conn.commit()


def store_sic_reference(conn: sqlite3.Connection, rows: list[tuple[str, str]]) -> int:
    for code, description in rows:
        letter, section_name = sic_section(code)
        conn.execute(
            """INSERT INTO sic_reference (sic_code, description, section, section_name)
               VALUES (?,?,?,?)
               ON CONFLICT(sic_code) DO UPDATE SET
                   description=excluded.description,
                   section=excluded.section,
                   section_name=excluded.section_name""",
            (code, description, letter, section_name),
        )
    conn.execute(
        """UPDATE company_sic SET sic_description = (
               SELECT description FROM sic_reference r WHERE r.sic_code = company_sic.sic_code)
           WHERE sic_description IS NULL"""
    )
    conn.commit()
    return len(rows)


def get_state(conn: sqlite3.Connection, key: str, default: str | None = None) -> str | None:
    row = conn.execute("SELECT value FROM sync_state WHERE key = ?", (key,)).fetchone()
    return row["value"] if row else default


def set_state(conn: sqlite3.Connection, key: str, value: str) -> None:
    conn.execute(
        """INSERT INTO sync_state (key, value) VALUES (?, ?)
           ON CONFLICT(key) DO UPDATE SET value = excluded.value""",
        (key, value),
    )
    conn.commit()


def start_run(conn: sqlite3.Connection, kind: str, from_date, to_date) -> int:
    cursor = conn.execute(
        """INSERT INTO sync_runs (kind, started_at, from_date, to_date, status)
           VALUES (?,?,?,?,'running')""",
        (
            kind,
            _now(),
            from_date.isoformat() if hasattr(from_date, "isoformat") else from_date,
            to_date.isoformat() if hasattr(to_date, "isoformat") else to_date,
        ),
    )
    conn.commit()
    return int(cursor.lastrowid)


def finish_run(conn: sqlite3.Connection, run_id: int, status: str, **counters) -> None:
    conn.execute(
        """UPDATE sync_runs SET finished_at=?, status=?, notices_seen=?, notices_new=?,
               notices_updated=?, companies_enriched=?, requests=?, message=?
           WHERE id=?""",
        (
            _now(),
            status,
            counters.get("notices_seen", 0),
            counters.get("notices_new", 0),
            counters.get("notices_updated", 0),
            counters.get("companies_enriched", 0),
            counters.get("requests", 0),
            counters.get("message"),
            run_id,
        ),
    )
    conn.commit()


def known_notice_hashes(conn: sqlite3.Connection, notice_ids: list[str]) -> dict[str, str]:
    if not notice_ids:
        return {}
    marks = ",".join("?" for _ in notice_ids)
    rows = conn.execute(
        f"SELECT notice_id, content_hash FROM notices WHERE notice_id IN ({marks})",
        notice_ids,
    ).fetchall()
    return {row["notice_id"]: row["content_hash"] for row in rows}


def companies_needing_enrichment(
    conn: sqlite3.Connection, limit: int | None = None, refresh_before: str | None = None
) -> list[str]:
    retry_cutoff = (
        dt.datetime.now(dt.timezone.utc) - dt.timedelta(days=FAILED_LOOKUP_RETRY_DAYS)
    ).isoformat(timespec="seconds")
    sql = """
        SELECT DISTINCT nc.company_number
        FROM notice_companies nc
        LEFT JOIN companies c ON c.company_number = nc.company_number
        WHERE nc.company_number IS NOT NULL
          AND (c.company_number IS NULL
               OR (c.registered_address IS NULL
                   AND (c.last_attempt_at IS NULL OR c.last_attempt_at < ?))
               OR (? IS NOT NULL AND c.fetched_at < ?))
        ORDER BY nc.company_number
    """
    params: list = [retry_cutoff, refresh_before, refresh_before]
    if limit:
        sql += " LIMIT ?"
        params.append(limit)
    return [row["company_number"] for row in conn.execute(sql, params).fetchall()]


def stats(conn: sqlite3.Connection) -> dict:
    def one(sql: str):
        row = conn.execute(sql).fetchone()
        return row[0] if row else None

    return {
        "notices": one("SELECT COUNT(*) FROM notices"),
        "company_rows": one("SELECT COUNT(*) FROM notice_companies"),
        "distinct_companies": one(
            "SELECT COUNT(DISTINCT company_number) FROM notice_companies WHERE company_number IS NOT NULL"
        ),
        "companies_enriched": one(
            "SELECT COUNT(*) FROM companies WHERE registered_address IS NOT NULL"
        ),
        "companies_unavailable": one(
            "SELECT COUNT(*) FROM companies WHERE registered_address IS NULL AND attempts > 0"
        ),
        "companies_with_sic": one("SELECT COUNT(DISTINCT company_number) FROM company_sic"),
        "missing_appointment_date": one(
            "SELECT COUNT(*) FROM notices WHERE appointment_date IS NULL"
        ),
        "earliest_published": one("SELECT MIN(published_date) FROM notices"),
        "latest_published": one("SELECT MAX(published_date) FROM notices"),
        "sic_reference_rows": one("SELECT COUNT(*) FROM sic_reference"),
        "last_update_through": get_state(conn, "last_update_through"),
        "backfill_cursor": get_state(conn, "backfill_cursor"),
    }


def recent_runs(conn: sqlite3.Connection, limit: int = 10) -> list[sqlite3.Row]:
    return conn.execute(
        "SELECT * FROM sync_runs ORDER BY id DESC LIMIT ?", (limit,)
    ).fetchall()
