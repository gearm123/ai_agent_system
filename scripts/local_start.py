"""The checks and the database backup that start_local.bat runs before the migrations. Local Windows use only."""

from __future__ import annotations

import socket
import sqlite3
import sys
from datetime import datetime
from pathlib import Path

from sqlalchemy.engine import make_url

from app.config import Settings

PORT = 8000


def stop(message: str) -> None:
    sys.exit(f"\nSTOPPED: {message}")


def main() -> None:
    if not Path(".env").is_file():
        stop("there is no .env file. Copy .env.example to .env and fill in GEMINI_API_KEY.")
    settings = Settings()
    if settings.gemini_backend == "vertex":
        required = {"GCP_PROJECT": settings.gcp_project, "GCP_LOCATION": settings.gcp_location}
    else:
        required = {"GEMINI_API_KEY": settings.gemini_api_key}
    missing = [name for name, value in required.items() if not value.strip()]
    if missing:
        stop(f"missing or empty in .env: {', '.join(missing)}. Fill it in, save the file, and run this again.")
    url = make_url(settings.sqlalchemy_url)
    if not url.drivername.startswith("sqlite"):
        stop("DATABASE_URL in .env is not SQLite. Leave it empty to run locally, so no other database is changed.")
    with socket.socket() as probe:
        if probe.connect_ex(("127.0.0.1", PORT)) == 0:
            stop(f"port {PORT} is already in use. Close the old server and worker windows first.")
    database = Path(url.database or "")
    if not database.is_file():
        print(f"No database yet; {database} will be created.")
        return
    copy = database.with_name(f"{database.stem}.backup-{datetime.now():%Y%m%d-%H%M%S}.db")
    source, target = sqlite3.connect(database), sqlite3.connect(copy)
    with target:
        source.backup(target)
    source.close()
    target.close()
    print(f"Database backed up to {copy}")


if __name__ == "__main__":
    main()
