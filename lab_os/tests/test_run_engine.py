"""Acceptance for the single run engine.

Every experiment shape — the five recipes, calibration, agent code and a
saved skill — is submitted through ``POST /api/protocols/run`` and recorded
as one ``kind=protocol`` run. A campaign candidate runs the same way, and its
measurements come from the protocol's spec child. The old bypass routes are
gone from the application.
"""

import time

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

from api import routes_experiment_runs, routes_protocols
from automation import protocol_runs
from automation.runs import service as runs
from database import Base
import models  # noqa: F401 - register ORM tables
from models import ExperimentRunDB

SPEC_CHILD = "20260101_020202"


class ChildProvider:
    """Hardware-free provider: every capability returns a linked child run."""

    def __init__(self, **kwargs):
        self.kwargs = kwargs

    def read(self, capability, **kwargs):
        return {"value": 25.0, "valid": True}

    def ensure(self, condition, **kwargs):
        return {"checked": True}

    def wait(self, seconds):
        return None

    def record(self, entry):
        return None

    def controlled_heat(self, **kwargs):
        return {"run_id": "20260101_010101", "final_temp": 40.0}

    def calibrate(self, **kwargs):
        return {"run_id": "20260101_030303", "profile_candidate": {"fit_valid": True}}

    def run_spec(self, **kwargs):
        return {"run_id": SPEC_CHILD, "status": "succeeded", "kind": "spec",
                "campaign_id": kwargs.get("campaign_id")}

    def run_loop(self, **kwargs):
        return {"run_id": "loop_20260101_040404", "status": "succeeded"}

    def run_steady_state(self, **kwargs):
        return {"run_id": "20260101_050505", "status": "succeeded"}

    def stop_requested(self):
        return False

    def checkpoint(self):
        return {"skipped": False}

    def variable(self, name, default=None):
        return default

    def summary(self):
        return {}


@pytest.fixture
def engine_db(tmp_path, monkeypatch):
    engine = create_engine(
        f"sqlite:///{tmp_path / 'engine.db'}", connect_args={"check_same_thread": False}
    )
    Base.metadata.create_all(bind=engine)
    Session = sessionmaker(bind=engine)
    monkeypatch.setattr(protocol_runs, "SessionLocal", Session)
    monkeypatch.setattr(runs, "SessionLocal", Session)
    monkeypatch.setattr(protocol_runs, "ProtocolCapabilityProvider", ChildProvider)
    # The spec recipe is checked before its run exists: it needs a real plan
    # and the heater resistance range, as on the lab machine.
    from models import PlanDB
    with Session() as db:
        db.add(PlanDB(plan_id="plan_1", name="plan_1", created_by="test"))
        db.commit()
    monkeypatch.setattr(runs, "get_config", lambda key, default=None:
                        [23, 32] if key == "thermal_heater_resistance_ohm" else default)
    yield Session
    engine.dispose()


@pytest.fixture
def client(engine_db):
    app = FastAPI()
    app.include_router(routes_protocols.router)
    app.include_router(routes_experiment_runs.router)
    with TestClient(app) as test_client:
        yield test_client


def _wait_terminal(Session, run_id, timeout=5.0):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        with Session() as db:
            row = db.get(ExperimentRunDB, run_id)
            if row is not None and row.status in ("succeeded", "failed", "cancelled", "interrupted"):
                return row.state
        time.sleep(0.02)
    raise AssertionError(f"{run_id} did not finish")


SHAPES = [
    ({"recipe": {"shape": "target", "params": {"target_c": 40, "max_power_w": 6, "cam_id": "cam2"}}},
     "lab.controlled_heat", "target"),
    ({"recipe": {"shape": "spec", "params": {
        "steps": [{"type": "wait", "until": {"max_sec": 1}}],
        "safety": {"max_power_w": 6}, "cam_id": "cam2", "plan_id": "plan_1"}}},
     "lab.run_spec", "spec"),
    ({"recipe": {"shape": "loop", "params": {
        "rounds": [{"cam": "cam2", "heat_sec": 1, "cool_sec": 1}],
        "hardware": "dc", "plan_id": "plan_1", "voltage": 14, "current": 0.8}}},
     "lab.run_loop", "loop"),
    ({"recipe": {"shape": "timed", "params": {"heat_sec": 1, "cool_sec": 1, "cam_id": "cam2",
                                              "voltage": 14, "current": 0.8}}},
     "lab.run_loop", "loop"),
    ({"recipe": {"shape": "steady", "params": {}}}, "lab.run_steady_state", "steady_state"),
    ({"recipe": {"shape": "calibrate", "params": {"cam_id": "cam2", "power_w": 4}}},
     "lab.calibrate", "calibration"),
    ({"source": "lab.record('t', lab.read('temperature', cam_id='cam2')['value'])"},
     "lab.record", None),
    ({"source": "lab.record('x', lab.variable('x', 1))", "skill": "sweep",
      "variables": {"x": 2}}, "lab.variable", None),
]


@pytest.mark.parametrize("body,marker,link_kind", SHAPES,
                         ids=["target", "spec", "loop", "timed", "steady", "calibrate", "code", "skill"])
def test_every_shape_is_one_protocol_run(client, engine_db, body, marker, link_kind):
    response = client.post("/api/protocols/run", json={"name": "Shape", **body})
    assert response.status_code == 202, response.text
    state = _wait_terminal(engine_db, response.json()["run_id"])
    assert state["kind"] == "protocol"
    assert state["status"] == "succeeded", state.get("reason")
    assert marker in state["plan"]["source"]
    if link_kind:
        assert [link["kind"] for link in state["linked_runs"]] == [link_kind]
    listed = client.get("/api/experiment-runs?kind=protocol").json()
    assert [row["run_id"] for row in listed] == [state["run_id"]]


def test_a_recorded_run_awaiting_approval_is_a_protocol_too(client, engine_db):
    response = client.post("/api/protocols/run", json={
        "recipe": {"shape": "target", "params": {"target_c": 40, "max_power_w": 6}},
        "auto_approve": False,
    })
    assert response.json()["status"] == "awaiting_approval"
    with engine_db() as db:
        state = db.get(ExperimentRunDB, response.json()["run_id"]).state
    assert state["kind"] == "protocol" and state["status"] == "awaiting_approval"


def test_campaign_candidate_runs_as_a_protocol_with_a_spec_child(engine_db):
    cfg = {
        "name": "Campaign candidate", "cam_id": "cam2", "channel": "CH1", "plan_id": "plan_1",
        "steps": [{"type": "hold_power", "power_w": 2, "until": {"max_sec": 10}}],
        "safety": {"max_power_w": 6}, "max_total_sec": 60,
        "campaign_id": "camp_1", "candidate_id": "c0001", "request_id": "camp_1:c0001",
    }
    started = runs.start_candidate(cfg)
    assert started["kind"] == "protocol"
    assert started["plan"]["campaign_id"] == "camp_1"
    assert started["plan"]["candidate_id"] == "c0001"
    assert "campaign_id='camp_1'" in started["plan"]["source"]
    finished = _wait_terminal(engine_db, started["run_id"])
    assert finished["linked_runs"] == [{"kind": "spec", "run_id": SPEC_CHILD}]

    # Retransmitting the same request returns the same protocol run.
    assert runs.start_candidate(cfg)["run_id"] == started["run_id"]

    # Metrics come from the spec child when it exists.
    with engine_db() as db:
        db.add(ExperimentRunDB(run_id=SPEC_CHILD, status="succeeded", created_at="2026-01-01",
                               state={"run_id": SPEC_CHILD, "kind": "spec", "status": "succeeded",
                                      "plan": {"campaign_id": "camp_1"}}))
        db.commit()
    assert runs.candidate_result(finished)["run_id"] == SPEC_CHILD
    # A non-protocol state passes through unchanged.
    assert runs.candidate_result({"kind": "spec", "run_id": "x"}) == {"kind": "spec", "run_id": "x"}


def test_the_bypass_routes_are_gone():
    from main import app

    paths = set(app.openapi()["paths"])
    assert "/api/protocols/run" in paths
    for removed in ("/api/temp-control/start", "/api/experiment-runs/spec",
                    "/api/experiment-runs/steady-state"):
        assert removed not in paths
