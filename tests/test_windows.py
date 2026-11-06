import datetime as dt
import json
import subprocess
import sys
from unittest.mock import Mock

import pytest

from gazette_admin import config as config_module, db, scheduled, windows
from gazette_admin.cli import main
from gazette_admin.config import Config, ConfigError
from gazette_admin.http_client import HttpClient, UK
from gazette_admin.locking import AlreadyRunning, CrawlLock
from gazette_admin.pipeline import Pipeline, WindowClosed
from tests.conftest import make_notice
from tests.test_pipeline import FakeGazette, build_pipeline


def test_settings_and_env_precedence_from_other_directory(tmp_path, monkeypatch):
    settings = tmp_path / "settings.json"
    settings.write_text(json.dumps({"contact": "owner@example.org",
                                   "companies_house_api_key": "local-test-key"}))
    monkeypatch.setattr(config_module, "SETTINGS_FILE", settings)
    monkeypatch.setattr(config_module, "PROJECT_ROOT", tmp_path)
    monkeypatch.delenv("GAZETTE_CONTACT", raising=False)
    monkeypatch.delenv("COMPANIES_HOUSE_API_KEY", raising=False)
    monkeypatch.setenv("GAZETTE_DB", "data/test.sqlite3")
    monkeypatch.chdir(tmp_path.parent)
    cfg = Config.from_env()
    assert cfg.contact == "owner@example.org"
    assert cfg.companies_house_api_key == "local-test-key"
    assert cfg.db_path == tmp_path / "data/test.sqlite3"
    monkeypatch.setenv("GAZETTE_CONTACT", "override@example.org")
    assert Config.from_env().contact == "override@example.org"


def test_bad_settings_are_reported(tmp_path, monkeypatch, capsys):
    settings = tmp_path / "settings.json"
    settings.write_text("not json")
    monkeypatch.setattr(config_module, "SETTINGS_FILE", settings)
    assert main(["status"]) == 2
    assert "Cannot read settings.json" in capsys.readouterr().err


def test_setup_saves_contact_and_optional_key(tmp_path, monkeypatch):
    settings = tmp_path / "settings.json"
    monkeypatch.setattr(windows, "SETTINGS_FILE", settings)
    windows.save_settings(" owner@example.org ", " test-key ")
    assert json.loads(settings.read_text()) == {
        "contact": "owner@example.org", "companies_house_api_key": "test-key"
    }
    with pytest.raises(ConfigError):
        windows.save_settings("invalid")
    assert json.loads(settings.read_text())["contact"] == "owner@example.org"


def test_setup_shows_and_saves_pasted_key(tmp_path, monkeypatch, capsys):
    settings = tmp_path / "settings.json"
    monkeypatch.setattr(windows, "SETTINGS_FILE", settings)
    monkeypatch.setattr(config_module, "SETTINGS_FILE", settings)
    monkeypatch.delenv("COMPANIES_HOUSE_API_KEY", raising=False)
    monkeypatch.setenv("GAZETTE_DB", str(tmp_path / "db.sqlite3"))
    answers = iter(["owner@example.org", '  "abcd1234-ef56-7890-abcd-1234567890ef" '])
    monkeypatch.setattr("builtins.input", lambda prompt="": next(answers))
    assert windows.setup() == 0
    saved = json.loads(settings.read_text())
    assert saved["companies_house_api_key"] == "abcd1234-ef56-7890-abcd-1234567890ef"
    out = capsys.readouterr().out
    assert "abcd...90ef (36 characters)" in out
    assert "abcd1234-ef56-7890-abcd-1234567890ef" not in out
    assert Config.from_env().companies_house_api_key == saved["companies_house_api_key"]


def test_setup_rejects_key_with_spaces(tmp_path, monkeypatch):
    monkeypatch.setattr(windows, "SETTINGS_FILE", tmp_path / "settings.json")
    with pytest.raises(ConfigError):
        windows.save_settings("owner@example.org", "abcd 1234")
    assert not (tmp_path / "settings.json").exists()


def test_download_lock_blocks_second_process_and_releases(tmp_path):
    path = tmp_path / "db.sqlite3"
    code = (
        "from gazette_admin.locking import CrawlLock, AlreadyRunning\n"
        "import sys\n"
        "try:\n"
        " with CrawlLock(sys.argv[1]): pass\n"
        "except AlreadyRunning: sys.exit(7)\n"
    )
    with CrawlLock(path):
        result = subprocess.run([sys.executable, "-c", code, str(path)],
                                cwd=config_module.PROJECT_ROOT, timeout=10)
        assert result.returncode == 7
        # Readers remain usable while a download owns the lock.
        assert main(["--db", str(path), "status"]) == 0
    with CrawlLock(path):
        pass


def test_os_releases_lock_after_process_crash(tmp_path):
    path = tmp_path / "db.sqlite3"
    code = ("from gazette_admin.locking import CrawlLock; import os,sys; "
            "lock=CrawlLock(sys.argv[1]); lock.__enter__(); os._exit(1)")
    result = subprocess.run([sys.executable, "-c", code, str(path)],
                            cwd=config_module.PROJECT_ROOT, timeout=10)
    assert result.returncode == 1
    with CrawlLock(path):
        pass


def test_cli_export_has_excel_bom(tmp_path):
    output = tmp_path / "export.csv"
    assert main(["--db", str(tmp_path / "db.sqlite3"),
                 "export", "--out", str(output)]) == 0
    assert output.read_bytes().startswith(b"\xef\xbb\xbf")


def test_scheduled_does_nothing_in_uk_daytime(conn, monkeypatch):
    factory = Mock()
    monkeypatch.setattr(scheduled, "Pipeline", factory)
    cfg = Config(contact="owner@example.org", enforce_window=False)
    assert scheduled.run_scheduled(cfg, conn, dt.datetime(2025, 6, 1, 12, tzinfo=UK)) == 0
    factory.assert_not_called()


@pytest.mark.parametrize("month", [1, 7])
def test_window_uses_uk_time_not_computer_timezone(conn, monkeypatch, month):
    factory = Mock()
    monkeypatch.setattr(scheduled, "Pipeline", factory)
    # 13:00 UTC is UK daytime in summer and winter.
    now = dt.datetime(2025, month, 1, 13, tzinfo=dt.timezone.utc)
    scheduled.run_scheduled(Config(), conn, now)
    factory.assert_not_called()


def fake_automatic(monkeypatch, conn, pause=False, fail=False):
    fake = FakeGazette()
    pipeline = build_pipeline(conn, fake)
    if pause:
        pipeline.max_requests = 2
    if fail:
        fake.get = Mock(side_effect=RuntimeError("offline"))
    monkeypatch.setattr(scheduled, "Pipeline", lambda *a, **k: pipeline)
    return pipeline


def test_automatic_history_then_weekly_update(conn, monkeypatch):
    cfg = Config(contact="owner@example.org", start_date=dt.date(2024, 3, 1))
    now = dt.datetime(2024, 3, 31, 22, tzinfo=UK)
    pipeline = fake_automatic(monkeypatch, conn)
    pipeline.config.start_date = cfg.start_date
    assert scheduled.run_scheduled(cfg, conn, now) == 0
    assert db.get_state(conn, "backfill_cursor") == "2024-04-01"
    assert db.get_state(conn, "automatic_last_success") == now.isoformat()
    assert db.stats(conn)["companies_enriched"] == 2
    pipeline.update = Mock()
    assert scheduled.run_scheduled(cfg, conn, now + dt.timedelta(days=6)) == 0
    pipeline.update.assert_not_called()
    # Use real update but intercept at the boundary to verify weekly dispatch.
    pipeline.update.side_effect = lambda: db.finish_run(
        conn, db.start_run(conn, "update", now.date(), now.date()), "completed")
    assert scheduled.run_scheduled(cfg, conn, now + dt.timedelta(days=7)) == 0
    pipeline.update.assert_called_once()


def test_automatic_paused_history_resumes_without_skipping_notices(conn, monkeypatch):
    cfg = Config(contact="owner@example.org", start_date=dt.date(2024, 3, 1))
    now = dt.datetime(2024, 3, 31, 22, tzinfo=UK)
    first = fake_automatic(monkeypatch, conn, pause=True)
    first.config.start_date = cfg.start_date
    assert scheduled.run_scheduled(cfg, conn, now) == 0
    assert db.stats(conn)["notices"] == 1
    assert db.get_state(conn, "automatic_last_success") is None
    assert db.get_state(conn, "backfill_cursor") is None
    second = fake_automatic(monkeypatch, conn)
    second.config.start_date = cfg.start_date
    scheduled.run_scheduled(cfg, conn, now + dt.timedelta(hours=1))
    assert db.stats(conn)["notices"] == 2
    assert db.get_state(conn, "automatic_last_success") is not None


def test_offline_run_is_retried_without_weekly_success_marker(conn, monkeypatch):
    cfg = Config(contact="owner@example.org", start_date=dt.date(2024, 3, 1))
    pipeline = fake_automatic(monkeypatch, conn, fail=True)
    pipeline.config.start_date = cfg.start_date
    assert scheduled.run_scheduled(cfg, conn, dt.datetime(2024, 3, 31, 22, tzinfo=UK)) == 1
    assert db.get_state(conn, "automatic_last_success") is None


def test_automatic_resumes_profiles_after_history_cursor_advanced(conn, monkeypatch):
    cfg = Config(contact="owner@example.org", start_date=dt.date(2024, 3, 1))
    now = dt.datetime(2024, 3, 31, 22, tzinfo=UK)
    first = fake_automatic(monkeypatch, conn)
    first.config.start_date = cfg.start_date
    first.max_requests = 4  # feed + two notices + first profile
    scheduled.run_scheduled(cfg, conn, now)
    assert db.get_state(conn, "backfill_cursor") == "2024-04-01"
    assert db.get_state(conn, "automatic_last_success") is None
    assert db.stats(conn)["companies_enriched"] == 1
    second = fake_automatic(monkeypatch, conn)
    second.config.start_date = cfg.start_date
    scheduled.run_scheduled(cfg, conn, now + dt.timedelta(hours=1))
    assert db.stats(conn)["companies_enriched"] == 2
    assert db.get_state(conn, "automatic_last_success") is not None


def test_enrichment_pause_is_not_recorded_as_failed_lookup(conn):
    db.upsert_notice(conn, make_notice("1", company_number="01234567"))
    pipeline = build_pipeline(conn, FakeGazette(), max_requests=0)
    from gazette_admin.pipeline import RequestBudgetExhausted
    with pytest.raises(RequestBudgetExhausted):
        pipeline.enrich_companies()
    assert db.companies_needing_enrichment(conn) == ["01234567"]
    assert db.stats(conn)["companies_unavailable"] == 0


def test_every_http_retry_rechecks_window_after_rate_limit(monkeypatch):
    client = HttpClient(Config(contact="tests@example.org"))
    client.limiter.acquire = Mock()
    client.before_request = Mock(side_effect=[None, WindowClosed("closed")])
    response = Mock(status_code=503)
    client.session.get = Mock(return_value=response)
    monkeypatch.setattr("gazette_admin.http_client.time_module.sleep", lambda _: None)
    with pytest.raises(WindowClosed):
        client.get("https://www.thegazette.co.uk/notice/1")
    assert client.session.get.call_count == 1
    assert client.limiter.acquire.call_count == 2
