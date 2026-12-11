"""Lightweight, ordered schema migrations (no Alembic).

``schema_version`` records every migration that has run. ``migrate`` applies the
missing ones in order, each in its own transaction, so a failure leaves the
database at the last good version. To change the schema, append a function to
``MIGRATIONS``; never edit one that has shipped.

"""

from __future__ import annotations

from datetime import datetime, timezone

from sqlalchemy import text

VERSION_TABLE = "schema_version"


def _baseline(conn):
    """v1: the full schema as defined by the ORM models."""
    from database import Base
    import models  # noqa: F401

    Base.metadata.create_all(conn)


def _lab_notes(conn):
    """v2: the lab notebook table."""
    from models import LabNoteDB

    LabNoteDB.__table__.create(conn, checkfirst=True)


MIGRATIONS = [
    (1, "baseline schema", _baseline),
    (2, "lab notes", _lab_notes),
]

LATEST_VERSION = MIGRATIONS[-1][0]


def _now():
    return datetime.now(timezone.utc).isoformat(timespec="milliseconds")


def current_version(conn):
    exists = conn.execute(text(
        "SELECT 1 FROM sqlite_master WHERE type='table' AND name=:name"), {"name": VERSION_TABLE}).first()
    if not exists:
        return 0
    return int(conn.execute(text(f"SELECT COALESCE(MAX(version), 0) FROM {VERSION_TABLE}")).scalar())


def migrate(engine):
    """Apply every pending migration; returns the resulting version."""
    with engine.begin() as conn:
        conn.execute(text(
            f"CREATE TABLE IF NOT EXISTS {VERSION_TABLE} ("
            "version INTEGER PRIMARY KEY, name TEXT NOT NULL, applied_at TEXT NOT NULL)"))
        version = current_version(conn)
    for number, name, apply in MIGRATIONS:
        if number <= version:
            continue
        with engine.begin() as conn:
            apply(conn)
            conn.execute(text(f"INSERT INTO {VERSION_TABLE} (version, name, applied_at) "
                              "VALUES (:v, :n, :at)"), {"v": number, "n": name, "at": _now()})
        version = number
    return version
