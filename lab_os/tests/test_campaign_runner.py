import time

import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

from database import Base
import models  # noqa: F401 - register ORM tables
from automation import campaign_compiler, campaign_runner, campaigns, feasibility
from campaign_helpers import agent_step


@pytest.fixture
def campaign_db(tmp_path, monkeypatch):
    engine = create_engine(
        f"sqlite:///{tmp_path / 'campaigns.db'}", connect_args={"check_same_thread": False}
    )
    Base.metadata.create_all(bind=engine)
    Session = sessionmaker(bind=engine)
    monkeypatch.setattr(campaigns, "SessionLocal", Session)
    yield Session
    engine.dispose()


class FakeRunService:
    RunNotFound = LookupError
    RunConflict = RuntimeError

    def __init__(self):
        self.states = {}
        self.configs = []
        self.cancelled = []
        self.points = []
        self.counter = 0

    def get_latest_run(self):
        pending = [s for s in self.states.values()
                   if s["status"] in ("awaiting_approval", "queued", "running")]
        return pending[0] if pending else None

    def get_run(self, run_id):
        if run_id not in self.states:
            raise self.RunNotFound("missing")
        return self.states[run_id]

    def propose_spec(self, cfg):
        self.counter += 1
        run_id = f"run{self.counter}"
        state = {
            "run_id": run_id, "batch_id": run_id, "status": "awaiting_approval",
            "campaign_id": cfg["campaign_id"], "candidate_id": cfg["candidate_id"],
            "plan": {"campaign_id": cfg["campaign_id"], "candidate_id": cfg["candidate_id"]},
            "outcome": None,
        }
        self.states[run_id] = state
        self.configs.append(cfg)
        return state

    def approve(self, run_id):
        self.states[run_id]["status"] = "running"
        return self.states[run_id]

    def measurements(self, run_id, batch_id=None):
        return {"batch_id": batch_id or run_id, "points": list(self.points)}

    def cancel(self, run_id):
        self.cancelled.append(run_id)
        self.states[run_id]["status"] = "cancelled"


@pytest.fixture
def fake_runs(monkeypatch):
    fake = FakeRunService()
    monkeypatch.setattr(campaign_runner, "_runs", lambda: fake)
    monkeypatch.setattr(campaigns, "_runs", lambda: fake)
    # Unit queue tests are not physics benchmarks; the dedicated feasibility
    # test overrides this to exercise skipping.
    monkeypatch.setattr(feasibility, "check",
                        lambda manifest, candidate: feasibility.FeasibilityResult("feasible", {}, []))
    return fake


def manifest(**overrides):
    base = {
        "objective": {"metric": "final_temp_c", "direction": "maximize"},
        "variables": [
            {"name": "target_c", "type": "float", "lower": 40, "upper": 80, "points": 3},
            {"name": "max_power_w", "type": "int", "lower": 4, "upper": 16, "points": 3},
        ],
        "budget": {"max_runs": 2},
        "template": {
            "kind": "thermal_spec", "cam_id": "cam2", "plan_id": "plan_1",
            "safety": {"max_power_w": 16, "max_temp_c": 90}, "baseline_sec": 10,
        },
    }
    base.update(overrides)
    return base


def running_campaign(**overrides):
    campaign_id = campaigns.create_campaign("Sim", manifest(**overrides))["campaign_id"]
    campaigns.approve_campaign(campaign_id)
    campaigns.start_campaign(campaign_id)
    return campaign_id


def test_compiler_builds_the_standard_thermal_spec(campaign_db):
    state = campaigns.create_campaign("Compile", manifest())
    candidate = {"candidate_id": "c0001", "parameters": {
        "target_c": 60, "max_power_w": 8, "ramp_sec": 120, "hold_sec": 180, "cool_sec": 30,
    }}
    cfg = campaign_compiler.compile_experiment(state, candidate)
    assert [step["type"] for step in cfg["steps"]] == ["wait", "ramp_temp", "hold_temp", "cool"]
    assert cfg["steps"][2]["target_c"] == 60
    assert cfg["steps"][2]["duration_sec"] == 180
    assert cfg["safety"] == {"max_power_w": 8.0, "max_temp_c": 90}
    assert cfg["cam_id"] == "cam2"
    assert cfg["plan_id"] == "plan_1"
    assert cfg["request_id"] == f"campaign:{state['campaign_id']}:c0001"
    assert cfg["candidate_id"] == "c0001"
    assert cfg["max_total_sec"] == 10 + 120 + 180 + 30 + 60


def test_compiler_uses_a_fixed_template_target_without_a_target_variable(campaign_db):
    design = manifest(
        variables=[{"name": "max_power_w", "type": "float", "lower": 6, "upper": 12, "digits": 1}],
        template={
            "kind": "thermal_spec", "cam_id": "cam2", "plan_id": "plan_1",
            "target_c": 65, "ramp_sec": 240, "hold_sec": 0, "cool_sec": 0,
            "baseline_sec": 10, "safety": {"max_power_w": 12, "max_temp_c": 100},
        },
    )
    state = campaigns.create_campaign("Fixed target", design)
    cfg = campaign_compiler.compile_experiment(
        state, {"candidate_id": "c0001", "parameters": {"max_power_w": 9}},
    )
    assert [step["type"] for step in cfg["steps"]] == ["wait", "ramp_temp"]
    assert cfg["steps"][1]["target_c"] == 65
    assert cfg["steps"][1]["duration_sec"] == 240
    assert cfg["safety"]["max_power_w"] == 9.0


def test_compiler_substitutes_template_placeholders_and_keeps_safety(campaign_db):
    design = manifest(template={
        "kind": "thermal_spec", "cam_id": "cam2", "plan_id": "plan_1",
        "safety": {"max_power_w": 16}, "steps": [
            {"type": "hold_temp", "target_c": "{{target_c}}", "until": {"max_sec": "{{hold_sec}}"}},
        ],
    })
    state = campaigns.create_campaign("Placeholders", design)
    cfg = campaign_compiler.compile_experiment(
        state, {"candidate_id": "c0001", "parameters": {"target_c": 70, "hold_sec": 240}},
    )
    assert cfg["steps"] == [{"type": "hold_temp", "target_c": 70, "until": {"max_sec": 240}}]
    assert cfg["safety"]["max_power_w"] == 16
    assert cfg["max_total_sec"] == 300

    with pytest.raises(ValueError, match="plan_id"):
        campaign_compiler.compile_experiment(
            campaigns.create_campaign("No plan", manifest(template={
                "kind": "thermal_spec", "cam_id": "cam2", "safety": {"max_power_w": 8},
            })),
            {"candidate_id": "c0001", "parameters": {"target_c": 60}},
        )


def test_agent_driven_campaign_waits_for_a_submitted_candidate(campaign_db, fake_runs):
    campaign_id = running_campaign()
    waiting = campaign_runner.step_campaign(campaign_id)
    assert waiting["action"] == "waiting_for_agent"
    assert waiting["remaining_runs"] == 2
    assert campaigns.get_campaign(campaign_id)["candidates"] == []
    assert campaigns.get_campaign(campaign_id)["agent_wait_since"] is not None

    campaigns.submit_candidate(campaign_id, {"target_c": 55, "max_power_w": 6})
    assert campaigns.get_campaign(campaign_id)["agent_wait_since"] is None
    started = campaign_runner.step_campaign(campaign_id)
    assert started["action"] == "started"
    state = campaigns.get_campaign(campaign_id)
    assert state["candidates"][0]["source"] == "agent"
    assert state["candidates"][0]["status"] == "running"


def test_agent_wait_timeout_pauses_and_wakes(campaign_db, fake_runs, monkeypatch):
    import services.agent_notify as agent_notify
    from core import events as ui_events
    events = []
    monkeypatch.setattr(agent_notify, "notify_run_event",
                        lambda sid, payload: events.append(payload) or True)
    monkeypatch.setattr(ui_events, "broadcast_event", lambda action, payload: None)

    state = campaigns.create_campaign(
        "Timeout", manifest(autonomy={"agent_wait_timeout_sec": 60}),
        session_id="web-1")
    campaign_id = state["campaign_id"]
    campaigns.approve_campaign(campaign_id)
    campaigns.start_campaign(campaign_id)
    campaigns.record_agent_wait(campaign_id, time.time() - 120)

    result = campaign_runner.step_campaign(campaign_id)
    assert events and events[-1]["reason"] == "agent_wait_timeout"
    assert result["action"] == "paused"
    assert result["reason"] == "agent_wait_timeout"

    state = campaigns.get_campaign(campaign_id)
    assert state["status"] == "paused"
    assert state["candidates"] == []
    assert state["agent_wait_since"] is None
    event = state["events"][-1]
    assert event["type"] == "agent_wait_timeout"
    assert event["detail"]["timeout_sec"] == 60
    assert event["detail"]["waited_sec"] >= 120


def test_agent_wait_timer_restarts_after_resume(campaign_db, fake_runs):
    campaign_id = running_campaign(autonomy={"agent_wait_timeout_sec": 60})
    campaigns.record_agent_wait(campaign_id, time.time() - 120)
    campaign_runner.step_campaign(campaign_id)
    assert campaigns.get_campaign(campaign_id)["status"] == "paused"

    campaigns.resume_campaign(campaign_id)
    assert campaigns.get_campaign(campaign_id)["agent_wait_since"] is None
    waiting = campaign_runner.step_campaign(campaign_id)
    assert waiting["action"] == "waiting_for_agent"
    assert campaigns.get_campaign(campaign_id)["agent_wait_since"] is not None


def test_step_campaign_runs_one_candidate_and_ingests_metrics(campaign_db, fake_runs):
    campaign_id = running_campaign()

    assert agent_step(campaign_id)["action"] == "submitted"
    started = agent_step(campaign_id)
    assert started["action"] == "started"
    candidate = campaigns.get_campaign(campaign_id)["candidates"][0]
    assert candidate["status"] == "running"
    assert candidate["run_id"] == "run1"
    assert campaigns.get_campaign(campaign_id)["counters"]["runs_started"] == 1
    assert fake_runs.configs[0]["candidate_id"] == candidate["candidate_id"]

    assert agent_step(campaign_id)["action"] == "waiting"

    fake_runs.states["run1"]["status"] = "succeeded"
    fake_runs.points = [[0, 20, 0], [10, 55, 5], [20, 62.5, 6]]
    observed = agent_step(campaign_id)
    assert observed["action"] == "observed"
    assert observed["valid"] is True
    assert observed["metrics"]["final_temp_c"] == 62.5
    assert observed["metrics"]["max_temp_c"] == 62.5
    assert observed["metrics"]["sample_count"] == 3

    state = campaigns.get_campaign(campaign_id)
    assert state["candidates"][0]["status"] == "completed"
    assert state["best"]["value"] == 62.5
    assert state["counters"]["runs_completed"] == 1
    assert agent_step(campaign_id)["action"] == "submitted"
    assert campaigns.get_campaign(campaign_id)["status"] == "running"


def test_budget_completion_closes_the_campaign(campaign_db, fake_runs):
    campaign_id = running_campaign(budget={"max_runs": 1})
    agent_step(campaign_id)
    agent_step(campaign_id)
    fake_runs.states["run1"]["status"] = "succeeded"
    fake_runs.points = [[0, 20, 0], [10, 61, 5]]

    completed = agent_step(campaign_id)
    assert completed["action"] == "completed"
    assert completed["reason"] == "Run budget exhausted."
    assert campaigns.get_campaign(campaign_id)["status"] == "completed"


def test_failed_run_is_recorded_as_an_invalid_observation(campaign_db, fake_runs):
    campaign_id = running_campaign()
    agent_step(campaign_id)
    agent_step(campaign_id)
    fake_runs.states["run1"]["status"] = "interrupted"
    fake_runs.states["run1"]["reason"] = "preflight failed: profile ambiguity"

    observed = agent_step(campaign_id)
    assert observed["action"] == "observed"
    assert observed["valid"] is False
    assert observed["failure_class"] == "interrupted"
    state = campaigns.get_campaign(campaign_id)
    assert state["candidates"][0]["status"] == "failed"
    assert state["candidates"][0]["observation"]["failure_detail"] == "preflight failed: profile ambiguity"
    assert state["counters"]["runs_failed"] == 1


def test_repeated_preflight_failures_stop_the_campaign(campaign_db, fake_runs):
    campaign_id = running_campaign(budget={"max_runs": 3})
    agent_step(campaign_id)
    agent_step(campaign_id)
    reason = "Multiple active profiles match this cold resistance"
    fake_runs.states["run1"].update(status="incomplete", reason=reason)

    first = agent_step(campaign_id)
    assert first["action"] == "observed"
    assert first["valid"] is False

    agent_step(campaign_id)
    agent_step(campaign_id)
    fake_runs.states["run2"].update(status="incomplete", reason=reason)

    second = agent_step(campaign_id)
    assert second["action"] == "failed"
    state = campaigns.get_campaign(campaign_id)
    assert state["status"] == "failed"
    assert "consecutive" in state["failure_reason"]
    assert reason in state["failure_reason"]
    assert state["counters"]["runs_failed"] == 2


def test_another_pending_experiment_blocks_the_queue(campaign_db, fake_runs):
    campaign_id = running_campaign()
    agent_step(campaign_id)
    fake_runs.states["other"] = {"run_id": "other", "status": "running", "plan": {}}

    blocked = agent_step(campaign_id)
    assert blocked["action"] == "blocked"
    assert campaigns.get_campaign(campaign_id)["candidates"][0]["status"] == "proposed"


def test_template_without_plan_id_is_rejected_at_creation(campaign_db):
    with pytest.raises(ValueError, match="plan_id"):
        campaigns.create_campaign("Bad", manifest(template={
            "kind": "thermal_spec", "cam_id": "cam2", "safety": {"max_power_w": 8},
        }))


def test_stop_cancels_the_active_experiment(campaign_db, fake_runs):
    campaign_id = running_campaign()
    agent_step(campaign_id)
    agent_step(campaign_id)
    stopped = campaigns.stop_campaign(campaign_id)
    assert stopped["status"] == "stopped"
    assert fake_runs.cancelled == ["run1"]
    candidate = campaigns.get_campaign(campaign_id)["candidates"][0]
    assert candidate["status"] == "failed"
    assert candidate["observation"]["failure_class"] == "operator_stopped"
    assert campaigns.get_campaign(campaign_id)["counters"]["runs_failed"] == 1
    assert campaigns.campaign_report(campaign_id)["audit"]["passed"] is True


def test_restart_pauses_running_campaigns_instead_of_replaying(campaign_db):
    campaign_id = running_campaign()
    assert campaigns.recover_interrupted() == [campaign_id]
    state = campaigns.get_campaign(campaign_id)
    assert state["status"] == "paused"
    assert state["events"][-1]["type"] == "backend_restarted"


def test_manifest_rejects_per_run_approval(campaign_db):
    with pytest.raises(ValueError, match="must be campaign"):
        campaigns.normalize_manifest(manifest(autonomy={"approval": "per_run"}))


def test_missing_required_capability_blocks_without_consuming_a_candidate(campaign_db, fake_runs, monkeypatch):
    class Registry:
        def find(self, *, kind=None, capability=None):
            return [] if capability == "set_output" else [object()]

    monkeypatch.setattr("devices.service.get_registry", lambda: Registry())
    campaign_id = running_campaign(template={
        "kind": "thermal_spec", "cam_id": "cam2", "plan_id": "plan_1",
        "safety": {"max_power_w": 8}, "required_capabilities": ["set_output", "capture_frame"],
    })
    agent_step(campaign_id)
    blocked = agent_step(campaign_id)
    assert blocked["action"] == "blocked"
    assert "set_output" in blocked["reason"]
    assert fake_runs.configs == []
    assert campaigns.get_campaign(campaign_id)["candidates"][0]["status"] == "proposed"


def test_hold_metrics_are_computed_from_accepted_samples():
    rows = [
        {"step_index": "2", "temp_c": "70.5", "valid_temperature": "1"},
        {"step_index": "2", "temp_c": "69.5", "valid_temperature": "1"},
        {"step_index": "2", "temp_c": "99.0", "valid_temperature": "0"},
        {"step_index": "1", "temp_c": "40.0", "valid_temperature": "1"},
    ]
    steps = [{"type": "wait"}, {"type": "hold_temp", "target_c": 70}]
    metrics = campaign_runner._hold_metrics(rows, steps)
    assert metrics["hold_max_deviation_c"] == 0.5
    assert metrics["hold_std_c"] == 0.5
    assert metrics["hold_stability"] == -0.5
    assert metrics["hold_stability_score"] == -0.5
    assert metrics["max_error_c"] == 0.5
    assert metrics["hold_sample_count"] == 2
    assert campaign_runner._hold_metrics(rows, [{"type": "wait"}]) == {}


def test_extract_metrics_merges_hold_metrics_from_samples_csv(tmp_path):
    csv_path = tmp_path / "samples.csv"
    csv_path.write_text(
        "elapsed_s,temp_c,power_w,step_type,step_index,valid_temperature\n"
        "0,25,0,wait,1,1\n"
        "10,60,10,ramp_temp,2,1\n"
        "20,70.2,8,hold_temp,3,1\n"
        "30,69.7,8,hold_temp,3,1\n"
        "40,69.9,0,cool,4,1\n",
        encoding="utf-8",
    )

    class Service:
        def get_samples_path(self, run_id, batch_id=None):
            return csv_path

        def measurements(self, run_id, batch_id=None):
            return {"points": [[0, 25, 0], [10, 60, 10], [20, 70.2, 8], [30, 69.7, 8]]}

    run_state = {
        "run_id": "20260101_010101", "batch_id": "20260101_010101",
        "plan": {"spec": {"steps": [
            {"type": "wait"}, {"type": "ramp_temp", "target_c": 70},
            {"type": "hold_temp", "target_c": 70}, {"type": "cool"},
        ]}},
    }
    metrics = campaign_runner.extract_metrics(run_state, Service())
    assert metrics["hold_max_deviation_c"] == pytest.approx(0.3)
    assert metrics["hold_stability"] == pytest.approx(-0.25, abs=0.01)
    assert metrics["hold_sample_count"] == 2
    assert metrics["final_temp_c"] == 69.7


def test_wall_clock_budget_expires_the_campaign_and_cancels_the_run(campaign_db, fake_runs, monkeypatch):
    campaign_id = running_campaign(budget={"max_runs": 2, "max_total_sec": 10})
    agent_step(campaign_id)
    agent_step(campaign_id)
    assert fake_runs.states["run1"]["status"] == "running"

    monkeypatch.setattr(campaigns, "campaign_elapsed_sec", lambda state: 11.0)
    expired = agent_step(campaign_id)
    assert expired["action"] == "expired"
    assert expired["elapsed_sec"] == 11.0
    state = campaigns.get_campaign(campaign_id)
    assert state["status"] == "completed"
    assert state["completion_reason"].startswith("Campaign time budget exhausted")
    assert fake_runs.cancelled == ["run1"]
    candidate = state["candidates"][0]
    assert candidate["status"] == "failed"
    assert candidate["observation"]["failure_class"] == "time_budget_exhausted"
    report = campaigns.campaign_report(campaign_id)
    assert report["budget"]["elapsed_sec"] >= 0
    assert report["budget"]["remaining_sec"] == 0.0


def test_campaign_elapsed_excludes_paused_time():
    state = {
        "status": "paused", "elapsed_sec": 12.5, "running_since": None,
    }
    assert campaigns.campaign_elapsed_sec(state) == 12.5


def test_incomplete_run_with_samples_is_valid_and_keeps_run_status(campaign_db, fake_runs):
    campaign_id = running_campaign(budget={"max_runs": 1})
    agent_step(campaign_id)
    agent_step(campaign_id)
    fake_runs.states["run1"]["status"] = "incomplete"
    fake_runs.points = [[0, 20, 0], [10, 47.5, 3]]

    observed = agent_step(campaign_id)
    assert observed["action"] == "completed"
    assert observed["valid"] is True
    candidate = campaigns.get_campaign(campaign_id)["candidates"][0]
    assert candidate["status"] == "completed"
    assert candidate["observation"]["run_status"] == "incomplete"
    assert candidate["observation"]["failure_class"] is None


def test_paused_campaign_ingests_a_finished_run_without_starting_the_next(campaign_db, fake_runs):
    campaign_id = running_campaign(budget={"max_runs": 2})
    agent_step(campaign_id)
    agent_step(campaign_id)
    campaigns.pause_campaign(campaign_id)
    fake_runs.states["run1"]["status"] = "succeeded"
    fake_runs.points = [[0, 30, 0], [10, 46.0, 3]]

    observed = agent_step(campaign_id)
    assert observed["action"] == "observed"
    assert observed["valid"] is True
    state = campaigns.get_campaign(campaign_id)
    assert state["status"] == "paused"
    assert state["candidates"][0]["status"] == "completed"
    assert len(state["candidates"]) == 1
    assert fake_runs.counter == 1


def test_compiler_treats_baseline_sec_zero_as_no_baseline_step(campaign_db):
    state = campaigns.create_campaign("No baseline", manifest(template={
        "kind": "thermal_spec", "cam_id": "cam2", "plan_id": "plan_1",
        "safety": {"max_power_w": 16, "max_temp_c": 60},
        "baseline_sec": 0, "ramp_sec": 120, "hold_sec": 60, "sample_sec": 5,
    }))
    cfg = campaign_compiler.compile_experiment(
        state, {"candidate_id": "c0001", "parameters": {"target_c": 45}},
    )
    assert [step["type"] for step in cfg["steps"]] == ["ramp_temp", "hold_temp"]
    assert cfg["steps"][0]["duration_sec"] == 120
    assert cfg["steps"][1]["duration_sec"] == 60
    assert cfg["max_total_sec"] == 240


def test_agent_campaign_wakes_its_session_for_the_first_decision(campaign_db, fake_runs, monkeypatch):
    import services.agent_notify as agent_notify
    from core import events as ui_events
    events = []
    monkeypatch.setattr(agent_notify, "notify_run_event",
                        lambda sid, payload: events.append((sid, payload)) or True)
    monkeypatch.setattr(ui_events, "broadcast_event", lambda action, payload: None)

    state = campaigns.create_campaign(
        "Agent", manifest(), session_id="web-1")
    campaign_id = state["campaign_id"]
    campaigns.approve_campaign(campaign_id)
    campaigns.start_campaign(campaign_id)

    assert campaign_runner.step_campaign(campaign_id)["action"] == "waiting_for_agent"
    assert len(events) == 1
    assert events[0][0] == "web-1"
    assert events[0][1]["event"] == "campaign_decision"
    assert events[0][1]["campaign_id"] == campaign_id
    assert events[0][1]["remaining_runs"] == 2

    # A repeated scheduler poll must not wake the session again.
    campaign_runner.step_campaign(campaign_id)
    assert len(events) == 1


def test_finished_candidate_wakes_the_session_for_the_next_decision(campaign_db, fake_runs, monkeypatch):
    import services.agent_notify as agent_notify
    from core import events as ui_events
    events = []
    monkeypatch.setattr(agent_notify, "notify_run_event",
                        lambda sid, payload: events.append((sid, payload)) or True)
    monkeypatch.setattr(ui_events, "broadcast_event", lambda action, payload: None)

    state = campaigns.create_campaign(
        "Agent", manifest(), session_id="web-1")
    campaign_id = state["campaign_id"]
    campaigns.approve_campaign(campaign_id)
    campaigns.start_campaign(campaign_id)
    campaign_runner.step_campaign(campaign_id)  # first-candidate wake
    assert len(events) == 1

    campaigns.submit_candidate(campaign_id, {"target_c": 55, "max_power_w": 6})
    assert campaign_runner.step_campaign(campaign_id)["action"] == "started"
    fake_runs.states["run1"]["status"] = "succeeded"
    fake_runs.points = [[0, 20, 0], [10, 55, 5], [20, 62.5, 6]]

    assert campaign_runner.step_campaign(campaign_id)["action"] == "observed"
    assert len(events) == 2
    payload = events[-1][1]
    assert payload["event"] == "campaign_decision"
    assert payload["reason"] == "candidate_finished"
    assert payload["run_id"] == "run1"
    assert payload["run_status"] == "succeeded"
    assert payload["remaining_runs"] == 1
    assert payload["best"]["value"] == 62.5
