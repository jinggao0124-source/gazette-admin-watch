import pytest

from gazette_admin.cli import _parser, main

CRAWLING_COMMANDS = ["backfill", "update", "enrich", "sic-refresh", "verify"]


@pytest.mark.parametrize("command", CRAWLING_COMMANDS)
def test_every_crawling_command_accepts_window_and_budget_flags(command):
    # Without these flags a single-request command would sleep until 21:00 UK.
    args = _parser().parse_args([command, "--ignore-window", "--max-requests", "5"])
    assert args.ignore_window is True
    assert args.max_requests == 5
    assert args.stop_outside_window is False


@pytest.mark.parametrize("command", CRAWLING_COMMANDS)
def test_crawling_commands_default_to_the_night_window(command):
    args = _parser().parse_args([command])
    assert args.ignore_window is False


def test_backfill_accepts_date_range_and_force():
    args = _parser().parse_args(
        ["backfill", "--from", "2018-01-01", "--to", "2018-03-31", "--force"]
    )
    assert (args.from_date, args.to_date, args.force) == ("2018-01-01", "2018-03-31", True)


def test_update_defaults_to_a_two_week_lookback():
    assert _parser().parse_args(["update"]).lookback_days == 14


def test_search_command_exposes_all_filters():
    args = _parser().parse_args(
        [
            "search",
            "--year",
            "2024",
            "--month",
            "3",
            "--date-basis",
            "publication",
            "--sic-section",
            "F",
            "--sic-code",
            "41201",
            "--company-type",
            "Private Limited Company",
            "--postcode",
            "M1",
            "-q",
            "bakery",
        ]
    )
    assert (args.year, args.month, args.date_basis) == (2024, 3, "publication")
    assert (args.sic_section, args.sic_code) == ("F", "41201")
    assert args.company_type == "Private Limited Company"
    assert (args.postcode, args.query) == ("M1", "bakery")


def test_read_only_commands_run_without_a_crawler_contact(tmp_path, monkeypatch, capsys):
    monkeypatch.delenv("GAZETTE_CONTACT", raising=False)
    database = tmp_path / "cli.sqlite3"
    assert main(["--db", str(database), "init-db"]) == 0
    assert main(["--db", str(database), "status"]) == 0
    assert "notices" in capsys.readouterr().out


def test_crawling_without_a_contact_fails_with_a_clear_message(tmp_path, monkeypatch, capsys):
    monkeypatch.delenv("GAZETTE_CONTACT", raising=False)
    exit_code = main(["--db", str(tmp_path / "cli.sqlite3"), "backfill", "--ignore-window"])
    assert exit_code == 2
    assert "GAZETTE_CONTACT" in capsys.readouterr().err


def test_interval_faster_than_fair_use_is_rejected(tmp_path, monkeypatch, capsys):
    monkeypatch.setenv("GAZETTE_CONTACT", "ops@example.org")
    exit_code = main(
        ["--db", str(tmp_path / "cli.sqlite3"), "--interval", "0.5", "update", "--ignore-window"]
    )
    assert exit_code == 2
    assert "fair use" in capsys.readouterr().err


def test_export_requires_an_output_path():
    with pytest.raises(SystemExit):
        _parser().parse_args(["export", "--year", "2024"])
