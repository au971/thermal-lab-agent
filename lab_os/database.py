"""SQLite engine, session factory and schema initialisation.

The database lives at an absolute path (``lab_os/lab_data.db`` unless
``LAB_OS_DB_PATH`` says otherwise), so the working directory never decides
which file is opened. Every connection runs in WAL mode with a busy timeout,
so the API, the runners and the monitor threads can read while one writes.

A transaction that reads and then writes must start with ``begin_write(db)``.
In WAL mode a deferred transaction that has read cannot upgrade to a writer
once another connection committed after its read: SQLite answers "database is
locked" at once and the busy timeout never applies (a spec run died this way).
``BEGIN IMMEDIATE`` takes the write lock first, so concurrent
writers queue on the busy timeout instead.
"""

import os
from pathlib import Path

from sqlalchemy import create_engine, event
from sqlalchemy.orm import declarative_base, sessionmaker

LAB_OS_DIR = Path(__file__).resolve().parent
DB_PATH = Path(os.getenv("LAB_OS_DB_PATH") or LAB_OS_DIR / "lab_data.db").resolve()
SQLALCHEMY_DATABASE_URL = f"sqlite:///{DB_PATH.as_posix()}"
BUSY_TIMEOUT_MS = 5000
BEGIN_IMMEDIATE_OPTION = "lab_begin_immediate"


def configure_sqlite(engine):
    """Turn on WAL and the busy timeout for every new connection of ``engine``."""

    @event.listens_for(engine, "connect")
    def _pragmas(dbapi_connection, _record):
        # Let SQLAlchemy own transactions (pysqlite would otherwise commit
        # before every DDL statement, so a failed migration could half-apply).
        dbapi_connection.isolation_level = None
        cursor = dbapi_connection.cursor()
        try:
            cursor.execute(f"PRAGMA busy_timeout={BUSY_TIMEOUT_MS}")
            cursor.execute("PRAGMA journal_mode=WAL")
        finally:
            cursor.close()

    @event.listens_for(engine, "begin")
    def _begin(connection):
        immediate = connection.get_execution_options().get(BEGIN_IMMEDIATE_OPTION)
        connection.exec_driver_sql("BEGIN IMMEDIATE" if immediate else "BEGIN")

    return engine


def make_engine(url):
    return configure_sqlite(create_engine(url, connect_args={"check_same_thread": False}))


def begin_write(db):
    """Start ``db``'s transaction with BEGIN IMMEDIATE; call it before the first query.

    Use it for every read-modify-write unit that can run beside other writers
    (run state, leases, events, protocol and loop records). Read-only sessions
    keep the plain deferred BEGIN so they never block a writer.
    """
    db.connection(execution_options={BEGIN_IMMEDIATE_OPTION: True})
    return db


engine = make_engine(SQLALCHEMY_DATABASE_URL)

SessionLocal = sessionmaker(autocommit=False, autoflush=False, bind=engine)

Base = declarative_base()


def init_db():
    """Bring the database file to the current schema (see ``migrations``)."""
    import migrations
    import models  # noqa: F401 - register ORM models on Base.metadata

    return migrations.migrate(engine)


def get_db():
    db = SessionLocal()
    try:
        yield db
    finally:
        db.close()
