import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

from database import Base
import models  # noqa: F401
from automation import campaign_compiler, campaign_runner, campaigns, feasibility, processes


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
        self.points = []
        self.counter = 0

    def get_latest_run(self):
        pending = [s for s in self.states.values()
                   if s["status"] in ("awaiting_approval", "queued", "running")]
        return pending[0] if pending else None

    def get_run(self, run_id):
        return self.states[run_id]

    def propose_spec(self, cfg):
        self.counter += 1
        run_id = f"run{self.counter}"
        self.states[run_id] = {
            "run_id": run_id, "batch_id": run_id, "status": "awaiting_approval",
            "campaign_id": cfg["campaign_id"], "candidate_id": cfg["candidate_id"],
            "plan": {"spec": cfg}, "outcome": None,
        }
        self.configs.append(cfg)
        return self.states[run_id]

    def approve(self, run_id):
        self.states[run_id]["status"] = "running"
        return self.states[run_id]

    def measurements(self, run_id, batch_id=None):
        return {"points": list(self.points)}


def test_builtin_processes_are_registered():
    kinds = {process.kind for process in processes.all_processes()}
    assert kinds == {"thermal_spec"}
    thermal = processes.require("thermal_spec")
    assert "final_temp_c" in thermal.metric_names
    assert thermal.requires_simulator is False
    with pytest.raises(ValueError, match="Unsupported"):
        processes.require("not_a_process")


def test_thermal_process_is_the_existing_compiler():
    manifest = {"template": {"kind": "thermal_spec", "cam_id": "cam2", "plan_id": "p1",
                             "safety": {"max_power_w": 16}}}
    campaign = {"campaign_id": "campaign_20260101_000000", "name": "Thermal"}
    candidate = {"candidate_id": "c0001", "parameters": {"target_c": 60, "max_power_w": 8}}
    cfg = processes.compile_experiment(manifest, campaign, candidate)
    assert cfg["candidate_id"] == "c0001"
    assert cfg["safety"]["max_power_w"] == 8.0
    assert [step["type"] for step in cfg["steps"]][:2] == ["wait", "ramp_temp"]


def test_candidate_cannot_widen_the_template_power_limit():
    manifest = {"template": {"kind": "thermal_spec", "cam_id": "cam2", "plan_id": "p1",
                             "safety": {"max_power_w": 12}}}
    campaign = {"campaign_id": "campaign_20260101_000000", "name": "Thermal"}
    with pytest.raises(ValueError, match="exceeds template safety"):
        processes.compile_experiment(
            manifest, campaign,
            {"candidate_id": "c0001", "parameters": {"target_c": 60, "max_power_w": 20}},
        )


def test_candidate_cannot_exceed_the_template_temperature_limit():
    manifest = {"template": {"kind": "thermal_spec", "cam_id": "cam2", "plan_id": "p1",
                             "safety": {"max_power_w": 16, "max_temp_c": 70}}}
    campaign = {"campaign_id": "campaign_20260101_000000", "name": "Thermal"}
    with pytest.raises(ValueError, match="exceeds template safety"):
        processes.compile_experiment(
            manifest, campaign,
            {"candidate_id": "c0001", "parameters": {"target_c": 72, "max_power_w": 8}},
        )


def test_unknown_process_kind_is_rejected_at_creation(campaign_db):
    design = {"objective": {"metric": "final_temp_c"},
              "variables": [{"name": "x", "type": "float", "lower": 0, "upper": 1}],
              "budget": {"max_runs": 1}, "template": {"kind": "plasma_etch"}}
    with pytest.raises(ValueError, match="Unsupported campaign template"):
        campaigns.create_campaign("Unknown", design)
