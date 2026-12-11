import time

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

from api import routes_protocols
from api import routes_experiment_runs
from automation.runs import service as experiment_runs
from automation import protocol_runs
from database import Base
import models  # noqa: F401 - register ORM tables
from models import ExperimentRunDB


class FakeProvider:
    def __init__(self, **kwargs):
        self.kwargs = kwargs
        self.entries = []

    def read(self, capability, **kwargs):
        return {"value": 25.0, "valid": True}

    def ensure(self, condition, **kwargs):
        return {"checked": True}

    def wait(self, seconds):
        return None

    def record(self, entry):
        self.entries.append(entry)

    def controlled_heat(self, **kwargs):
        return {"final_temp": 40.0, "data_quality": 1.0}

    def expose_laser(self, **kwargs):
        return {"dry_run": True}

    def capture(self, camera_id, label=None):
        return {"captured": True}

    def stop_requested(self):
        return False

    def checkpoint(self):
        return {"skipped": False}

    def variable(self, name, default=None):
        control = self.kwargs.get("control") or {}
        return (control.get("variables") or {}).get(name, default)

    def summary(self):
        return {"fake": True}


@pytest.fixture
def protocol_db(tmp_path, monkeypatch):
    engine = create_engine(
        f"sqlite:///{tmp_path / 'protocols.db'}", connect_args={"check_same_thread": False}
    )
    Base.metadata.create_all(bind=engine)
    Session = sessionmaker(bind=engine)
    monkeypatch.setattr(protocol_runs, "SessionLocal", Session)
    monkeypatch.setattr(experiment_runs, "SessionLocal", Session)
    yield Session
    engine.dispose()


@pytest.fixture
def client(protocol_db, monkeypatch):
    monkeypatch.setattr(protocol_runs, "ProtocolCapabilityProvider", FakeProvider)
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
    raise AssertionError("protocol did not finish")


def test_protocol_route_records_observations(client, protocol_db, monkeypatch):
    events = []
    from core import events as ui_events
    monkeypatch.setattr(ui_events, "broadcast_event",
                        lambda action, payload: events.append((action, payload)))
    import services.agent_notify as agent_notify
    monkeypatch.setattr(agent_notify, "notify_run_event", lambda *args: False)
    response = client.post("/api/protocols/run", json={
        "name": "Branch test",
        "source": 'lab.controlled_heat(target_c=40, max_power_w=6)\nlab.record("answer", 42)\n',
        "devices": [],
        "safety": {},
    })
    assert response.status_code == 202
    run_id = response.json()["run_id"]
    state = _wait_terminal(protocol_db, run_id)
    assert state["kind"] == "protocol"
    assert state["status"] == "succeeded"
    assert any(item.get("name") == "answer" and item.get("value") == 42
               for item in state["observations"])
    deadline = time.monotonic() + 4.0
    while not events and time.monotonic() < deadline:
        time.sleep(0.02)
    assert any(action == "run_event" and payload.get("event") == "finished"
               for action, payload in events)


def test_protocol_route_records_science_and_annotation(client, protocol_db):
    response = client.post("/api/protocols/run", json={
        "name": "Science",
        "source": 'lab.science(hypothesis="repeatable", decision="accept")\nlab.record("x", 1)\n',
    })
    run_id = response.json()["run_id"]
    state = _wait_terminal(protocol_db, run_id)
    assert state["science"]["hypothesis"] == "repeatable"

    annotated = client.post(
        f"/api/experiment-runs/{run_id}/science",
        json={"uncertainty": "0.4 °C", "next": "repeat at 45 °C"},
    )
    assert annotated.status_code == 200
    body = annotated.json()
    assert body["science"]["hypothesis"] == "repeatable"
    assert body["science"]["uncertainty"] == "0.4 °C"
    assert "events" not in body  # a run record carries no event list
    history = client.get(f"/api/experiment-runs/{run_id}/events").json()
    assert [event["type"] for event in history["events"]][0] == "started"
    assert any(event["type"] == "science" for event in history["events"])
    assert history["total"] == len(history["events"])
    assert client.get(f"/api/experiment-runs/{run_id}").json()["events"] == history["events"]


def test_protocol_science_lands_in_the_lab_notebook(client, protocol_db):
    from services import lab_notes

    response = client.post("/api/protocols/run", json={
        "name": "Notebook",
        "source": 'lab.decide("accept", "plate held 45 °C", confidence=0.8)\n',
    })
    run_id = response.json()["run_id"]
    _wait_terminal(protocol_db, run_id)
    deadline = time.monotonic() + 2
    while not lab_notes.search(run_id=run_id) and time.monotonic() < deadline:
        time.sleep(0.02)
    [note] = lab_notes.search(run_id=run_id)
    assert (note["source"], note["title"], note["conclusion"], note["confidence"]) == (
        "protocol", "Notebook", "accept: plate held 45 °C", 0.8)

    client.post(f"/api/experiment-runs/{run_id}/science", json={"next": "repeat at 50 °C"})
    [updated] = lab_notes.search(run_id=run_id)
    assert updated["id"] == note["id"]
    assert updated["conclusion"].endswith("next: repeat at 50 °C")


def test_protocol_route_passes_skill_variables(client, protocol_db):
    response = client.post("/api/protocols/run", json={
        "name": "Variable skill",
        "source": 'lab.record("target", lab.variable("target_c", 1))\n',
        "variables": {"target_c": 55},
    })
    run_id = response.json()["run_id"]
    state = _wait_terminal(protocol_db, run_id)
    assert state["observations"][0]["value"] == 55


def test_protocol_route_rejects_unsafe_source(client, protocol_db):
    response = client.post("/api/protocols/run", json={"source": "import os\n"})
    assert response.status_code == 422
    with protocol_db() as db:
        assert not list(db.query(ExperimentRunDB).all())


def test_protocol_control_updates_variables_and_pause(protocol_db):
    protocol_runs.register("protocol_ctl")
    protocol_runs.start("protocol_ctl", "Ctl", "lab.record('x',1)", [], {})
    assert protocol_runs.request_modify("protocol_ctl", {"target_c": 55})
    control = protocol_runs.control_for("protocol_ctl")
    assert control["variables"]["target_c"] == 55
    assert protocol_runs.request_pause("protocol_ctl")
    assert control["pause"].is_set()
    assert protocol_runs.request_resume("protocol_ctl")
    assert not control["pause"].is_set()
    assert protocol_runs.request_skip("protocol_ctl")
    assert control["skip"].is_set()
    protocol_runs.clear("protocol_ctl")


def test_protocol_route_respects_the_single_executor(client, protocol_db):
    protocol_runs.start("protocol_busy", "Busy", "lab.record('x',1)", [], {})
    response = client.post("/api/protocols/run", json={"source": "lab.record('x', 1)"})
    assert response.status_code == 409


def test_protocol_route_records_linked_controller_runs(client, protocol_db, monkeypatch):
    class LinkedProvider(FakeProvider):
        def controlled_heat(self, **kwargs):
            return {"run_id": "20260101_010101", "final_temp": 40.0}

    monkeypatch.setattr(protocol_runs, "ProtocolCapabilityProvider", LinkedProvider)
    response = client.post("/api/protocols/run", json={
        "source": 'run = lab.controlled_heat(target_c=40, max_power_w=6)\n',
    })
    state = _wait_terminal(protocol_db, response.json()["run_id"])
    link = {"kind": "target", "run_id": "20260101_010101"}
    assert state["linked_runs"] == [link]
    assert state["outcome"]["runs"] == [link]


def test_protocol_route_compiles_a_recipe(client, protocol_db):
    response = client.post("/api/protocols/run", json={
        "name": "Target recipe",
        "recipe": {"shape": "target",
                   "params": {"target_c": 40, "max_power_w": 6, "cam_id": "cam2"}},
    })
    assert response.status_code == 202
    state = _wait_terminal(protocol_db, response.json()["run_id"])
    assert "lab.controlled_heat" in state["plan"]["source"]
    assert state["observations"][0]["name"] == "controlled_heat"


def test_protocol_route_rejects_a_bad_recipe(client, protocol_db):
    response = client.post("/api/protocols/run", json={
        "recipe": {"shape": "target", "params": {}},
    })
    assert response.status_code == 422


def test_protocol_notify_session_false_skips_the_wake(client, protocol_db, monkeypatch):
    import services.agent_notify as agent_notify
    calls = []
    monkeypatch.setattr(agent_notify, "notify_run_event",
                        lambda *args: calls.append(args) or True)
    response = client.post("/api/protocols/run", json={
        "source": 'lab.record("x", 1)',
        "session_id": "web-test",
        "notify_session": False,
    })
    state = _wait_terminal(protocol_db, response.json()["run_id"])
    assert state["status"] == "succeeded"
    assert state["plan"]["notify_session"] is False
    assert calls == []


def test_read_only_protocols_do_not_wake_the_session(client, protocol_db, monkeypatch):
    import services.agent_notify as agent_notify
    calls = []
    monkeypatch.setattr(agent_notify, "notify_run_event",
                        lambda *args: calls.append(args) or True)

    quiet = client.post("/api/protocols/run", json={
        "source": 'lab.record("x", 1)',
        "session_id": "web-test",
    })
    state = _wait_terminal(protocol_db, quiet.json()["run_id"])
    assert state["plan"]["read_only"] is True
    assert calls == []

    acting = client.post("/api/protocols/run", json={
        "source": 'run = lab.controlled_heat(target_c=40, max_power_w=6)',
        "session_id": "web-test",
    })
    _wait_terminal(protocol_db, acting.json()["run_id"])
    assert len(calls) == 1


def test_protocol_submission_is_idempotent(client, protocol_db):
    payload = {"source": 'lab.record("x", 1)', "submission_id": "sub-1"}
    first = client.post("/api/protocols/run", json=payload)
    assert first.status_code == 202
    run_id = first.json()["run_id"]
    _wait_terminal(protocol_db, run_id)

    second = client.post("/api/protocols/run", json=payload)
    assert second.status_code == 202
    assert second.json()["run_id"] == run_id
    assert second.json().get("idempotent") is True
    with protocol_db() as db:
        assert db.query(ExperimentRunDB).count() == 1

    conflict = client.post("/api/protocols/run", json={
        "source": 'lab.record("y", 2)', "submission_id": "sub-1"})
    assert conflict.status_code == 409
    # A different task id or approval mode is a different submission.
    assert client.post("/api/protocols/run", json={
        "source": 'lab.record("x", 1)', "submission_id": "sub-1",
        "task_id": "other"}).status_code == 409
    assert client.post("/api/protocols/run", json={
        "source": 'lab.record("x", 1)', "submission_id": "sub-1",
        "auto_approve": False}).status_code == 409


def test_concurrent_duplicate_submissions_start_one_run(client, protocol_db):
    from concurrent.futures import ThreadPoolExecutor
    payload = {"source": 'lab.record("x", 1)', "submission_id": "sub-concurrent"}

    def post(_):
        return client.post("/api/protocols/run", json=payload).json()

    with ThreadPoolExecutor(max_workers=2) as pool:
        results = list(pool.map(post, range(2)))
    assert len({result["run_id"] for result in results}) == 1
    with protocol_db() as db:
        assert db.query(ExperimentRunDB).count() == 1


def test_pending_protocol_submission_is_idempotent(client, protocol_db):
    payload = {"source": 'lab.record("x", 1)', "submission_id": "sub-2",
               "auto_approve": False}
    first = client.post("/api/protocols/run", json=payload).json()
    second = client.post("/api/protocols/run", json=payload).json()
    assert first["run_id"] == second["run_id"]
    assert first["status"] == "awaiting_approval"
    assert second["status"] == "awaiting_approval"
    with protocol_db() as db:
        assert db.query(ExperimentRunDB).count() == 1


def test_protocol_route_records_the_task_id(client, protocol_db):
    response = client.post("/api/protocols/run", json={
        "source": 'lab.record("x", 1)',
        "task_id": "loss-45c",
    })
    state = _wait_terminal(protocol_db, response.json()["run_id"])
    assert state["plan"]["task_id"] == "loss-45c"


def test_protocol_route_records_the_request_title_and_lists_it(client, protocol_db):
    # Activity names a request's group after the operator's message.
    from automation.runs import service as runs

    response = client.post("/api/protocols/run", json={
        "source": 'lab.record("x", 1)',
        "task_id": "req-turn-1",
        "task_title": "  找出最小功率 \n 最多 4 次 ",
        "session_id": "web-abc",
    })
    run_id = response.json()["run_id"]
    state = _wait_terminal(protocol_db, run_id)
    assert state["plan"]["task_title"] == "找出最小功率 最多 4 次"
    listed = next(item for item in runs.project_runs() if item["run_id"] == run_id)
    assert (listed["task_id"], listed["task_title"], listed["session_id"]) == (
        "req-turn-1", "找出最小功率 最多 4 次", "web-abc")


def test_protocol_prepares_for_approval_and_then_runs(client, protocol_db):
    response = client.post("/api/protocols/run", json={
        "name": "Approve me",
        "source": 'lab.record("x", 1)\n',
        "auto_approve": False,
    })
    assert response.status_code == 202
    body = response.json()
    assert body["status"] == "awaiting_approval"
    run_id = body["run_id"]
    with protocol_db() as db:
        row = db.get(ExperimentRunDB, run_id)
    assert row.status == "awaiting_approval"
    assert row.state["kind"] == "protocol"
    assert row.state["plan"]["source"] == 'lab.record("x", 1)\n'
    assert protocol_runs.event_for(run_id) is None

    approved = client.post(f"/api/experiment-runs/{run_id}/approve")
    assert approved.status_code == 202
    state = _wait_terminal(protocol_db, run_id)
    assert state["status"] == "succeeded"
    assert state["observations"][0]["value"] == 1


def test_pending_protocol_blocks_a_second_run_and_can_be_withdrawn(client, protocol_db):
    pending = client.post("/api/protocols/run", json={
        "source": 'lab.record("x", 1)\n', "auto_approve": False,
    }).json()
    assert client.post("/api/protocols/run", json={
        "source": "lab.record('x', 1)"}).status_code == 409
    withdrawn = client.post(f"/api/experiment-runs/{pending['run_id']}/withdraw")
    assert withdrawn.status_code == 200
    assert withdrawn.json()["status"] == "cancelled"
    started = client.post("/api/protocols/run", json={"source": "lab.record('x', 1)"})
    assert started.status_code == 202
    _wait_terminal(protocol_db, started.json()["run_id"])


def test_a_spec_recipe_with_a_bad_step_is_refused_before_a_run_exists(client, protocol_db):
    # Regression: "step 1: hold_temp needs target_c" became a Failed run.
    response = client.post("/api/protocols/run", json={
        "name": "Staged", "recipe": {"shape": "spec", "params": {
            "steps": [{"type": "hold_temp", "until": {"max_sec": 30}}],
            "safety": {"max_power_w": 6}, "cam_id": "cam2", "plan_id": "plan_1"}},
        "devices": [], "safety": {},
    })
    assert response.status_code == 422
    assert "hold_temp needs target_c" in response.json()["detail"]["errors"][0]
    with protocol_db() as db:
        assert db.query(ExperimentRunDB).count() == 0
