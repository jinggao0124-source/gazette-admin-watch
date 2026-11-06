"""Double-click Windows entry points. Prompts use ASCII for legacy consoles."""
from __future__ import annotations

import contextlib
import json
import logging
import re
import sys
import threading
import webbrowser
from logging.handlers import RotatingFileHandler

from . import db
from .cli import main as cli_main
from .config import Config, ConfigError, PROJECT_ROOT, SETTINGS_FILE


def save_settings(contact: str, key: str = "") -> None:
    contact = contact.strip()
    key = key.strip()
    if any(ch.isspace() for ch in key) or not key.isascii():
        raise ConfigError("The API key should be one line of letters, numbers and dashes.")
    if not re.fullmatch(r"[^@\s]+@[^@\s]+\.[^@\s]+", contact):
        raise ConfigError("Enter your own email address.")
    Config(contact=contact).validate_for_crawling()
    settings = {"contact": contact, "companies_house_api_key": key.strip()}
    SETTINGS_FILE.write_text(json.dumps(settings, indent=2) + "\n", encoding="utf-8")


def mask_key(key: str) -> str:
    if len(key) <= 8:
        return "*" * len(key)
    return f"{key[:4]}...{key[-4:]} ({len(key)} characters)"


def setup() -> int:
    print("See WINDOWS-GUIDE-ZH.md for Chinese instructions.")
    print("Your email identifies the downloader to The Gazette; it is not a login.")
    contact = input("Your email: ")
    print("Paste your Companies House REST API key with right-click or Ctrl+V.")
    print("The key is shown while you type so you can check it was pasted.")
    key = input("Companies House API key (optional, Enter to skip): ")
    key = key.strip().strip('"').strip("'").strip()
    save_settings(contact, key)
    if key:
        print(f"API key saved: {mask_key(key)}")
    else:
        print("No API key saved. Gazette company pages will be used instead.")
    config = Config.from_env()
    conn = db.connect(config.db_path)
    try:
        db.init_db(conn)
    finally:
        conn.close()
    print("Setup complete. Double-click start-website.bat.")
    return 0


def main(argv=None) -> int:
    argv = argv if argv is not None else sys.argv[1:]
    action = argv[0] if argv else ""
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):
            stream.reconfigure(errors="replace")
    try:
        if action == "setup":
            return setup()
        if action == "serve":
            print("Open http://127.0.0.1:8000 . Keep this window open.")
            timer = threading.Timer(1.5, webbrowser.open, args=("http://127.0.0.1:8000",))
            timer.daemon = True
            timer.start()
            return cli_main(["serve"])
        if action == "scheduled":
            logs = PROJECT_ROOT / "logs"
            logs.mkdir(exist_ok=True)
            handler = RotatingFileHandler(
                logs / "automatic-update.log", maxBytes=2_000_000,
                backupCount=3, encoding="utf-8"
            )
            logging.basicConfig(level=logging.INFO, handlers=[handler], force=True,
                                format="%(asctime)s %(levelname)s %(message)s")
            with (logs / "launcher.log").open("a", encoding="utf-8") as stream:
                with contextlib.redirect_stdout(stream), contextlib.redirect_stderr(stream):
                    try:
                        return cli_main(["scheduled-run"])
                    except Exception:
                        logging.exception("Automatic download failed; next check will retry.")
                        return 1
        if action == "status":
            return cli_main(["status"])
        print("Use setup, serve, scheduled or status.", file=sys.stderr)
        return 2
    except (ConfigError, OSError, EOFError) as exc:
        print(f"Error: {exc}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
