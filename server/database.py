import sqlite3
from contextlib import closing
from pathlib import Path

MIGRATIONS = (
    ("CREATE TABLE app_settings (key TEXT PRIMARY KEY NOT NULL, value TEXT NOT NULL)",),
    (
        "CREATE TABLE users (id INTEGER PRIMARY KEY)",
        """CREATE TABLE devices (
            id INTEGER PRIMARY KEY,
            user_id INTEGER NOT NULL REFERENCES users(id),
            name TEXT NOT NULL,
            credential_digest TEXT NOT NULL UNIQUE,
            is_admin INTEGER NOT NULL DEFAULT 0,
            revoked_at INTEGER
        )""",
        "CREATE UNIQUE INDEX active_device_name ON devices(user_id, name) WHERE revoked_at IS NULL",
        """CREATE TABLE pairing_codes (
            digest TEXT PRIMARY KEY NOT NULL,
            user_id INTEGER NOT NULL REFERENCES users(id),
            expires_at INTEGER NOT NULL,
            used_at INTEGER
        )""",
    ),
)


def migrate(path: Path) -> int:
    path.parent.mkdir(parents=True, exist_ok=True)
    with closing(sqlite3.connect(path)) as connection, connection:
        journal_mode = connection.execute("PRAGMA journal_mode = WAL").fetchone()[0]
        if journal_mode.lower() != "wal":
            raise RuntimeError("Could not enable SQLite WAL")

        connection.execute("BEGIN IMMEDIATE")
        version = connection.execute("PRAGMA user_version").fetchone()[0]
        if version > len(MIGRATIONS):
            raise RuntimeError(f"Database schema {version} is newer than this application")

        for new_version, statements in enumerate(MIGRATIONS[version:], start=version + 1):
            for statement in statements:
                connection.execute(statement)
            connection.execute(f"PRAGMA user_version = {new_version}")
        return len(MIGRATIONS)
