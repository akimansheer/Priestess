import logging
import os
import sqlite3
from contextlib import closing, contextmanager
from datetime import date
from pathlib import Path
from tempfile import NamedTemporaryFile

from .database import connect

logger = logging.getLogger("uvicorn.error")


class DatabaseInUse(RuntimeError):
    pass


def maintenance_path(database: Path, suffix: str) -> Path:
    return database.with_name(f"{database.name}.{suffix}")


@contextmanager
def database_lock(database: Path):
    database.parent.mkdir(parents=True, exist_ok=True)
    with maintenance_path(database, "lock").open("a+b") as handle:
        if handle.tell() == 0:
            handle.write(b"\0")
            handle.flush()
        handle.seek(0)
        try:
            if os.name == "nt":
                import msvcrt

                msvcrt.locking(handle.fileno(), msvcrt.LK_NBLCK, 1)
            else:
                import fcntl

                fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError as exc:
            raise DatabaseInUse("Database is in use. Stop the Priestess service first.") from exc
        yield


def promote_device(database: Path, name: str) -> None:
    if not database.is_file():
        raise ValueError(f"Database not found: {database}")
    with database_lock(database), connect(database, write=True) as conn:
        devices = conn.execute(
            "SELECT id FROM devices WHERE name = ? AND revoked_at IS NULL ORDER BY id LIMIT 2",
            (name,),
        ).fetchall()
        if not devices:
            raise ValueError("No active device matches that name. Use a device with an existing pairing.")
        if len(devices) != 1:
            raise ValueError("More than one active device has that name. Recovery requires a unique name.")
        if input(f"Database: {database}\nType the device name '{name}' to confirm: ") != name:
            raise ValueError("Recovery canceled. No changes were made.")
        conn.execute("UPDATE devices SET is_admin = 1 WHERE id = ?", (devices[0]["id"],))


def backup_daily(database: Path, directory: Path, today: date) -> None:
    directory.mkdir(parents=True, exist_ok=True)
    prefix = f"{database.name}."
    destination = directory / f"{prefix}{today.isoformat()}.backup"
    if not destination.is_file():
        with NamedTemporaryFile(dir=directory, prefix=prefix, suffix=".tmp", delete=False) as staging:
            temporary = Path(staging.name)
        try:
            with closing(sqlite3.connect(database.resolve().as_uri() + "?mode=ro", uri=True)) as source:
                with closing(sqlite3.connect(temporary)) as target:
                    source.backup(target)
                    if target.execute("PRAGMA integrity_check").fetchone()[0] != "ok":
                        raise sqlite3.DatabaseError("Backup integrity check failed")
                    target.execute("PRAGMA journal_mode = DELETE")
            temporary.replace(destination)
        finally:
            temporary.unlink(missing_ok=True)
    backups = []
    for path in directory.iterdir():
        if not path.name.startswith(prefix) or not path.name.endswith(".backup"):
            continue
        label = path.name.removeprefix(prefix).removesuffix(".backup")
        try:
            backup_date = date.fromisoformat(label)
        except ValueError:
            continue
        if label == backup_date.isoformat() and path.is_file():
            backups.append((backup_date, path))
    for _, path in sorted(backups, reverse=True)[7:]:
        path.unlink()


def try_daily_backup(database: Path, directory: Path) -> None:
    try:
        backup_daily(database, directory, date.today())
    except (OSError, sqlite3.Error):
        logger.warning("Daily SQLite backup failed", exc_info=True)
