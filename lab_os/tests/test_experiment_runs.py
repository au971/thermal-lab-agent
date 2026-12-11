import csv
import math
from tests.run_proposal_routes import router as proposal_router
from pathlib import Path
from threading import Event
from time import monotonic, sleep
from types import SimpleNamespace
from unittest.mock import Mock

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

from api.routes_experiment_runs import router
from database import Base
from models import ExperimentRunDB, PlanDB
from automation.runs import executor
from automation.runs import service as runs
from automation import campaigns
from services.steady_state_analysis import evaluate_steady_state
from automation.control import preflight as control_preflight
from automation.control import runtime as control_runtime


GOAL = {"target_c": 40, "max_power_w": 6, "max_temp_c": 60, "cam_id": "cam2",
        "profile_name": "copper_plate_A"}
OFF = {"state": "off", "voltage_v": 0.0, "current_a": 0.0}


@pytest.fixture
def lab(tmp_path, monkeypatch):
    engine = create_engine(f"sqlite:///{tmp_path / 'runs.db'}")
    Base.metadata.create_all(engine)
    Session = sessionmaker(bind=engine)
    monkeypatch.setattr(runs, "SessionLocal", Session)
    monkeypatch.setattr(campaigns, "SessionLocal", Session)
    with Session() as db:
        db.add(PlanDB(plan_id="copper", name="copper", created_by="test"))
        db.commit()
    from automation.runs import executor
    monkeypatch.setattr(executor, "_cancel_events", {})
    monkeypatch.setattr(control_runtime, "DATA_DIR", str(tmp_path))
    # Tests must never start a real Lab OS monitor on the hardware cameras.
    monkeypatch.setattr(
        control_runtime.lab_os_client, "start_monitor",
        lambda **kwargs: {"plan_name": "copper", "plan_id": "copper", "batch_id": "monitor-batch"},
    )
    monkeypatch.setattr(
        control_runtime.lab_os_client, "stop_monitor",
        lambda: {"status": "success"},
    )
    app = FastAPI()
    app.include_router(proposal_router)
    app.include_router(router)
    yield app
    engine.dispose()


def _wait_for(client, run_id, predicate):
    deadline = monotonic() + 4
    while monotonic() < deadline:
        state = client.get(f"/api/experiment-runs/{run_id}").json()
        if predicate(state):
            return state
        sleep(0.01)
    pytest.fail(f"Run did not reach the expected state: {state}")


def _fake_controller(*, started, allow_finish, calls, readback=OFF, temp_drift=0.0):
    def execute(spec, observer):
        calls.append(spec)
        path = Path(control_runtime.DATA_DIR) / observer.run_id / "samples.csv"
        path.parent.mkdir()
        with path.open("w", newline="", encoding="utf-8") as f:
            writer = csv.writer(f)
            writer.writerow(["step_type", "elapsed_s", "temp_c", "power_w", "valid_temperature"])
            observer.started(path)
            for t in range(0, 60, 4):
                writer.writerow(["wait", t, 29.3, 0.0, 1])
            observer.phase("hold_temp")
            for t in range(210, 721, 4):
                writer.writerow(["hold_temp", t, 40 + (t - 720) * temp_drift, 0.9, 1])
            observer.sample({"elapsed": 718, "temp": 40.0, "power": 0.9, "v_meas": 4.5,
                             "i_meas": 0.2, "step_type": "hold_temp"}, True, True)
        started.set()
        assert allow_finish.wait(4)
        reason = "stopped by user" if observer.cancel_event.is_set() else "completed"
        observer.finished({"stop_reason": reason, "max_temp": 40.2}, readback)

    return execute


def test_approval_and_progress_survive_a_disconnected_client(lab, monkeypatch):
    started, allow_finish = Event(), Event()
    calls = []
    monkeypatch.setattr(runs.temperature, "start_spec",
                        _fake_controller(started=started, allow_finish=allow_finish, calls=calls))

    with TestClient(lab) as first:
        pending = first.post("/api/experiment-runs/steady-state", json={**GOAL, "request_id": "goal-1"})
        assert pending.status_code == 201
        run_id = pending.json()["run_id"]
        assert pending.json()["status"] == "awaiting_approval"
        assert first.post("/api/experiment-runs/steady-state", json={**GOAL, "request_id": "goal-1"}).json()["run_id"] == run_id
        assert calls == []
        assert first.post(f"/api/experiment-runs/{run_id}/approve").status_code == 202
        assert first.post(f"/api/experiment-runs/{run_id}/approve").status_code == 202

    try:
        assert started.wait(4)
        with TestClient(lab) as reopened:
            current = reopened.get("/api/experiment-runs/latest").json()
            assert current["run_id"] == run_id
            assert current["status"] == "running"
            assert current["phase"] == "hold_temp"
            assert current["latest"]["temp_c"] == 40
            assert current["output"]["state"] == "on"
            assert len(calls) == 1
            assert calls[0]["safety"]["max_temp_c"] == 48
            assert calls[0]["safety"]["max_voltage_v"] * calls[0]["safety"]["max_current_a"] <= 6

            allow_finish.set()
            final = _wait_for(reopened, run_id, lambda state: state["status"] == "succeeded")
            assert final["outcome"]["mean_power_w"] == pytest.approx(0.9)
            assert final["outcome"]["loss_w_per_k"] == pytest.approx(0.9 / 10.7, abs=0.001)
            assert final["outcome"]["criteria"]
            assert final["output"]["state"] == "off"
            data = reopened.get(final["data_url"])
            assert data.status_code == 200
            assert "hold_temp" in data.text

            assert final["campaign_id"] is None
            assert campaigns.list_campaigns() == []
    finally:
        allow_finish.set()


@pytest.mark.parametrize(("drift", "readback", "message"), [
    (0.007, OFF, "steady"),
    (0.0, {"state": "unknown", "voltage_v": None, "current_a": None}, "OFF could not be confirmed"),
])
def test_incomplete_result_has_reason_and_explicit_output(lab, monkeypatch, drift, readback, message):
    finish = Event()
    finish.set()
    monkeypatch.setattr(runs.temperature, "start_spec", _fake_controller(
        started=Event(), allow_finish=finish, calls=[], readback=readback, temp_drift=drift,
    ))
    with TestClient(lab) as client:
        created = client.post("/api/experiment-runs/steady-state", json=GOAL).json()
        run_id = created["run_id"]
        client.post(f"/api/experiment-runs/{run_id}/approve")
        final = _wait_for(client, run_id, lambda state: state["status"] == "incomplete")
        assert final["reason"]
        assert message.lower() in final["reason"].lower() or (drift and not final["outcome"]["steady"])
        assert final["output"]["state"] == readback["state"]
        assert client.get(final["data_url"]).status_code == 200


def test_restart_marks_a_run_interrupted_without_energizing(lab, monkeypatch):
    def unexpected_start(*_args, **_kwargs):
        pytest.fail("a restart must not start a controller")

    monkeypatch.setattr(runs.temperature, "start_spec", unexpected_start)
    with TestClient(lab) as client:
        run_id = client.post("/api/experiment-runs/steady-state", json=GOAL).json()["run_id"]
        runs._update(run_id, status="running", phase="hold_temp", output={"state": "on"})
        runs.recover_interrupted()
        final = client.get("/api/experiment-runs/latest").json()
        assert final["run_id"] == run_id
        assert final["status"] == "interrupted"
        assert final["output"]["state"] == "unknown"
        assert "restart" in final["reason"].lower()
        assert final["campaign_id"] is None


def test_cancel_pending_and_reject_out_of_scope_goals(lab):
    with TestClient(lab) as client:
        assert client.post("/api/experiment-runs/steady-state", json={**GOAL, "max_power_w": 7}).status_code == 422
        run_id = client.post("/api/experiment-runs/steady-state", json=GOAL).json()["run_id"]
        assert client.post(f"/api/experiment-runs/{run_id}/cancel").json()["status"] == "cancelled"
        assert client.post(f"/api/experiment-runs/{run_id}/approve").json()["status"] == "cancelled"


def test_controller_uses_one_sample_stream_and_stops_on_hot_readback(lab, monkeypatch, thermal_profile):
    thermal_profile()
    temperature = runs.temperature
    now = 0.0
    stopped = False

    def tick(seconds):
        nonlocal now
        now += seconds

    def set_stop(value):
        nonlocal stopped
        stopped = value

    monkeypatch.setattr(control_runtime, "time", SimpleNamespace(time=lambda: now, monotonic=lambda: now))
    monkeypatch.setattr(control_runtime, "_stop_event", SimpleNamespace(
        clear=lambda: set_stop(False), set=lambda: set_stop(True), is_set=lambda: stopped,
        wait=lambda timeout: tick(timeout) or stopped,
    ))
    monkeypatch.setattr(control_runtime, "_state", {**temperature.get_status(), "running": False})
    monkeypatch.setattr(control_preflight, "_preflight", lambda _cfg: 29.3)
    monkeypatch.setattr(control_runtime, "_probe_resistance", lambda *_args: 27.0)
    monkeypatch.setattr(control_runtime, "_read_temp", lambda *_a, **_k: 48.2 if now >= 80 else 29.3)

    power = Mock(active=runs.power_ctrl.active)
    power.is_connected.return_value = True
    supply = ["0.0", "0.0", False]
    power.read_hardware_params.side_effect = lambda _channel: supply
    power.read_verified_hardware_params.side_effect = lambda _channel: supply

    def write(_channel, voltage, current, on):
        supply[:] = [str(min(voltage, current * 27) if on else 0), str(current if on else 0), on]

    power.write_channel_params.side_effect = write
    monkeypatch.setattr(control_runtime, "power_ctrl", power)
    with TestClient(lab) as client:
        run_id = client.post("/api/experiment-runs/steady-state", json=GOAL).json()["run_id"]
        client.post(f"/api/experiment-runs/{run_id}/approve")
        final = _wait_for(client, run_id, lambda state: state["status"] == "incomplete")
        assert final["reason"] == "over-temperature 48.2 °C"
        assert final["output"]["state"] == "off"
        data = client.get(final["data_url"])
        latest = list(csv.DictReader(data.text.splitlines()))[-1]
        assert latest["step_type"] == final["latest"]["phase"]
        assert float(latest["temp_c"]) == final["latest"]["temp_c"]
        assert float(latest["power_w"]) == final["latest"]["power_w"]
        writes = [call.args for call in power.write_channel_params.call_args_list]
        assert any(on for _, _, _, on in writes)
        assert all(voltage * current <= 2 for _, voltage, current, on in writes if on)
        assert writes[-1] == ("CH1", 0, 0, False)


@pytest.mark.parametrize(("mode", "reason"), [("jump", "Mean temperature"), ("gap", "gap")])
def test_hold_requires_continuity_across_windows(mode, reason):
    rows = [
        {"phase": "hold_temp", "elapsed_sec": t,
         "temp_c": (39.52 if t <= 120 else 40.48) if mode == "jump" else 40,
         "power_w": 0.9, "valid": mode != "gap" or t <= 108 or t >= 132}
        for t in range(0, 241, 4)
    ]
    if mode == "gap":
        rows = [row for row in rows if row["valid"]]
    result = evaluate_steady_state(rows, 40, 29.3)
    assert not result["steady"]
    assert reason in result["reason"]


def test_output_switch_timeout_is_unknown_even_with_a_cached_off_state(monkeypatch):
    power = Mock()
    power.is_connected.return_value = True
    power.read_hardware_params.return_value = ("0.000", "0.000", False)
    power.read_verified_hardware_params.side_effect = RuntimeError("OUTP? timed out")
    monkeypatch.setattr(control_runtime, "power_ctrl", power)
    assert runs.temperature.read_output_state("CH1")["state"] == "unknown"
    power.read_hardware_params.assert_not_called()


@pytest.mark.parametrize("target", [35, 40])
def test_planner_rechecks_a_hold_and_keeps_both_batch_files(lab, monkeypatch, target):
    client = TestClient(lab)
    request = {
        "name": f"Copper at {target} °C", "request_id": f"target-{target}", "cam_id": "cam2",
        "criterion": "steady_holds", "max_total_sec": 1500, "max_attempts": 2,
        "sample_sec": 4, "plan_id": "copper",
        "safety": {"max_temp_c": 60, "max_voltage_v": 10, "max_current_a": 1, "max_power_w": 6},
        "steps": [{"type": "wait", "duration_sec": 60},
                  {"type": "hold_temp", "target_c": target, "until": {"max_sec": 310}}]}
    ids = []

    def sample(spec, observer):
        ids.append(observer.batch_id)
        path = Path(control_runtime.DATA_DIR) / observer.batch_id / "samples.csv"
        path.parent.mkdir()
        with path.open("w", newline="") as file:
            writer = csv.writer(file)
            writer.writerow(["step_index", "step_type", "elapsed_s", "temp_c", "power_w", "valid_temperature"])
            for t in range(0, 60, 4):
                writer.writerow([1, "wait", t, 28, 0, 1])
            for t in range(60, 60 + int(spec["steps"][1]["until"]["max_sec"]), 4):
                writer.writerow([2, "hold_temp", t, target - (2 if len(ids) == 1 else 0), 0.8, 1])
        observer.started(path)
        observer.finished({"stop_reason": "completed"}, OFF)
        observer.after_release()

    def review(plan, evidence, deadline, run_id=None):
        hold = evidence["attempts"][-1]["outcome"]["holds"][0]
        assert not hold["steady"]
        assert "tolerance" in hold["reason"]
        return {"reason": "Allow longer to reach the target", "extend_hold_sec": 120}

    monkeypatch.setattr(runs.temperature, "start_spec", sample)
    monkeypatch.setattr(executor, "_review_attempt", review)
    pending = client.post("/api/experiment-runs/spec", json=request)
    assert pending.status_code == 201, pending.text
    assert pending.json()["plan"]["spec"]["sample_sec"] == 4
    assert "record" not in pending.json()["plan"]["spec"]
    root = pending.json()["run_id"]
    url = "/api/experiment-runs/" + root
    assert client.post("/api/experiment-runs/spec", json=request).json()["run_id"] == root
    assert client.get(url + "/measurements").json()["points"] == []
    assert client.post(url + "/approve").status_code == 202
    assert client.post(url + "/approve").status_code == 202
    final = _wait_for(client, root, lambda s: s["status"] == "succeeded")
    assert client.get("/api/experiment-runs", params={"plan_id": "copper"}).json()[0]["run_id"] == root
    assert client.get("/api/experiment-runs", params={"plan_id": "unrelated"}).json() == []
    assert ids[0] == root and len(set(ids)) == 2
    assert final["batch_id"] == ids[1] and final["attempts"][1]["adjustment"]
    assert final["outcome"]["holds"][0]["mean_power_w"] == 0.8
    assert final["plan"]["spec"]["steps"][1]["until"]["max_sec"] == 310
    assert final["current_spec"]["steps"][1]["until"]["max_sec"] == 430
    assert client.get("/api/experiment-runs/" + ids[1]).json()["run_id"] == root
    for batch in ids:
        assert client.get(url + "/samples.csv", params={"batch_id": batch}).status_code == 200
        assert client.get(url + "/measurements", params={"batch_id": batch}).json()["batch_id"] == batch
    assert client.get(url + "/samples.csv?batch_id=20000101_000000").status_code == 404


def test_hardware_check_failure_never_reheats(lab, monkeypatch):
    client = TestClient(lab)
    proposal = {"name": "Hold at 35 °C", "request_id": "probe", "cam_id": "cam2",
                "plan_id": "copper",
                "criterion": "steady_holds", "max_total_sec": 1600, "max_attempts": 3,
                "safety": {"max_temp_c": 60, "max_voltage_v": 8, "max_current_a": 0.5, "max_power_w": 6},
                "steps": [{"type": "hold_temp", "target_c": 35, "duration_sec": 360}]}
    controller = Mock(side_effect=RuntimeError("Output readback failed"))
    reviewer = Mock()
    monkeypatch.setattr(runs.temperature, "start_spec", controller)
    monkeypatch.setattr(executor, "_review_attempt", reviewer)
    created = client.post("/api/experiment-runs/spec", json=proposal)
    root = created.json()["run_id"]
    client.post(f"/api/experiment-runs/{root}/approve")
    state = _wait_for(client, root, lambda s: s["status"] == "incomplete")
    assert state["output"]["state"] == "unknown" and "readback failed" in state["reason"]
    assert client.get(f"/api/experiment-runs/{root}/measurements").json()["points"] == []
    controller.assert_called_once()
    reviewer.assert_not_called()

def test_stop_during_planner_review_cancels_future_heating(lab, monkeypatch):
    review_started, release_review = Event(), Event()
    calls = []

    def start(spec, observer):
        calls.append(observer.batch_id)
        observer.finished({"stop_reason": "completed"}, OFF)
        observer.after_release()

    def review(*_args, **_kwargs):
        review_started.set()
        assert release_review.wait(4)
        return {"reason": "Extend", "extend_hold_sec": 100}

    monkeypatch.setattr(runs.temperature, "start_spec", start)
    monkeypatch.setattr(executor, "_analysis", lambda *_: {
        "met": False, "reason": "Short hold", "holds": [{"step": 1, "steady": False}]})
    monkeypatch.setattr(executor, "_review_attempt", review)
    with TestClient(lab) as client:
        request = {"name": "35 °C", "request_id": "cancel-review", "cam_id": "cam2",
                   "plan_id": "copper",
                   "steps": [{"type": "hold_temp", "duration_sec": 300, "target_c": 35}],
                   "criterion": "steady_holds", "max_attempts": 2, "max_total_sec": 1200,
                   "safety": {"max_voltage_v": 8, "max_current_a": 0.3, "max_temp_c": 60, "max_power_w": 6}}
        root = client.post("/api/experiment-runs/spec", json=request).json()["run_id"]
        client.post(f"/api/experiment-runs/{root}/approve")
        try:
            assert review_started.wait(4)
            assert client.post(f"/api/experiment-runs/{root}/cancel").json()["status"] == "cancelled"
        finally:
            release_review.set()
        final = _wait_for(client, root, lambda state: state["status"] == "cancelled")
        assert final["output"]["state"] == "off" and calls == [root]


def test_observer_leaves_plan_rows_to_the_monitor(lab, monkeypatch):
    """The Lab OS monitor is the sole plan/chart writer; the run observer may
    only update the run card from controller samples."""
    from services.data_service import DataService

    called = []
    monkeypatch.setattr(DataService, "log_telemetry_data", staticmethod(
        lambda **kwargs: called.append(kwargs)))
    monkeypatch.setattr(executor, "_update", lambda *args, **kwargs: None)

    observer = object.__new__(executor._RunObserver)
    observer.run_id = "run-1"
    observer.sample(
        {"elapsed": 12.0, "step_type": "ramp_temp", "temp": 35.5,
         "v_meas": 8.0, "i_meas": 0.5, "power": 4.0}, True, True)

    assert called == []
    assert not hasattr(executor._RunObserver, "_persist_sample")


def test_retry_requeues_a_finished_run_and_delete_removes_it(lab, monkeypatch):
    client = TestClient(lab)
    monkeypatch.setattr(runs.temperature, "start_spec",
                        Mock(side_effect=RuntimeError("probe failed")))
    request = {"name": "Retry me", "request_id": "retry-1", "cam_id": "cam2", "plan_id": "copper",
               "criterion": "steps_completed", "max_attempts": 1, "max_total_sec": 600,
               "safety": {"max_voltage_v": 8, "max_current_a": 0.3, "max_temp_c": 60, "max_power_w": 6},
               "steps": [{"type": "wait", "duration_sec": 30}]}
    root = client.post("/api/experiment-runs/spec", json=request).json()["run_id"]
    assert client.get(f"/api/experiment-runs/{root}").json()["campaign_id"] is None
    client.post(f"/api/experiment-runs/{root}/approve")
    _wait_for(client, root, lambda state: state["status"] == "incomplete")

    retried = client.post(f"/api/experiment-runs/{root}/retry")
    assert retried.status_code == 202, retried.text
    assert retried.json()["status"] == "awaiting_approval"
    assert retried.json()["reason"] is None
    assert retried.json()["campaign_id"] is None

    # A pending run cannot be deleted; withdraw it first.
    assert client.delete(f"/api/experiment-runs/{root}").status_code == 409
    assert client.post(f"/api/experiment-runs/{root}/withdraw").status_code == 200
    assert client.delete(f"/api/experiment-runs/{root}").status_code == 200
    assert client.get(f"/api/experiment-runs/{root}").status_code == 404


def test_spec_current_ceiling_uses_the_heater_resistance(lab, monkeypatch):
    monkeypatch.setattr(runs.power_ctrl, "_active", "mp711057")
    monkeypatch.setattr(
        runs, "get_config",
        lambda key, default=None: [23, 32] if key == "thermal_heater_resistance_ohm" else default,
    )
    client = TestClient(lab)
    request = {
        "name": "16 W ramp", "request_id": "resistance-clamp", "cam_id": "cam2",
        "plan_id": "copper", "criterion": "steps_completed", "max_attempts": 1, "max_total_sec": 600,
        "safety": {"max_voltage_v": 30, "max_current_a": 10, "max_temp_c": 100, "max_power_w": 16},
        "steps": [{"type": "wait", "duration_sec": 30}],
    }
    response = client.post("/api/experiment-runs/spec", json=request)
    assert response.status_code == 201, response.text
    safety = response.json()["plan"]["spec"]["safety"]
    assert safety["max_voltage_v"] == 30
    # sqrt(16 W / 23 ohm), not 16 W / 30 V.
    assert safety["max_current_a"] == pytest.approx(math.floor(math.sqrt(16 / 23) * 1000) / 1000)


@pytest.mark.parametrize(("temp_end", "met"), [(62.8, False), (78.9, False), (79.5, True)])
def test_steps_completed_checks_the_target_temperature(lab, temp_end, met):
    run_id = f"target-{temp_end}"
    path = Path(control_runtime.DATA_DIR) / run_id / "samples.csv"
    path.parent.mkdir()
    with path.open("w", newline="", encoding="utf-8") as file:
        writer = csv.writer(file)
        writer.writerow(["step_index", "step_type", "elapsed_s", "temp_c", "power_w", "valid_temperature"])
        writer.writerow([1, "wait", 0.0, 32.4, 0.0, 1])
        writer.writerow([1, "ramp_temp", 100.0, temp_end, 7.86, 1])
    plan = {
        "criterion": "steps_completed",
        "spec": {"steps": [{"type": "ramp_temp", "target_c": 80.0, "duration_sec": 100.0,
                            "until": {"max_sec": 100.0}}]},
    }
    summary = {"steps": [{"index": 1, "type": "ramp_temp", "end_condition": "duration",
                          "temp_start": 32.4, "temp_end": temp_end}]}
    outcome = executor._analysis(run_id, plan, summary)
    assert outcome["met"] is met
    assert outcome["metrics"]["hold_end_temp_c"] == pytest.approx(temp_end)
    if met:
        assert "completed" in outcome["reason"].lower()
    else:
        assert "target" in outcome["reason"].lower()


def test_power_trip_tolerates_transient_overshoot(lab):
    # 20.6 W vs 20 W and 24.8 W vs 24 W are within max(0.5 W, 5%).
    assert not control_runtime._power_over_limit(20.6, 20)
    assert not control_runtime._power_over_limit(24.8, 24)
    assert control_runtime._power_over_limit(22.0, 20)
    assert control_runtime._power_over_limit(25.5, 24)
    # A fast ramp can move more than 5 °C between samples; the allowance scales.
    assert control_runtime._max_temp_jump(0) == 10
    assert control_runtime._max_temp_jump(3) == 30


def test_spec_safety_only_requires_max_power_and_defaults_the_rest(lab):
    client = TestClient(lab)
    request = {
        "name": "Defaults", "request_id": "safety-defaults", "cam_id": "cam2", "plan_id": "copper",
        "criterion": "steps_completed", "max_attempts": 1, "max_total_sec": 600,
        "safety": {"max_power_w": 16},
        "steps": [{"type": "wait", "duration_sec": 30}],
    }
    response = client.post("/api/experiment-runs/spec", json=request)
    assert response.status_code == 201, response.text
    safety = response.json()["plan"]["spec"]["safety"]
    limits = runs.temperature.device_safety_limits()
    assert safety["max_temp_c"] == limits["max_temp_c"]
    assert safety["max_voltage_v"] == limits["max_voltage_v"]
    assert safety["max_current_a"] <= limits["max_current_a"]
    assert safety["max_power_w"] == 16


def test_protocol_measurements_follow_the_selected_batch(tmp_path, monkeypatch):
    for batch_id, temperature in (("batch_a", 25.0), ("batch_b", 30.0)):
        batch = tmp_path / batch_id
        batch.mkdir()
        (batch / "samples.csv").write_text(
            "timestamp,elapsed_s,phase,temp_c,power_w\n"
            f"2026-01-01 00:00:01,0.0,ramp,{temperature},1.0\n"
            f"2026-01-01 00:00:03,2.0,ramp,{temperature + 1},1.2\n",
            encoding="utf-8",
        )
    monkeypatch.setattr(control_runtime, "DATA_DIR", str(tmp_path))
    states = {
        "protocol_x": {
            "run_id": "protocol_x", "kind": "protocol",
            "linked_runs": [{"kind": "target", "run_id": "run_a"},
                            {"kind": "target", "run_id": "run_b"},
                            {"kind": "target", "run_id": "run_c"}],
        },
        "run_a": {"run_id": "run_a", "batch_id": "batch_a"},
        "run_b": {"run_id": "run_b", "batch_id": "batch_b"},
        "run_c": {"run_id": "run_c", "batch_id": "batch_c"},
    }
    monkeypatch.setattr(runs, "get_run", lambda run_id: states[run_id])

    first = runs.measurements("protocol_x")
    assert first["batch_id"] == "batch_a"
    assert first["points"][0][1] == 25.0

    second = runs.measurements("protocol_x", batch_id="batch_b")
    assert second["batch_id"] == "batch_b"
    assert second["points"][0][1] == 30.0
    assert runs.get_samples_path("protocol_x", "batch_b").parent.name == "batch_b"

    # A batch owned by this protocol but not yet written is still "owned"; it
    # reports missing data instead of falling back to the first batch.
    missing = runs.measurements("protocol_x", batch_id="batch_c")
    assert missing["batch_id"] == "batch_c"
    assert missing["points"] == []
    with pytest.raises(runs.RunNotFound, match="No samples"):
        runs.get_samples_path("protocol_x", "batch_c")

    with pytest.raises(runs.RunNotFound, match="does not belong"):
        runs.measurements("protocol_x", batch_id="foreign")


def test_target_outcome_hold_end_ignores_the_cooling_phase(lab):
    run_id = "target-hold-end"
    path = Path(control_runtime.DATA_DIR) / run_id / "samples.csv"
    path.parent.mkdir()
    with path.open("w", newline="", encoding="utf-8") as file:
        writer = csv.writer(file)
        writer.writerow(["step_index", "step_type", "elapsed_s", "temp_c", "power_w", "valid_temperature"])
        writer.writerow([1, "wait", 0.0, 28.0, 0.0, 1])
        writer.writerow([2, "hold_temp", 100.0, 40.1, 2.0, 1])
        writer.writerow([2, "hold_temp", 110.0, 40.0, 2.0, 1])
        writer.writerow([3, "cool", 140.0, 35.0, 0.0, 1])
    plan = {"target_c": 40.0}
    summary = {"final_temp": 40.0, "max_temp": 40.6, "probe_r": 27.0}
    outcome = executor._analysis(run_id, plan, summary)
    assert outcome["metrics"]["hold_end_temp_c"] == pytest.approx(40.0)


def test_project_runs_marks_protocol_children_as_execution_records(lab):
    with runs.SessionLocal() as db:
        db.add(ExperimentRunDB(
            run_id="protocol_parent", request_id=None, status="succeeded",
            created_at="2026-01-02T00:00:00",
            state={"kind": "protocol", "created_at": "2026-01-02T00:00:00",
                   "task_id": "loss-series",
                   "plan": {"name": "Parent protocol"},
                   "science": {"decision": {"action": "accept"}},
                   "linked_runs": [{"kind": "target", "run_id": "controller_batch"}]},
        ))
        db.add(ExperimentRunDB(
            run_id="spec_child", request_id=None, status="succeeded",
            created_at="2026-01-02T00:00:01",
            state={"kind": "spec", "parent_run_id": "protocol_parent",
                   "created_at": "2026-01-02T00:00:01",
                   "plan": {"name": "Child spec"}},
        ))
        db.commit()

    listing = runs.project_runs()
    parent = next(item for item in listing if item["run_id"] == "protocol_parent")
    child = next(item for item in listing if item["run_id"] == "spec_child")
    assert parent["role"] == "experiment"
    assert parent["task_id"] == "loss-series"
    assert parent["conclusion"] == {"action": "accept"}
    detail = runs.get_run("protocol_parent")
    assert detail["conclusion"] == {"action": "accept"}
    assert child["role"] == "execution"
    assert child["parent_run_id"] == "protocol_parent"


def test_spec_check_only_validates_without_saving_and_derives_the_budget(lab, monkeypatch):
    monkeypatch.setattr(runs.power_ctrl, "_active", "mp711057")
    monkeypatch.setattr(
        runs, "get_config",
        lambda key, default=None: [23, 32] if key == "thermal_heater_resistance_ohm" else default,
    )
    cfg = {
        "name": "Long cool", "request_id": "check-only", "cam_id": "cam2", "channel": "CH1",
        "plan_id": "copper", "criterion": "steps_completed", "max_attempts": 2,
        "max_total_sec": None, "safety": {"max_power_w": 6},
        "steps": [{"type": "hold_power", "power_w": 3, "until": {"max_sec": 120}},
                  {"type": "cool", "until": {"max_sec": 600}}],
    }
    plan = runs.propose_spec(dict(cfg), check_only=True)
    # No budget given: the planned duration times the attempts, not a fixed 600 s.
    assert plan["planned_sec"] == 720 and plan["max_total_sec"] == 1440
    with runs.SessionLocal() as db:
        assert db.query(ExperimentRunDB).count() == 0

    with pytest.raises(ValueError, match="needs up to 720 s .* max_total_sec is 600 s"):
        runs.propose_spec({**cfg, "max_total_sec": 600}, check_only=True)
