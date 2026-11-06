"""Flask search interface over the stored administration notices."""
from __future__ import annotations

import datetime as dt
from pathlib import Path
from urllib.parse import urlencode

from flask import Flask, Response, g, jsonify, render_template, request

from . import db, search as search_module
from .config import Config
from .search import SearchFilters


def create_app(db_path: str | Path | None = None, config: Config | None = None) -> Flask:
    config = config or Config.from_env()
    database = Path(db_path or config.db_path)
    app = Flask(__name__)
    app.config["DB_PATH"] = str(database)

    def get_conn():
        if "conn" not in g:
            g.conn = db.connect(app.config["DB_PATH"])
            db.init_db(g.conn)
        return g.conn

    @app.teardown_appcontext
    def close_conn(_exception):
        conn = g.pop("conn", None)
        if conn is not None:
            conn.close()

    def _query_without_offset() -> str:
        # Pagination links rebuild the query string so `offset` is never duplicated.
        pairs = [
            (key, value)
            for key, value in request.args.items(multi=True)
            if key != "offset"
        ]
        return urlencode(pairs)

    def filters_from_request() -> SearchFilters:
        args = request.args

        def as_int(name):
            raw = (args.get(name) or "").strip()
            return int(raw) if raw.isdigit() else None

        return SearchFilters(
            date_basis=args.get("date_basis", "appointment"),
            year=as_int("year"),
            month=as_int("month"),
            date_from=(args.get("date_from") or "").strip() or None,
            date_to=(args.get("date_to") or "").strip() or None,
            sic_code=(args.get("sic_code") or "").strip() or None,
            sic_section=(args.get("sic_section") or "").strip() or None,
            company_type=(args.get("company_type") or "").strip() or None,
            q=(args.get("q") or "").strip() or None,
            postcode=(args.get("postcode") or "").strip() or None,
            sort=args.get("sort", "date_desc"),
            limit=as_int("limit") or 50,
            offset=as_int("offset") or 0,
        ).normalised()

    @app.route("/")
    def index():
        conn = get_conn()
        filters = filters_from_request()
        rows = search_module.search(conn, filters)
        total = search_module.count(conn, filters)
        page_size = filters.limit
        page = filters.offset // page_size + 1
        pages = max(1, (total + page_size - 1) // page_size)
        return render_template(
            "search.html",
            rows=rows,
            total=total,
            filters=filters,
            facets=search_module.facets(conn, filters.date_basis),
            stats=db.stats(conn),
            page=page,
            pages=pages,
            base_query=_query_without_offset(),
        )

    @app.route("/notice/<notice_id>")
    def notice_detail(notice_id: str):
        detail = search_module.notice_detail(get_conn(), notice_id)
        if detail is None:
            return render_template("not_found.html", notice_id=notice_id), 404
        return render_template("notice.html", **detail)

    @app.route("/export.csv")
    def export_csv():
        conn = get_conn()
        filters = filters_from_request()
        requested = (request.args.get("max_rows") or "").strip()
        filters.limit = min(
            int(requested) if requested.isdigit() else 20000, search_module.MAX_LIMIT
        )
        filters.offset = 0
        rows = search_module.search(conn, filters)
        stamp = dt.date.today().isoformat()
        return Response(
            "\ufeff" + search_module.to_csv(rows),
            mimetype="text/csv",
            headers={
                "Content-Disposition": f"attachment; filename=administrations-{stamp}.csv"
            },
        )

    @app.route("/api/search")
    def api_search():
        conn = get_conn()
        filters = filters_from_request()
        rows = search_module.search(conn, filters)
        return jsonify(
            {
                "total": search_module.count(conn, filters),
                "limit": filters.limit,
                "offset": filters.offset,
                "filters": {
                    key: value
                    for key, value in vars(filters).items()
                    if key != "extra" and value is not None
                },
                "results": search_module.rows_to_export(rows),
            }
        )

    @app.route("/status")
    def status():
        conn = get_conn()
        return render_template(
            "status.html", stats=db.stats(conn), runs=db.recent_runs(conn, 20)
        )

    @app.template_filter("month_name")
    def month_name(value):
        try:
            return dt.date(2000, int(value), 1).strftime("%B")
        except (TypeError, ValueError):
            return value

    return app
