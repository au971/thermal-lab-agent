import json
import time
from types import SimpleNamespace

import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from starlette.requests import Request

from database import Base
from models import PlanDB
from services import vlm_monitor_service as monitors
# Import vlm_service before tests build local run-state doubles: its module-level
# config update would otherwise overwrite the test's sample_interval on first use.
from services import vlm_service  # noqa: F401
from api import routes_experiment as api


@pytest.fixture
def lab(tmp_path, monkeypatch):
    engine = create_engine(f"sqlite:///{tmp_path / 'monitor.db'}")
    Base.metadata.create_all(engine)
    Session = sessionmaker(bind=engine)
    with Session() as db:
        db.add(PlanDB(plan_id="copper", name="copper", created_by="test"))
        db.commit()

    st = monitors.experiment_service.ExperimentRunState()
    calls = {"start": None, "stop": 0}

    def start_monitor(vm, plan_id, cam_id):
        calls["start"] = {"plan_id": plan_id, "cam_id": cam_id}
        st.is_running = True
        st.batch_id = "batch-1"
        st.plan_id = plan_id
        return True

    def stop_monitor():
        calls["stop"] += 1
        st.is_running = False
        return True

    monkeypatch.setattr(monitors, "SessionLocal", Session)
    monkeypatch.setattr(monitors, "get_video_manager", lambda: object())
    monkeypatch.setattr(monitors.experiment_service, "get_run_state", lambda: st)
    monkeypatch.setattr(monitors.experiment_service, "start_vlm_monitor", start_monitor)
    monkeypatch.setattr(monitors.experiment_service, "stop_vlm_monitor", stop_monitor)

    yield SimpleNamespace(
        engine=engine,
        Session=Session,
        st=st,
        calls=calls,
    )
    engine.dispose()


def test_start_monitor_sets_the_plan_and_monitor_config(lab):
    with lab.Session() as db:
        plan = db.query(PlanDB).filter_by(plan_id="copper").one()
        plan.parameters = json.dumps({"start_mode": "Start with Both"})
        db.commit()
    result = monitors.start_monitor(
        cam_id="cam2",
        plan_id="copper",
        sample_sec=5,
        heat_sec=100,
        cool_sec=0,
        start_mode="Agent Control",
    )

    assert result["monitor_id"] == "batch-1"
    assert result["plan_id"] == "copper"
    assert result["plan_name"] == "copper"
    assert result["sample_sec"] == 5
    assert lab.calls["start"] == {"plan_id": "copper", "cam_id": "cam2"}
    assert lab.st.vlm_node_config["sample_interval"] == 5
    assert lab.st.vlm_node_config["heat_duration"] == 100.0
    assert lab.st.vlm_node_config["cool_duration"] == 0.0
    assert lab.st.vlm_node_config["start_mode"] == "Agent Control"

    with lab.Session() as db:
        plan = db.query(PlanDB).filter(PlanDB.plan_id == "copper").one()
        params = json.loads(plan.parameters)
    assert params["sample_interval_sec"] == 5
    assert params["heat_duration_sec"] == 100.0
    assert params["cool_duration_sec"] == 0.0
    assert params["start_mode"] == "Agent Control"
    assert params["manual_start_mode"] == "Start with Both"
    assert lab.st.runner == "vlm-monitor"


@pytest.mark.parametrize(("client", "runner"), [("web", "manual"), ("agent", "agent-classic"), ("mcp", "agent-classic")])
def test_classic_start_reports_its_runner_and_channel(lab, monkeypatch, client, runner):
    monkeypatch.setattr(api.power_ctrl, "control_eligible", lambda: True)
    monkeypatch.setattr(api, "get_video_manager", lambda: object())
    monkeypatch.setattr(api.vlm_providers, "require_selected_model", lambda cfg: None)
    request = Request({"type": "http", "headers": [(b"x-lab-client", client.encode())]})
    api.toggle_experiment(request, run=True, plan_id="", channel="CH2")
    status = api.get_experiment_status()
    assert (status["runner"], status["channel"]) == (runner, "CH2")
    lab.st.is_running = False
    assert api.get_experiment_status()["runner"] is None


def test_start_monitor_refuses_a_second_monitor(lab):
    lab.st.is_running = True

    with pytest.raises(RuntimeError):
        monitors.start_monitor(cam_id="cam2", plan_id="copper", sample_sec=5)

    assert lab.calls["start"] is None


def test_monitor_grid_stops_at_the_planned_end(monkeypatch):
    from services import experiment_service

    clock = {"now": 0.0}
    samples = []

    class ClockEvent:
        @staticmethod
        def is_set():
            return False

        @staticmethod
        def wait(timeout=None):
            clock["now"] += float(timeout or 0.0)
            return False

    st = SimpleNamespace(
        stop_event=ClockEvent(),
        vlm_node_config={"sample_interval": 10.0, "heat_duration": 60.0, "cool_duration": 0.0},
        last_sample_elapsed=None,
    )
    monkeypatch.setattr(experiment_service, "get_run_state", lambda: st)
    monkeypatch.setattr(experiment_service, "read_voltage_current", lambda _ch: (0.0, 0.0))
    monkeypatch.setattr(experiment_service.time, "time", lambda: clock["now"])
    monkeypatch.setattr(
        "services.vlm_service.analyze_current_frame_temperature",
        lambda *args, **kwargs: samples.append(args[4]),
    )

    experiment_service.vlm_monitoring_loop(object(), "plan", "cam2", "batch")

    assert samples == [0.0, 10.0, 20.0, 30.0, 40.0, 50.0, 60.0]
    assert st.last_sample_elapsed == 60.0


def test_stop_monitor_does_not_touch_power(lab):
    monitors.start_monitor(cam_id="cam2", plan_id="copper", sample_sec=5)
    result = monitors.stop_monitor()

    assert lab.calls["stop"] == 1
    assert result["was_running"] is True
    assert result["plan_id"] == "copper"
    assert result["batch_id"] == "batch-1"
    assert lab.st.is_running is False


def _final_sample_fixture(monkeypatch, last_elapsed, actual_elapsed=100.0,
                          planned_end=100.0, sample_sec=10.0):
    from services import experiment_service

    writes = []
    st = SimpleNamespace(
        thread=object(), plan_id="copper", cam_id="cam2", batch_id="batch-1",
        last_sample_elapsed=last_elapsed,
        vlm_node_config={
            "start_time": time.time() - actual_elapsed,
            "heat_duration": planned_end,
            "cool_duration": 0.0,
            "sample_interval": sample_sec,
        },
    )
    monkeypatch.setattr(experiment_service, "get_run_state", lambda: st)
    monkeypatch.setattr(experiment_service, "read_voltage_current", lambda _ch: (0.0, 0.0))
    monkeypatch.setattr(
        "services.vlm_service.analyze_current_frame_temperature",
        lambda *args, **kwargs: writes.append(args[4]),
    )
    monkeypatch.setattr("services.vlm_service.wait_for_pending_workers", lambda timeout=10: None)
    monkeypatch.setattr("core.video.get_video_manager", lambda: object())
    return experiment_service, writes, st


def test_monitor_final_sample_is_skipped_when_grid_already_reached_boundary(monkeypatch):
    experiment_service, writes, _ = _final_sample_fixture(monkeypatch, 100.0)

    assert experiment_service.capture_monitor_final_sample() is False
    assert writes == []


def test_monitor_final_sample_is_added_when_grid_stopped_early(monkeypatch):
    experiment_service, writes, st = _final_sample_fixture(monkeypatch, 90.0)

    assert experiment_service.capture_monitor_final_sample() is True
    assert writes == [100.0]
    assert st.last_sample_elapsed == 100.0


def test_monitor_skips_off_grid_final_tail_on_normal_completion(monkeypatch):
    experiment_service, writes, _ = _final_sample_fixture(
        monkeypatch, 130.0, actual_elapsed=135.0, planned_end=135.0, sample_sec=10.0,
    )

    assert experiment_service.capture_monitor_final_sample() is False
    assert writes == []


def test_monitor_keeps_early_stop_endpoint_even_below_one_sample_interval(monkeypatch):
    experiment_service, writes, st = _final_sample_fixture(
        monkeypatch, 40.0, actual_elapsed=49.0, planned_end=135.0, sample_sec=10.0,
    )

    assert experiment_service.capture_monitor_final_sample() is True
    assert writes == [pytest.approx(49.0)]
    assert st.last_sample_elapsed == pytest.approx(49.0)
