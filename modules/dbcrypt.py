"""Mandatory SQLCipher database driver; never silently use plaintext SQLite."""
import os


def quote(text):
    return "'" + text.replace("'", "''") + "'"


def driver(plain=None):
    if not os.environ.get("DB_PASSWORD"):
        raise SystemExit("DB_PASSWORD is missing; refusing to open an unencrypted database.")
    try:
        from sqlcipher3 import dbapi2
    except ImportError as exc:
        raise SystemExit(
            "DB_PASSWORD is configured but SQLCipher (sqlcipher3) is unavailable. "
            "Refusing to open or create a plaintext database."
        ) from exc
    return dbapi2


def unlock(connection):
    password = os.environ.get("DB_PASSWORD")
    if not password:
        raise SystemExit("DB_PASSWORD is missing; refusing to open an unencrypted database.")
    connection.execute("PRAGMA key = " + quote(password))
    connection.execute("SELECT count(*) FROM sqlite_master").fetchone()
