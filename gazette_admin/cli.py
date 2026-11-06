"""Command line interface for the Gazette administration tracker."""
from __future__ import annotations

import argparse
import datetime as dt
import logging
import sys
from pathlib import Path
from contextlib import nullcontext

from . import db
from .config import FAIR_USE_INTERVAL, ROBOTS_CRAWL_DELAY, Config, ConfigError
from .gazette import feed_total
from .pipeline import Pipeline
from .search import SearchFilters, count, search, to_csv
from .locking import AlreadyRunning, CrawlLock


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="gazette-admin",
        description=(
            "Collect UK administration notices (Gazette notice code 2410) with company "
            "name, description, administration date, registered address and SIC codes."
        ),
    )
    parser.add_argument("--db", help="SQLite database path")
    parser.add_argument(
        "--interval",
        type=float,
        help=(
            f"seconds between Gazette requests (default {ROBOTS_CRAWL_DELAY} from "
            f"robots.txt Crawl-delay; {FAIR_USE_INTERVAL} is the fair use ceiling)"
        ),
    )
    parser.add_argument("--contact", help="contact address used in the User-Agent")
    parser.add_argument("-v", "--verbose", action="store_true")
    sub = parser.add_subparsers(dest="command", required=True)

    sub.add_parser("init-db", help="create the database schema")
    sub.add_parser("status", help="show stored counts and recent runs")
    sub.add_parser("scheduled-run", help="resume history nightly, then update weekly")

    crawl_args = argparse.ArgumentParser(add_help=False)
    crawl_args.add_argument(
        "--ignore-window",
        action="store_true",
        help="crawl immediately instead of waiting for the 21:00-07:00 UK window",
    )
    crawl_args.add_argument(
        "--stop-outside-window",
        action="store_true",
        help="exit instead of waiting when the crawl window closes",
    )
    crawl_args.add_argument(
        "--max-requests", type=int, help="stop after this many Gazette requests"
    )
    crawl_args.add_argument(
        "--no-enrich", action="store_true", help="skip company enrichment"
    )

    backfill = sub.add_parser(
        "backfill", parents=[crawl_args], help="load history (resumes where it stopped)"
    )
    backfill.add_argument("--from", dest="from_date", help="start date, default 2018-01-01")
    backfill.add_argument("--to", dest="to_date", help="end date, default today")
    backfill.add_argument(
        "--force", action="store_true", help="re-fetch notices already stored"
    )

    update = sub.add_parser(
        "update", parents=[crawl_args], help="weekly top-up of recent notices"
    )
    update.add_argument(
        "--lookback-days",
        type=int,
        default=14,
        help="re-check this many days before the last run (catches amended notices)",
    )

    enrich = sub.add_parser(
        "enrich", parents=[crawl_args], help="fill in company address, SIC and legal form"
    )
    enrich.add_argument("--limit", type=int)
    enrich.add_argument(
        "--refresh-older-than-days",
        type=int,
        help="also refresh company records fetched before this many days ago",
    )

    sub.add_parser(
        "sic-refresh", parents=[crawl_args], help="load the Companies House SIC code list"
    )

    verify = sub.add_parser(
        "verify", parents=[crawl_args], help="compare stored counts with the Gazette feed"
    )
    verify.add_argument("--from", dest="from_date", default="2018-01-01")
    verify.add_argument("--to", dest="to_date")

    for name, help_text in (("search", "search from the terminal"), ("export", "write CSV")):
        cmd = sub.add_parser(name, help=help_text)
        cmd.add_argument("--year", type=int)
        cmd.add_argument("--month", type=int)
        cmd.add_argument(
            "--date-basis", choices=["appointment", "publication"], default="appointment"
        )
        cmd.add_argument("--sic-code")
        cmd.add_argument("--sic-section")
        cmd.add_argument("--company-type")
        cmd.add_argument("--postcode")
        cmd.add_argument("-q", "--query")
        cmd.add_argument("--limit", type=int, default=50 if name == "search" else 100000)
        if name == "export":
            cmd.add_argument("--out", required=True)

    serve = sub.add_parser("serve", help="run the search web interface")
    serve.add_argument("--host", default="127.0.0.1")
    serve.add_argument("--port", type=int, default=8000)
    serve.add_argument("--debug", action="store_true")
    return parser


def _config(args) -> Config:
    config = Config.from_env()
    if args.db:
        config.db_path = Path(args.db)
    if args.interval:
        config.request_interval = args.interval
    if args.contact:
        config.contact = args.contact
    return config


def _filters(args) -> SearchFilters:
    return SearchFilters(
        date_basis=args.date_basis,
        year=args.year,
        month=args.month,
        sic_code=args.sic_code,
        sic_section=args.sic_section,
        company_type=args.company_type,
        postcode=args.postcode,
        q=args.query,
        limit=args.limit,
    ).normalised()


def main(argv: list[str] | None = None) -> int:
    args = _parser().parse_args(argv)
    logging.basicConfig(
        level=logging.DEBUG if args.verbose else logging.INFO,
        format="%(asctime)s %(levelname)s %(message)s",
    )
    try:
        config = _config(args)
        crawling = args.command in {
            "backfill", "update", "enrich", "sic-refresh", "verify", "scheduled-run"
        }
        with CrawlLock(config.db_path) if crawling else nullcontext():
            return _run(args, config)
    except AlreadyRunning:
        print("A download is already running. No second download was started.")
        return 0
    except ConfigError as exc:
        print(f"configuration error: {exc}", file=sys.stderr)
        return 2


def _run(args, config: Config) -> int:
    conn = db.connect(config.db_path)
    db.init_db(conn)

    try:
        if args.command == "init-db":
            print(f"schema ready at {config.db_path}")
            return 0

        if args.command == "status":
            for key, value in db.stats(conn).items():
                print(f"{key:28} {value if value is not None else '-'}")
            print()
            for run in db.recent_runs(conn, 10):
                print(
                    f"{run['kind']:9} {run['started_at']} {run['from_date']}->{run['to_date']} "
                    f"seen={run['notices_seen']} new={run['notices_new']} "
                    f"updated={run['notices_updated']} companies={run['companies_enriched']} "
                    f"requests={run['requests']} {run['status']} {run['message'] or ''}"
                )
            return 0

        if args.command in {"search", "export"}:
            filters = _filters(args)
            rows = search(conn, filters)
            if args.command == "export":
                Path(args.out).write_text(to_csv(rows), encoding="utf-8-sig")
                print(f"wrote {len(rows)} rows to {args.out}")
                return 0
            print(f"{count(conn, filters)} matching records")
            for row in rows:
                print(
                    " | ".join(
                        str(value or "-")
                        for value in (
                            row["appointment_date"],
                            row["company_name"],
                            row["company_number"],
                            row["company_type"],
                            (row["nature_of_business"] or "")[:40],
                            (row["sic_codes"] or "")[:40],
                            (row["current_registered_address"] or row["registered_office"] or "")[:50],
                        )
                    )
                )
            return 0

        if args.command == "serve":
            from .web import create_app

            create_app(config.db_path, config).run(
                host=args.host, port=args.port, debug=args.debug
            )
            return 0

        if args.command == "scheduled-run":
            from .scheduled import run_scheduled

            return run_scheduled(config, conn)

        pipeline = Pipeline(
            config,
            conn,
            ignore_window=getattr(args, "ignore_window", False),
            stop_outside_window=getattr(args, "stop_outside_window", False),
            max_requests=getattr(args, "max_requests", None),
        )

        if args.command == "sic-refresh":
            print(f"stored {pipeline.refresh_sic_reference()} SIC codes")
            return 0

        if args.command == "verify":
            end = dt.date.fromisoformat(args.to_date) if args.to_date else dt.date.today()
            start = dt.date.fromisoformat(args.from_date)
            remote = feed_total(pipeline.client, start, end)
            local = conn.execute(
                "SELECT COUNT(*) FROM notices WHERE published_date BETWEEN ? AND ?",
                (start.isoformat(), end.isoformat()),
            ).fetchone()[0]
            print(f"gazette feed: {remote} notices\nlocal database: {local} notices")
            print("in sync" if remote == local else f"difference: {remote - local}")
            return 0 if remote == local else 1

        if args.command == "backfill":
            counters = pipeline.backfill(
                start=dt.date.fromisoformat(args.from_date) if args.from_date else None,
                end=dt.date.fromisoformat(args.to_date) if args.to_date else None,
                enrich=not args.no_enrich,
                force=args.force,
            )
        elif args.command == "update":
            counters = pipeline.update(
                lookback_days=args.lookback_days, enrich=not args.no_enrich
            )
        elif args.command == "enrich":
            refresh_before = None
            if args.refresh_older_than_days:
                refresh_before = (
                    dt.datetime.now(dt.timezone.utc)
                    - dt.timedelta(days=args.refresh_older_than_days)
                ).isoformat()
            done = pipeline.enrich_companies(limit=args.limit, refresh_before=refresh_before)
            print(f"enriched {done} companies via {pipeline.enricher.source_name}")
            return 0
        else:  # pragma: no cover - argparse rejects unknown commands
            raise SystemExit(f"unknown command {args.command}")

        print(
            f"seen={counters.notices_seen} new={counters.notices_new} "
            f"updated={counters.notices_updated} skipped={counters.notices_skipped} "
            f"companies={counters.companies_enriched} requests={counters.requests}"
        )
        return 0
    except ConfigError as exc:
        print(f"configuration error: {exc}", file=sys.stderr)
        return 2
    finally:
        conn.close()


if __name__ == "__main__":
    raise SystemExit(main())
