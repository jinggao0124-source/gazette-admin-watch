import importlib.util
import sqlite3
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent


def load_builder():
    spec = importlib.util.spec_from_file_location(
        "build_windows_zip", ROOT / "scripts/build_windows_zip.py"
    )
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_release_build_works_without_local_demo_data(tmp_path):
    # GitHub runners never have data/, because it is gitignored.
    output = load_builder().build(tmp_path / "out.zip", sample=tmp_path / "missing.sqlite3")
    with zipfile.ZipFile(output) as archive:
        names = archive.namelist()
        assert "gazette-admin-watch/setup.bat" in names
        assert not any(name.endswith("settings.json") for name in names)
        archive.extract("gazette-admin-watch/data/gazette_admin.sqlite3", tmp_path)
    conn = sqlite3.connect(tmp_path / "gazette-admin-watch/data/gazette_admin.sqlite3")
    assert conn.execute("SELECT COUNT(*) FROM notices").fetchone()[0] == 0
    assert conn.execute("PRAGMA integrity_check").fetchone()[0] == "ok"
    conn.close()
