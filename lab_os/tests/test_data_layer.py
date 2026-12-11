"""Database file, migrations, run_events, DB-backed stores, ISO times."""

import json
import os
import sqlite3
import subprocess
import sys
import threading
from pathlib import Path

import pytest
from sqlalchemy import inspect, text
from sqlalchemy.exc import DBAPIError
from sqlalchemy.orm import sessionmaker

import database
import migrations
from database import Base, make_engine
from models import (
    CampaignDB, ExperimentRunDB, PlanDB, RunEventDB, local_display, utc_now,
)
from automation.runs import events as run_events

LAB_OS = Path(__file__).resolve().parents[1]


def _file_engine(path):
    return make_engine(f"sqlite:///{Path(path).as_posix()}")


# ---- database file and connection ------------------------------------------

def test_database_path_is_absolute_and_independent_of_the_working_directory(tmp_path):
    env = {k: v for k, v in os.environ.items() if k != "LAB_OS_DB_PATH"}
    env["PYTHONPATH"] = str(LAB_OS)
    out = subprocess.run(
        [sys.executable, "-c", "import database; print(database.DB_PATH)"],
        cwd=str(tmp_path), env=env, capture_output=True, text=True, check=True,
    ).stdout.strip()
    assert Path(out) == LAB_OS / "lab_data.db"
    # The test session itself is pointed at a throw-away file.
    assert database.DB_PATH == Path(os.environ["LAB_OS_DB_PATH"]).resolve()
    assert database.DB_PATH != LAB_OS / "lab_data.db"


def test_connections_use_wal_and_a_busy_timeout(tmp_path):
    engine = _file_engine(tmp_path / "lab.db")
    with engine.connect() as conn:
        assert conn.exec_driver_sql("PRAGMA journal_mode").scalar() == "wal"
        assert conn.exec_driver_sql("PRAGMA busy_timeout").scalar() == database.BUSY_TIMEOUT_MS
    engine.dispose()


def _read_then_write_with_a_commit_between(engine, immediate):
    """Read, let another connection commit a write, then write ourselves."""
    with engine.begin() as conn:
        conn.exec_driver_sql("CREATE TABLE IF NOT EXISTS t (id INTEGER PRIMARY KEY, v INTEGER)")
        conn.exec_driver_sql("INSERT OR REPLACE INTO t VALUES (1, 0)")
    factory = sessionmaker(bind=engine)
    db = factory()
    try:
        if immediate:
            database.begin_write(db)
        db.execute(text("SELECT v FROM t WHERE id = 1")).scalar()

        def other_writer():
            with factory() as other:
                other.execute(text("UPDATE t SET v = v + 1"))
                other.commit()

        thread = threading.Thread(target=other_writer)
        thread.start()
        thread.join(timeout=0.5)  # with BEGIN IMMEDIATE it waits for us
        db.execute(text("UPDATE t SET v = v + 10"))
        db.commit()
        thread.join()
    finally:
        db.close()
    with engine.connect() as conn:
        return conn.exec_driver_sql("SELECT v FROM t").scalar()


def test_a_deferred_read_then_write_hits_the_wal_snapshot_lock(tmp_path):
    # The failure seen on hardware (a spec run): no busy wait helps.
    engine = _file_engine(tmp_path / "lab.db")
    with pytest.raises(DBAPIError, match="database is locked"):
        _read_then_write_with_a_commit_between(engine, immediate=False)
    engine.dispose()


def test_begin_write_takes_the_write_lock_first_so_both_writers_land(tmp_path):
    engine = _file_engine(tmp_path / "lab.db")
    assert _read_then_write_with_a_commit_between(engine, immediate=True) == 11
    engine.dispose()


def test_run_state_and_lease_writes_begin_immediate(tmp_path, monkeypatch):
    from sqlalchemy import event

    from automation.runs import store
    from services import leases

    engine = _file_engine(tmp_path / "lab.db")
    migrations.migrate(engine)
    factory = sessionmaker(bind=engine)
    begins = []
    event.listen(engine, "before_cursor_execute",
                 lambda conn, cursor, statement, *rest: begins.append(statement)
                 if statement.startswith("BEGIN") else None)
    with factory() as db:
        db.add(ExperimentRunDB(run_id="r1", status="running", created_at=utc_now(),
                               state={"run_id": "r1", "status": "running"}))
        db.commit()
    begins.clear()
    store.update("r1", factory, phase="hold")
    assert begins == ["BEGIN IMMEDIATE"]

    monkeypatch.setattr(database, "SessionLocal", factory)
    begins.clear()
    leases.renew("nobody")
    assert begins == ["BEGIN IMMEDIATE"]
    engine.dispose()


# ---- migrations -------------------------------------------------------------

def test_migrate_builds_the_full_schema_and_is_idempotent(tmp_path):
    engine = _file_engine(tmp_path / "lab.db")
    assert migrations.migrate(engine) == migrations.LATEST_VERSION
    assert migrations.migrate(engine) == migrations.LATEST_VERSION
    with engine.connect() as conn:
        rows = conn.execute(text("SELECT version, name FROM schema_version")).all()
        assert [row[0] for row in rows] == [number for number, _name, _fn in migrations.MIGRATIONS]
        tables = set(inspect(conn).get_table_names())
    # A model added without a migration would be missing here.
    assert set(Base.metadata.tables) <= tables
    engine.dispose()


def test_migrate_creates_the_query_indexes_and_the_append_only_trigger(tmp_path):
    engine = _file_engine(tmp_path / "lab.db")
    migrations.migrate(engine)
    with engine.connect() as conn:
        names = {row[0] for row in conn.exec_driver_sql(
            "SELECT name FROM sqlite_master WHERE type IN ('index', 'trigger')")}
    assert {
        "ix_run_events_owner", "ix_experiment_runs_created_at", "ix_campaigns_created_at",
        "ix_plans_name", "ix_agent_events_status_id", "ix_telemetry_data_plan_run",
        "ix_thermal_profiles_status", "ix_device_bindings_device_id",
        "run_events_append_only",
    } <= names
    engine.dispose()


def test_a_later_migration_runs_once_in_order(tmp_path, monkeypatch):
    engine = _file_engine(tmp_path / "lab.db")
    migrations.migrate(engine)
    applied = []

    def add_note_table(conn):
        applied.append("v2")
        conn.execute(text("CREATE TABLE note (id INTEGER PRIMARY KEY)"))

    nxt = migrations.LATEST_VERSION + 1
    monkeypatch.setattr(migrations, "MIGRATIONS",
                        migrations.MIGRATIONS + [(nxt, "note table", add_note_table)])
    assert migrations.migrate(engine) == nxt
    assert migrations.migrate(engine) == nxt
    assert applied == ["v2"]
    engine.dispose()


def test_a_failing_migration_leaves_the_last_good_version(tmp_path, monkeypatch):
    engine = _file_engine(tmp_path / "lab.db")
    migrations.migrate(engine)

    def broken(conn):
        conn.execute(text("CREATE TABLE half (id INTEGER)"))
        raise RuntimeError("boom")

    monkeypatch.setattr(migrations, "MIGRATIONS",
                        migrations.MIGRATIONS + [(migrations.LATEST_VERSION + 1, "broken", broken)])
    with pytest.raises(RuntimeError):
        migrations.migrate(engine)
    with engine.connect() as conn:
        assert migrations.current_version(conn) == migrations.LATEST_VERSION
        assert "half" not in inspect(conn).get_table_names()
    engine.dispose()


# ---- run_events --------------------------------------------------------------

def _run_row(db, run_id="run_1"):
    now = utc_now()
    row = ExperimentRunDB(run_id=run_id, request_id=None, status="running", created_at=now,
                          state={"run_id": run_id, "status": "running", "created_at": now,
                                 "updated_at": now})
    db.add(row)
    db.commit()
    return row


def test_a_run_record_does_not_grow_with_its_event_history(isolated_database):
    Session = database.SessionLocal
    with Session() as db:
        row = _run_row(db)
        size_before = len(json.dumps(row.state))
        for index in range(500):
            run_events.record(row, "tick", {"index": index})
            row.state = {**row.state, "updated_at": utc_now()}
            db.commit()
        size_after = len(json.dumps(row.state))
        assert size_after == size_before
        assert "events" not in row.state
        assert run_events.count(db, "run", "run_1") == 500
        recent = run_events.recent(db, "run", "run_1")
        assert len(recent) == run_events.RECENT
        assert recent[-1]["detail"] == {"index": 499}
        first = run_events.page(db, "run", "run_1", limit=200)
        second = run_events.page(db, "run", "run_1", after=first["cursor"], limit=500)
        assert len(first["events"]) == 200 and len(second["events"]) == 300
        assert first["total"] == 500
        assert second["events"][0]["detail"] == {"index": 200}


def test_run_events_refuse_updates(isolated_database):
    with database.SessionLocal() as db:
        row = _run_row(db)
        run_events.record(row, "started")
        db.commit()
        with pytest.raises(DBAPIError, match="append-only"):
            db.execute(text("UPDATE run_events SET type = 'edited'"))
        db.rollback()


def test_an_event_commits_or_rolls_back_with_its_state_change(isolated_database):
    with database.SessionLocal() as db:
        row = _run_row(db)
        run_events.record(row, "lost")
        row.state = {**row.state, "status": "failed"}
        db.rollback()
        assert run_events.count(db, "run", "run_1") == 0
        assert db.get(ExperimentRunDB, "run_1").state["status"] == "running"


def test_events_belong_only_to_runs_and_campaigns(isolated_database):
    with database.SessionLocal() as db:
        plan = PlanDB(plan_id="p", name="p")
        db.add(plan)
        with pytest.raises(TypeError):
            run_events.record(plan, "x")


def test_campaign_events_live_in_the_table_and_go_with_the_campaign(monkeypatch, isolated_database):
    from automation import campaigns

    monkeypatch.setattr(campaigns, "SessionLocal", database.SessionLocal)
    from tests.test_campaigns import manifest as campaign_manifest

    manifest = campaign_manifest()
    state = campaigns.create_campaign("events", manifest)
    campaign_id = state["campaign_id"]
    campaigns.update_campaign(campaign_id, description="edited")
    with database.SessionLocal() as db:
        stored = db.get(CampaignDB, campaign_id).state
    assert "events" not in stored
    detail = campaigns.get_campaign(campaign_id)
    assert [event["type"] for event in detail["events"]] == ["created", "edited"]
    page = campaigns.campaign_events(campaign_id)
    assert page["total"] == 2 and page["events"] == detail["events"]
    assert campaigns.campaign_report(campaign_id)["recent_events"] == detail["events"]

    campaigns.delete_campaign(campaign_id)
    with database.SessionLocal() as db:
        assert db.query(RunEventDB).count() == 0


# ---- DB-backed stores ---------------------------------------------------------

def test_thermal_profiles_and_history_round_trip(thermal_profile):
    from automation.control import profiles

    assert profiles.get_profiles() == {}
    thermal_profile("plate_a")
    profiles.save_profile({"name": "broken", "valid": False})
    assert set(profiles.all_profiles()) == {"plate_a", "broken"}
    assert set(profiles.get_profiles()) == {"plate_a"}  # only valid ones, cache refreshed
    assert profiles.prune_invalid_profiles()["pruned"] == ["broken"]
    thermal_profile("plate_a", r_cold_ohm=28.0)
    assert profiles.get_profiles()["plate_a"]["r_cold_ohm"] == 28.0
    profiles.delete_profile("plate_a")
    assert profiles.get_profiles() == {}

    for index in range(profiles.HISTORY_LIMIT + 5):
        profiles._append_run_history({"run_id": f"r{index}", "final_temp": index})
    history = profiles.get_run_history()
    assert len(history) == profiles.HISTORY_LIMIT
    assert history[-1]["run_id"] == f"r{profiles.HISTORY_LIMIT + 4}"


def test_dc_bindings_are_seeded_once_per_installation():
    from devices.bindings import DeviceBindingStore

    store = DeviceBindingStore()
    seeded = {row["binding_id"] for row in store.list_bindings("dc")}
    assert seeded
    for binding_id in seeded:
        store.delete_binding(binding_id)
    assert DeviceBindingStore().list_bindings("dc") == []
    assert store.find_by_device_id("mp711057") is None


def test_document_collection_keeps_insertion_order_and_index_columns():
    from devices.bindings import DeviceBindingStore, builtin_binding
    from models import DeviceBindingDB

    store = DeviceBindingStore()
    store.delete_binding("dc_mp711057")
    store.create_binding(builtin_binding("mp711057"))
    assert [row["device_id"] for row in store.list_bindings()][-1] == "mp711057"
    with database.SessionLocal() as db:
        row = db.get(DeviceBindingDB, "dc_mp711057")
        assert (row.role, row.device_id) == ("dc", "mp711057")


# ---- timestamps ----------------------------------------------------------------

def test_timestamps_are_iso_utc_and_displayed_in_local_time(isolated_database):
    with database.SessionLocal() as db:
        db.add(PlanDB(plan_id="p1", name="p1"))
        db.commit()
        plan = db.query(PlanDB).one()
        assert plan.created_at.endswith("+00:00") and "T" in plan.created_at
        assert plan.to_dict()["created_at"] == local_display(plan.created_at)
    assert local_display("2026-12-09T12:00:00.000+00:00").count(":") == 2
    assert local_display(None) is None
