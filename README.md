# UK administrations tracker (Gazette notice code 2410)

Collects every **appointment of administrators** notice published in The Gazette
since 1 January 2018, keeps itself up to date weekly, and lets you search the
result by year, month, industry and legal form.

Notice code **2410** is The Gazette's code for "appointment of administrators"
(it is a notice type, not an industry code).

## What is stored for each company

| Field | Source |
| --- | --- |
| Company name, company number | notice RDFa (`gazorg:name`, `gazorg:companyNumber`) |
| Company description / nature of business | notice RDFa (`gazorg:natureOfBusiness`) |
| Administration date (date of appointment) | notice RDFa (`insolvency:dateOfAppointment`) |
| Publication date, Gazette edition and issue | notice feed and page |
| Registered office as published, principal trading address | notice RDFa |
| Current registered address, postcode | Companies House API, or the Gazette company profile page |
| SIC codes with descriptions, SIC section (industry) | Companies House API, or the Gazette company profile page |
| Legal form (Private Limited Company, LLP, PLC, …) | Companies House API, or the Gazette company profile page |
| Court, case number, administrators and their firms | notice RDFa |
| Link to the original notice | derived |

A notice that puts several companies into administration is stored once with one
row per company, so searches return company records rather than notices.

## Install

**Windows beginners:** read [WINDOWS-GUIDE-ZH.md](WINDOWS-GUIDE-ZH.md).
The Windows ZIP includes double-click setup, website and Task Scheduler launchers.
It contains only a small demonstration dataset, not a completed historical download.

```bash
cd gazette-admin-watch
python3 -m venv .venv
./.venv/bin/pip install -r requirements.txt
```

## Configure

```bash
export GAZETTE_CONTACT="you@your-company.co.uk"   # required: goes in the User-Agent
export GAZETTE_DB="data/gazette_admin.sqlite3"    # optional, this is the default
export COMPANIES_HOUSE_API_KEY="..."              # optional but recommended
```

`GAZETTE_CONTACT` must be a real address or URL you monitor. The Gazette fair use
policy requires an identifiable User-Agent with a contact method, and the tool
refuses to crawl with the documented placeholder.

The Windows setup writes `settings.json` beside this README with `contact` and
optional `companies_house_api_key`. Environment variables take precedence.
The default database and relative `GAZETTE_DB` paths are resolved from the project
folder, not the current working directory. Explicit CLI `--db` paths are unchanged.
All download CLI commands share a per-database OS lock; read-only searches remain
available while downloading. `scheduled-run` exits outside 21:00–07:00 UK time,
resumes unfinished history on available nights, then checks for updates every
seven days. The Windows task invokes it hourly so it works across time zones and
daylight-saving changes. It runs only while the installing user is logged in.
CSV downloads include a UTF-8 BOM for Excel.

A free Companies House API key (from
<https://developer.company-information.service.gov.uk/>) is optional. With a key,
company address/SIC/legal form come from Companies House as structured JSON and do
not consume the Gazette request budget. Without a key the same fields are read from
the Gazette's own company profile pages.

**Measured gap without a key:** Gazette company profile pages answer with a
persistent HTTP 500 for some companies, mostly dissolved ones. In a 69-company
sample, 62 enriched and 7 (10%) could not be, so those rows keep the registered
office printed on the notice but have no SIC code or legal form. Companies House
serves those same companies normally, so a key closes the gap. Failed lookups are
recorded with an error message, counted as `companies_unavailable` by `status`, and
retried at most once every 30 days instead of on every weekly run. To retry sooner:

```bash
./.venv/bin/python -m gazette_admin enrich --refresh-older-than-days 1
```

## Rate limits and the crawl window

The Gazette publishes two limits that disagree slightly:

* `robots.txt` advertises `Crawl-delay: 10` (one request every 10 seconds)
* the [fair use policy](https://www.thegazette.co.uk/fair-use-policy) allows 5
  requests every 10 seconds, asks crawlers to work between 21:00 and 07:00 UK time,
  to identify themselves, and to honour `Retry-After` on HTTP 429

The default is the stricter 10 seconds. `--interval 2` opts into the fair use
ceiling. Anything faster is rejected. Crawling waits for the 21:00-07:00 UK window
unless you pass `--ignore-window`, and 429 responses are always obeyed.

Expected first-load time for the ~13,800 notices published since 2018:

| | with a Companies House key | Gazette company pages only |
| --- | --- | --- |
| `--interval 10` (default) | ~38 h, about 4 nights | ~73 h, about 8 nights |
| `--interval 2` (fair use) | ~8 h, one night | ~15 h, two nights |

The backfill is resumable: it records a month cursor, so each night's run continues
where the last one stopped, and notices already stored are not fetched again.

## First load

```bash
./.venv/bin/python -m gazette_admin sic-refresh          # SIC code descriptions
./.venv/bin/python -m gazette_admin backfill             # 2018-01-01 to today
```

Useful flags: `--from/--to` for a narrower range, `--max-requests N` to cap a run,
`--stop-outside-window` to exit at 07:00 instead of sleeping, `--force` to re-read
notices already stored.

Check progress at any time:

```bash
./.venv/bin/python -m gazette_admin status
./.venv/bin/python -m gazette_admin verify --from 2018-01-01   # local vs Gazette count
```

## Weekly updates

`update` re-reads recent notices, stores new ones, picks up amendments (it compares
the feed's `updated` timestamp), then enriches any new companies.

```bash
./.venv/bin/python -m gazette_admin update --lookback-days 14
```

Install the schedule with cron (Sunday 21:10 UK, inside the crawl window):

```bash
crontab -l | { cat; cat deploy/crontab.example; } | crontab -
```

or with systemd:

```bash
sudo cp deploy/gazette-admin-update.service deploy/gazette-admin-update.timer /etc/systemd/system/
sudo systemctl enable --now gazette-admin-update.timer
```

`scripts/weekly_update.sh` is what both schedules run; it logs to `logs/update-*.log`.

## Searching

Web interface:

```bash
./.venv/bin/python -m gazette_admin serve --port 8000
```

* filter by year and month, choosing whether those mean the **administration date**
  or the **publication date**
* filter by company type as industry (SIC section or a specific SIC code) and as
  legal form (Private Limited Company, LLP, PLC, …)
* free-text search across company name, number, nature of business, SIC description
  and the full notice text; postcode or area search
* CSV download of the current result set, `/api/search` for JSON, `/status` for
  coverage and run history

Terminal:

```bash
./.venv/bin/python -m gazette_admin search --year 2024 --month 3 --sic-section F
./.venv/bin/python -m gazette_admin search -q "restaurant" --company-type "Private Limited Company"
./.venv/bin/python -m gazette_admin export --year 2024 --out administrations-2024.csv
```

JSON API:

```bash
curl "http://127.0.0.1:8000/api/search?year=2024&month=3&sic_section=F&date_basis=appointment"
```

## Data model

`notices` (one row per notice) → `notice_companies` (one row per company in a
notice) → `companies` (current Companies House details) → `company_sic` (SIC codes
per company). `sic_reference` holds the Companies House SIC list, `sync_runs` and
`sync_state` hold run history and resume cursors. Full schema in
`gazette_admin/db.py`.

Dates: a few notices do not carry a machine-readable date of appointment. Searching
by administration date falls back to the publication date for those rows, and
`status` reports how many are affected. The `administration_date` column in exports
stays empty so you can tell the difference.

## Tests

```bash
./.venv/bin/python -m pytest
```

104 tests cover notice and company page parsing against saved fixtures, date
handling, the storage layer, every search filter, CSV/JSON output, resumable
ingestion, enrichment failure handling and the rate-limit guards. No test touches
the network.

`data/validation.sqlite3` holds the live validation sample (one week of February
2018 plus the notices published in the last few days) if you want to click around
before running the full backfill. Delete it and run `backfill` for the real dataset.

## Licence and attribution

Gazette content is Crown copyright, reusable under the Open Government Licence v3.0,
which does not cover personal data. Companies House data is also OGL v3.0. Keep the
attribution shown in the web footer: "Contains public sector information licensed
under the Open Government Licence v3.0."
