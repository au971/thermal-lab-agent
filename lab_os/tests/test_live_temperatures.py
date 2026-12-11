from fastapi import FastAPI
from fastapi.testclient import TestClient

from api import routes_temp_control
from automation import controller
from services import experiment_service
from services.loop_io import LabOsLoopIo
from services.monitor_readings import MonitorReadings
from automation.control import runtime as control_runtime


def test_readouts_follow_camera_membership_and_capture_order(monkeypatch):
    now = [10.0]
    monkeypatch.setattr("services.monitor_readings.time.monotonic", lambda: now[0])
    readouts = MonitorReadings("batch-a")
    first = readouts.begin_sample(["cam1", "cam2"], 5)
    assert readouts.snapshot() == {"cam1": None, "cam2": None}
    readouts.record("cam2", first, 0.0)
    now[0] += 1
    second = readouts.begin_sample(["cam2"], 5)
    assert readouts.snapshot() == {"cam2": 0.0}
    readouts.record("cam2", second, None)
    readouts.record("cam2", first, 21.0)
    readouts.record("cam1", first, 30.0)
    assert readouts.snapshot() == {"cam2": None}
    now[0] += 1
    third = readouts.begin_sample(["cam1", "cam2"], 5)
    readouts.record("cam1", first, 55.0)
    readouts.record("cam2", third, 25.5)
    assert readouts.snapshot() == {"cam1": None, "cam2": 25.5}
    now[0] += 20
    assert readouts.snapshot() == {"cam1": None, "cam2": None}


def test_dashboard_reads_only_active_sources_without_hardware(monkeypatch):
    monkeypatch.setattr(control_runtime, "_state", {"running": True, "cam_id": "cam3"})
    monkeypatch.setattr(control_runtime, "_live_reading", (None, 0.0))
    st = experiment_service.ExperimentRunState(is_running=True, monitor_readings=MonitorReadings("test"))
    monkeypatch.setattr(experiment_service, "_run_state", st)
    stamp = st.monitor_readings.begin_sample(["cam1", "cam3"], 5)
    st.monitor_readings.record("cam1", stamp, 0.0)
    controller._show_temperature(33.5)
    app = FastAPI()
    app.include_router(routes_temp_control.router)
    with TestClient(app) as client:
        def read():
            return client.get("/api/temp-control/live-temperatures").json()["temperatures"]

        assert read() == {"cam1": 0.0, "cam3": None}
        st.is_running = False
        assert read() == {"cam3": 33.5}
        controller._show_temperature(None)
        assert read() == {"cam3": None}
        control_runtime._state["running"] = False
        assert read() == {}


def test_rest_probe_uses_its_own_interval_and_keeps_zero_available_for_display(monkeypatch):
    import numpy as np
    from types import SimpleNamespace

    now = [0.0]
    monkeypatch.setattr("services.monitor_readings.time.monotonic", lambda: now[0])
    frame = np.zeros((20, 20, 3), dtype=np.uint8)
    video = SimpleNamespace(get_all_current_frames=lambda: {"cam2": frame})
    monkeypatch.setattr("services.loop_io.read_camera_temperature",
                        lambda *args, **kwargs: {"valid": True, "temp_c": 0.0})
    observations = MonitorReadings("rest")
    # The existing trigger still requires a positive reading.
    assert LabOsLoopIo(video).read_temperature(
        "cam2", readouts=observations, probe_interval=20) is None
    now[0] = 25
    assert observations.snapshot() == {"cam2": 0.0}
    now[0] = 45
    assert observations.snapshot() == {"cam2": None}
