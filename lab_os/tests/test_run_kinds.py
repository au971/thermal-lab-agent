from types import SimpleNamespace

import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

from database import Base
import models  # noqa: F401 - register ORM tables
from models import ExperimentRunDB
from automation.runs import service as experiment_runs
from automation import loop_runs, protocol_runs


@pytest.fixture
def run_db(tmp_path, monkeypatch):
    engine = create_engine(
        f"sqlite:///{tmp_path / 'run_kinds.db'}", connect_args={"check_same_thread": False}
    )
    Base.metadata.create_all(bind=engine)
    Session = sessionmaker(bind=engine)
    for module in (experiment_runs, loop_runs, protocol_runs):
        monkeypatch.setattr(module, "SessionLocal", Session)
    yield Session
    engine.dispose()


def _loop_record(Session, status="running"):
    state = loop_runs.start_loop_run(
        "loop_20261207_120000",
        {"kind": "autonomous_loop", "name": "Loop 1 round", "rounds": [{"cam": "cam2"}]},
    )
    if status != "running":
        loop_runs.finish_loop_run("loop_20261207_120000", status, "done")
    return state


PROTOCOL_ID = "protocol_20261207_120001"


def _protocol_record(status="running"):
    protocol_runs.start(PROTOCOL_ID, "Protocol", "lab.record('x', 1)", [], {})
    if status != "running":
        protocol_runs.finish(PROTOCOL_ID, status, "done")


def test_loop_record_participates_in_the_single_executor_check(run_db):
    _loop_record(run_db)
    with pytest.raises(experiment_runs.RunConflict, match="Another experiment"):
        experiment_runs.propose_steady_state("cam2")


def test_cancel_routes_a_running_loop_to_its_engine(run_db, monkeypatch):
    from automation import loop as loop_engine
    monkeypatch.setattr(loop_engine, "stop", lambda io: True)
    monkeypatch.setattr("services.loop_io.LabOsLoopIo", lambda video: SimpleNamespace())
    _loop_record(run_db)

    state = experiment_runs.cancel("loop_20261207_120000")
    assert state["status"] == "running"
    assert state["kind"] == "autonomous_loop"


def test_cancel_routes_a_running_protocol_to_its_runner_and_the_controller(run_db, monkeypatch):
    from automation import controller
    stopped, requested = [], []
    monkeypatch.setattr(controller, "stop_control", lambda: stopped.append(True) or {"status": "stopping"})
    monkeypatch.setattr(protocol_runs, "request_stop", lambda run_id: requested.append(run_id) or True)
    _protocol_record()

    state = experiment_runs.cancel(PROTOCOL_ID)
    assert stopped == [True] and requested == [PROTOCOL_ID]
    assert state["kind"] == "protocol"


def test_retry_rejects_non_spec_kinds(run_db):
    _loop_record(run_db, status="succeeded")
    with pytest.raises(experiment_runs.RunConflict, match="cannot be retried"):
        experiment_runs.retry("loop_20261207_120000")

    _protocol_record(status="succeeded")
    with pytest.raises(experiment_runs.RunConflict, match="cannot be retried"):
        experiment_runs.retry(PROTOCOL_ID)


def test_delete_removes_only_the_record_for_non_spec_kinds(run_db):
    _loop_record(run_db, status="succeeded")
    assert experiment_runs.delete("loop_20261207_120000")["status"] == "deleted"
    with run_db() as db:
        assert db.get(ExperimentRunDB, "loop_20261207_120000") is None


def test_project_runs_filters_by_kind_and_limit(run_db):
    _loop_record(run_db, status="succeeded")
    _protocol_record(status="succeeded")

    loop_rows = experiment_runs.project_runs(kind="autonomous_loop")
    assert [row["run_id"] for row in loop_rows] == ["loop_20261207_120000"]
    assert loop_rows[0]["kind"] == "autonomous_loop"

    protocol_rows = experiment_runs.project_runs(kind="protocol", status="succeeded")
    assert [row["run_id"] for row in protocol_rows] == [PROTOCOL_ID]
    assert len(experiment_runs.project_runs(limit=1)) == 1


def test_project_runs_searches_science_and_reason(run_db):
    _loop_record(run_db, status="succeeded")
    experiment_runs.annotate_science(
        "loop_20261207_120000", {"hypothesis": "steady hold is repeatable"},
    )
    assert len(experiment_runs.project_runs(query="repeatable")) == 1
    assert experiment_runs.project_runs(query="not-present") == []


def test_project_runs_exposes_parent_run_id(run_db):
    loop_runs.start_loop_run(
        "loop_child", {"kind": "autonomous_loop", "name": "Child",
                       "rounds": [{"cam": "cam2"}],
                       "parent_run_id": "protocol_parent"},
    )
    rows = experiment_runs.project_runs(kind="autonomous_loop")
    assert rows[0]["parent_run_id"] == "protocol_parent"


def test_recover_marks_loop_and_protocol_records_interrupted(run_db):
    _loop_record(run_db)
    with run_db() as db:   # a second in-flight record (bypassing the executor check)
        db.add(ExperimentRunDB(run_id=PROTOCOL_ID, status="running", created_at="2026-12-07",
                               state={"run_id": PROTOCOL_ID, "kind": "protocol", "status": "running",
                                      "phase": "running", "plan": {"kind": "protocol"}}))
        db.commit()

    experiment_runs.recover_interrupted()

    with run_db() as db:
        loop_state = db.get(ExperimentRunDB, "loop_20261207_120000").state
        target_state = db.get(ExperimentRunDB, PROTOCOL_ID).state
    assert loop_state["status"] == "interrupted"
    assert "autonomous loop" in loop_state["reason"]
    assert target_state["status"] == "interrupted"
    assert "agent protocol" in target_state["reason"]
