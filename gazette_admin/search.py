"""Query layer: filter administration records by date, industry and legal form."""
from __future__ import annotations

import csv
import datetime as dt
import io
import sqlite3
from dataclasses import dataclass, field

DATE_BASES = {"appointment", "publication"}
# Upper bound on rows a single query may return; CSV exports use the whole range.
MAX_LIMIT = 100_000
SORTS = {
    "date_desc": "effective_date DESC, nc.company_name ASC",
    "date_asc": "effective_date ASC, nc.company_name ASC",
    "name_asc": "nc.company_name ASC, effective_date DESC",
    "name_desc": "nc.company_name DESC, effective_date DESC",
}

EXPORT_COLUMNS = [
    "company_name",
    "company_number",
    "administration_date",
    "publication_date",
    "nature_of_business",
    "sic_codes",
    "sic_sections",
    "company_type",
    "registered_office_on_notice",
    "current_registered_address",
    "registered_postcode",
    "principal_trading_address",
    "court_name",
    "court_case",
    "administrators",
    "notice_id",
    "notice_url",
]


@dataclass
class SearchFilters:
    date_basis: str = "appointment"
    year: int | None = None
    month: int | None = None
    date_from: str | None = None
    date_to: str | None = None
    sic_code: str | None = None
    sic_section: str | None = None
    company_type: str | None = None
    q: str | None = None
    postcode: str | None = None
    sort: str = "date_desc"
    limit: int = 50
    offset: int = 0
    extra: dict = field(default_factory=dict)

    def normalised(self) -> "SearchFilters":
        if self.date_basis not in DATE_BASES:
            self.date_basis = "appointment"
        if self.sort not in SORTS:
            self.sort = "date_desc"
        if self.month is not None and not 1 <= int(self.month) <= 12:
            self.month = None
        self.limit = max(1, min(int(self.limit or 50), MAX_LIMIT))
        self.offset = max(0, int(self.offset or 0))
        return self


def _date_expression(date_basis: str) -> str:
    # Notices occasionally omit a machine-readable appointment date; fall back to the
    # publication date so date filters never silently drop those rows.
    if date_basis == "publication":
        return "n.published_date"
    return "COALESCE(n.appointment_date, n.published_date)"


def _where(filters: SearchFilters) -> tuple[str, list]:
    date_expr = _date_expression(filters.date_basis)
    clauses: list[str] = ["1=1"]
    params: list = []

    if filters.year:
        clauses.append(f"substr({date_expr}, 1, 4) = ?")
        params.append(f"{int(filters.year):04d}")
    if filters.month:
        clauses.append(f"substr({date_expr}, 6, 2) = ?")
        params.append(f"{int(filters.month):02d}")
    if filters.date_from:
        clauses.append(f"{date_expr} >= ?")
        params.append(filters.date_from)
    if filters.date_to:
        clauses.append(f"{date_expr} <= ?")
        params.append(filters.date_to)
    if filters.sic_code:
        clauses.append(
            "EXISTS (SELECT 1 FROM company_sic s WHERE s.company_number = nc.company_number"
            " AND s.sic_code = ?)"
        )
        params.append(filters.sic_code.strip())
    if filters.sic_section:
        clauses.append(
            "EXISTS (SELECT 1 FROM company_sic s WHERE s.company_number = nc.company_number"
            " AND s.sic_section = ?)"
        )
        params.append(filters.sic_section.strip().upper()[:1])
    if filters.company_type:
        if filters.company_type.lower() in {"unknown", "none"}:
            clauses.append("c.company_type IS NULL")
        else:
            clauses.append("c.company_type = ?")
            params.append(filters.company_type)
    if filters.postcode:
        term = f"%{filters.postcode.strip().upper()}%"
        clauses.append(
            "(UPPER(COALESCE(c.registered_postcode,'')) LIKE ?"
            " OR UPPER(COALESCE(c.registered_address,'')) LIKE ?"
            " OR UPPER(COALESCE(nc.registered_office,'')) LIKE ?)"
        )
        params.extend([term, term, term])
    if filters.q:
        term = f"%{filters.q.strip()}%"
        clauses.append(
            "(nc.company_name LIKE ? OR nc.nature_of_business LIKE ?"
            " OR nc.company_number LIKE ? OR n.notice_text LIKE ?"
            " OR EXISTS (SELECT 1 FROM company_sic s WHERE s.company_number = nc.company_number"
            "            AND s.sic_description LIKE ?))"
        )
        params.extend([term, term, term, term, term])
    return " AND ".join(clauses), params


_SELECT = """
SELECT n.notice_id,
       n.published_date,
       n.appointment_date,
       n.notice_url,
       n.court_name,
       n.court_case,
       n.edition,
       n.issue_number,
       n.administrators_json,
       nc.seq,
       nc.company_name,
       nc.company_number,
       nc.nature_of_business,
       nc.registered_office,
       nc.principal_trading_address,
       c.company_type,
       c.company_status,
       c.incorporation_date,
       c.registered_address AS current_registered_address,
       c.registered_postcode,
       c.source AS company_source,
       (SELECT group_concat(s.sic_code || CASE WHEN s.sic_description IS NULL THEN ''
                                               ELSE ' - ' || s.sic_description END, ' | ')
          FROM company_sic s WHERE s.company_number = nc.company_number) AS sic_codes,
       (SELECT group_concat(DISTINCT s.sic_section_name)
          FROM company_sic s WHERE s.company_number = nc.company_number) AS sic_sections,
       {date_expr} AS effective_date
FROM notice_companies nc
JOIN notices n ON n.notice_id = nc.notice_id
LEFT JOIN companies c ON c.company_number = nc.company_number
WHERE {where}
ORDER BY {order}
LIMIT ? OFFSET ?
"""


def search(conn: sqlite3.Connection, filters: SearchFilters) -> list[sqlite3.Row]:
    filters = filters.normalised()
    where, params = _where(filters)
    sql = _SELECT.format(
        date_expr=_date_expression(filters.date_basis),
        where=where,
        order=SORTS[filters.sort],
    )
    return conn.execute(sql, params + [filters.limit, filters.offset]).fetchall()


def count(conn: sqlite3.Connection, filters: SearchFilters) -> int:
    filters = filters.normalised()
    where, params = _where(filters)
    sql = f"""
        SELECT COUNT(*) AS total
        FROM notice_companies nc
        JOIN notices n ON n.notice_id = nc.notice_id
        LEFT JOIN companies c ON c.company_number = nc.company_number
        WHERE {where}
    """
    row = conn.execute(sql, params).fetchone()
    return int(row["total"]) if row else 0


def facets(conn: sqlite3.Connection, date_basis: str = "appointment") -> dict:
    date_expr = _date_expression(date_basis)
    years = [
        row["year"]
        for row in conn.execute(
            f"""SELECT DISTINCT substr({date_expr}, 1, 4) AS year
                FROM notices n WHERE {date_expr} IS NOT NULL ORDER BY year DESC"""
        ).fetchall()
        if row["year"]
    ]
    company_types = [
        {"value": row["company_type"], "count": row["n"]}
        for row in conn.execute(
            """SELECT c.company_type, COUNT(DISTINCT nc.notice_id || '-' || nc.seq) AS n
               FROM notice_companies nc
               JOIN companies c ON c.company_number = nc.company_number
               WHERE c.company_type IS NOT NULL
               GROUP BY c.company_type ORDER BY n DESC"""
        ).fetchall()
    ]
    sections = [
        {
            "value": row["sic_section"],
            "label": row["sic_section_name"],
            "count": row["n"],
        }
        for row in conn.execute(
            """SELECT s.sic_section, s.sic_section_name,
                      COUNT(DISTINCT nc.notice_id || '-' || nc.seq) AS n
               FROM notice_companies nc
               JOIN company_sic s ON s.company_number = nc.company_number
               WHERE s.sic_section IS NOT NULL
               GROUP BY s.sic_section, s.sic_section_name ORDER BY s.sic_section"""
        ).fetchall()
    ]
    top_codes = [
        {"value": row["sic_code"], "label": row["sic_description"], "count": row["n"]}
        for row in conn.execute(
            """SELECT s.sic_code, s.sic_description,
                      COUNT(DISTINCT nc.notice_id || '-' || nc.seq) AS n
               FROM notice_companies nc
               JOIN company_sic s ON s.company_number = nc.company_number
               GROUP BY s.sic_code, s.sic_description ORDER BY n DESC LIMIT 60"""
        ).fetchall()
    ]
    return {
        "years": years,
        "months": [(i, dt.date(2000, i, 1).strftime("%B")) for i in range(1, 13)],
        "company_types": company_types,
        "sic_sections": sections,
        "top_sic_codes": top_codes,
    }


def notice_detail(conn: sqlite3.Connection, notice_id: str) -> dict | None:
    notice = conn.execute(
        "SELECT * FROM notices WHERE notice_id = ?", (notice_id,)
    ).fetchone()
    if notice is None:
        return None
    companies = conn.execute(
        """SELECT nc.*, c.company_type, c.company_status, c.incorporation_date,
                  c.registered_address AS current_registered_address,
                  c.registered_postcode, c.source AS company_source,
                  (SELECT group_concat(s.sic_code || CASE WHEN s.sic_description IS NULL
                           THEN '' ELSE ' - ' || s.sic_description END, ' | ')
                     FROM company_sic s WHERE s.company_number = nc.company_number) AS sic_codes
           FROM notice_companies nc
           LEFT JOIN companies c ON c.company_number = nc.company_number
           WHERE nc.notice_id = ? ORDER BY nc.seq""",
        (notice_id,),
    ).fetchall()
    return {"notice": notice, "companies": companies}


def rows_to_export(rows) -> list[dict]:
    import json

    export = []
    for row in rows:
        try:
            administrators = json.loads(row["administrators_json"] or "[]")
        except (ValueError, TypeError):
            administrators = []
        export.append(
            {
                "company_name": row["company_name"],
                "company_number": row["company_number"],
                "administration_date": row["appointment_date"],
                "publication_date": row["published_date"],
                "nature_of_business": row["nature_of_business"],
                "sic_codes": row["sic_codes"],
                "sic_sections": row["sic_sections"],
                "company_type": row["company_type"],
                "registered_office_on_notice": row["registered_office"],
                "current_registered_address": row["current_registered_address"],
                "registered_postcode": row["registered_postcode"],
                "principal_trading_address": row["principal_trading_address"],
                "court_name": row["court_name"],
                "court_case": row["court_case"],
                "administrators": "; ".join(
                    " ".join(
                        part
                        for part in [
                            person.get("name"),
                            f"({person['firm']})" if person.get("firm") else None,
                        ]
                        if part
                    )
                    for person in administrators
                ),
                "notice_id": row["notice_id"],
                "notice_url": row["notice_url"],
            }
        )
    return export


def to_csv(rows) -> str:
    buffer = io.StringIO()
    writer = csv.DictWriter(buffer, fieldnames=EXPORT_COLUMNS)
    writer.writeheader()
    for record in rows_to_export(rows):
        writer.writerow(record)
    return buffer.getvalue()
