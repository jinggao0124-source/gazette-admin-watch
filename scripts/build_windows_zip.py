"""Build a clean Windows ZIP without settings, keys, venvs or live sync state."""
from pathlib import Path
import sqlite3
import tempfile
import zipfile

ROOT = Path(__file__).resolve().parent.parent


def build():
    output = ROOT / "dist/gazette-admin-watch-windows.zip"
    output.parent.mkdir(exist_ok=True)
    with tempfile.TemporaryDirectory() as directory:
        sample = Path(directory) / "gazette_admin.sqlite3"
        source = sqlite3.connect(f"file:{ROOT / 'data/validation.sqlite3'}?mode=ro", uri=True)
        target = sqlite3.connect(sample)
        source.backup(target)
        source.close()
        target.execute("PRAGMA foreign_keys=ON")
        # Only ship the verified 2018 sample, not other validation ranges.
        target.execute("DELETE FROM notices WHERE published_date NOT BETWEEN '2018-02-01' AND '2018-02-07'")
        target.execute("DELETE FROM companies WHERE company_number NOT IN (SELECT company_number FROM notice_companies WHERE company_number IS NOT NULL)")
        target.execute("DELETE FROM company_sic WHERE company_number NOT IN (SELECT company_number FROM companies)")
        target.execute("DELETE FROM sync_state")
        target.execute("DELETE FROM sync_runs")
        target.execute("UPDATE companies SET attempts=0, last_attempt_at=NULL, last_error=NULL")
        target.commit()
        assert target.execute("SELECT COUNT(*) FROM notices").fetchone()[0] == 32
        target.execute("PRAGMA wal_checkpoint(TRUNCATE)")
        target.execute("PRAGMA journal_mode=DELETE")
        target.execute("VACUUM")
        assert target.execute("PRAGMA integrity_check").fetchone()[0] == "ok"
        target.close()
        files = [ROOT / name for name in (
            "README.md", "WINDOWS-GUIDE-ZH.md", "requirements.txt", "pytest.ini",
            ".env.example", ".gitignore",
        )]
        files += list(ROOT.glob("*.bat"))
        for folder in ("gazette_admin", "tests", "scripts", "deploy", ".github"):
            files += [p for p in (ROOT / folder).rglob("*")
                      if p.is_file() and "__pycache__" not in p.parts
                      and p.suffix not in {".pyc", ".pyo"}]
        prefix = "gazette-admin-watch/"
        with zipfile.ZipFile(output, "w", zipfile.ZIP_DEFLATED) as archive:
            for path in sorted(files):
                relative = path.relative_to(ROOT)
                body = path.read_bytes()
                if path.suffix in {".bat", ".ps1"}:
                    body = body.replace(b"\r\n", b"\n").replace(b"\n", b"\r\n")
                if path.suffix == ".ps1" and not body.startswith(b"\xef\xbb\xbf"):
                    body = b"\xef\xbb\xbf" + body
                archive.writestr(prefix + relative.as_posix(), body)
            archive.write(sample, prefix + "data/gazette_admin.sqlite3")
        with zipfile.ZipFile(output) as archive:
            assert archive.testzip() is None
            assert not any(name.endswith("settings.json") or "/.venv/" in name
                           for name in archive.namelist())
    print(f"{output} ({output.stat().st_size:,} bytes)")


if __name__ == "__main__":
    build()
