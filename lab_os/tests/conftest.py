import atexit
import os
import shutil
import sys
import tempfile
from pathlib import Path

LAB_OS_DIR = str(Path(__file__).resolve().parent.parent)
if LAB_OS_DIR not in sys.path:
    sys.path.insert(0, LAB_OS_DIR)

# Tests never open the real lab_data.db: the default engine points at a
# throw-away file, and every test gets its own in-memory database below.
_TEST_DB_DIR = tempfile.mkdtemp(prefix="lab_os_tests_")
os.environ["LAB_OS_DB_PATH"] = os.path.join(_TEST_DB_DIR, "lab_data.db")
atexit.register(shutil.rmtree, _TEST_DB_DIR, ignore_errors=True)

import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

import database
from database import Base
import models  # noqa: F401 — register ORM models on Base.metadata


@pytest.fixture(autouse=True)
def isolated_database(monkeypatch):
    """A fresh in-memory schema behind ``database.SessionLocal`` for each test.

    Stores that look the session factory up on the ``database`` module (thermal
    profiles, DC bindings, instrument profiles) use it automatically.
    """
    engine = create_engine("sqlite://", connect_args={"check_same_thread": False},
                           poolclass=StaticPool)
    Base.metadata.create_all(engine)
    monkeypatch.setattr(database, "engine", engine)
    factory = sessionmaker(autocommit=False, autoflush=False, bind=engine)
    monkeypatch.setattr(database, "SessionLocal", factory)
    from services import agent_events  # binds SessionLocal at import time
    monkeypatch.setattr(agent_events, "SessionLocal", factory)
    yield engine
    engine.dispose()

@pytest.fixture
def db_session():

    engine = create_engine("sqlite:///:memory:", connect_args={"check_same_thread": False})
    Base.metadata.create_all(bind=engine)
    Session = sessionmaker(bind=engine)
    session = Session()
    try:
        yield session
    finally:
        session.close()
        engine.dispose()


@pytest.fixture
def thermal_profile():
    """Save a valid, fitted thermal profile into the test database."""
    from automation.control import profiles as control_profiles

    def save(name="copper_plate_A", r_cold_ohm=27.0, c=8.5, k=0.1665, **extra):
        return control_profiles.save_profile({
            "name": name, "valid": True, "fit_valid": True, "active": True,
            "r_cold_ohm": r_cold_ohm, "c_thermal_j_per_k": c, "k_loss_w_per_k": k,
            "fit_r2": 0.99, "ambient_c": 25.0, "updated_at": "2026-12-01T00:00:00",
            "trusted": True, **extra,
        })

    return save


@pytest.fixture(autouse=True)
def safe_actions(monkeypatch):
    """Lease/thermal safe actions are recorded, never sent to real hardware."""
    from services import leases, thermal_guard

    calls = []

    def record(resource):
        calls.append(resource)
        return True

    def cut_everything():
        calls.append("all")
        return {"dc:CH1": "off", "dc:CH2": "off", "laser:808": "off", "laser:jasper": "off"}

    monkeypatch.setattr(leases, "safe_action", record)
    monkeypatch.setattr(thermal_guard, "_cut_everything", cut_everything)
    yield calls
    thermal_guard.stop()
