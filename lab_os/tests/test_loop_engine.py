import threading

import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

from database import Base
import models  # noqa: F401 - register ORM tables
from automation import loop, loop_plan, loop_runs


class FakeIo:
    def __init__(self, temps=None):
        self.state = {"running": False}
        self.run_state = type("RunState", (), {})()
        self.stop_event = threading.Event()
        self.pause_event = threading.Event()
        self.resume_action = "continue"
        self.temps = list(temps or [])
        self.samples = []
        self.hardware = []
        self.config = {}
        self.broadcasts = []
        self.is_running = False
        self.thread = None
        self.reads = 0

    def anomaly_decision(self, message, context):
        return None

    def reset_run(self):
        self.stop_event = threading.Event()
        self.pause_event = threading.Event()
        self.state["phase"] = "idle"
        self.state["anomaly_message"] = None

    def begin_run(self, plan_id):
        self.is_running = True
        self.state["running"] = True

    def attach_thread(self, thread):
        self.thread = thread

    def finish_run(self):
        self.state["running"] = False
        self.is_running = False

    def resume(self, action="continue"):
        self.resume_action = action
        if action == "stop":
            self.stop_event.set()
        self.pause_event.set()

    def read_temperature(self, cam_id, *, probe_interval=0, record_probe=False,
                         readouts=None):
        self.reads += 1
        if not self.temps:
            return None
        value = self.temps.pop(0)
        self.state["current_temp"] = value
        return value

    def record_sample(self, plan_id, cam_id, batch_id, elapsed_sec, heat_sec,
                      cool_sec, current_volt, current_curr, sample_time):
        self.samples.append((batch_id, cam_id, elapsed_sec))

    def begin_batch(self, batch_id):
        self.state["batch_id"] = batch_id

    def set_run_config(self, **values):
        self.config.update(values)

    def open_cameras(self, cams):
        self.opened = sorted(cams)

    def wait_for_cameras(self, cams, timeout=25):
        return True

    def hardware_status(self, hardware, channel):
        return "ok"

    def hardware_on(self, hardware, channel, voltage, current):
        self.hardware.append(("on", hardware, channel))

    def hardware_off(self):
        self.hardware.append(("off",))

    def read_output(self, channel):
        return 0.0, 0.0

    def wait_pending_workers(self):
        pass

    def plan_name(self, plan_id):
        return "plan name"

    def notify(self):
        pass

    def broadcast(self, kind, payload):
        self.broadcasts.append((kind, payload))


def _plan(rounds, **extra):
    return loop_plan.normalize_loop_plan({
        "plan_id": "plan_1", "hardware": "dc", "channel": "CH1",
        "sample_interval_sec": 0.01,
        "rounds": rounds,
        **extra,
    })


def _runner(io, plan, run_id=None):
    return loop.LoopRunner(io, plan, run_id=run_id)


def test_time_based_rounds_complete_and_turn_output_off():
    io = FakeIo()
    plan = _plan([
        {"cam": "cam2", "heat_sec": 0.02, "cool_sec": 0.01},
        {"cam": "cam2", "heat_sec": 0.02, "cool_sec": 0.01},
    ])
    runner = _runner(io, plan)
    runner.run()

    assert runner.exit_reason == "completed"
    assert io.state["rounds_done"] == 2
    assert io.state["phase"] == "done"
    assert io.samples
    assert io.hardware[-1] == ("off",)
    assert io.state["running"] is False


def test_temperature_trigger_ends_the_heat_phase():
    io = FakeIo(temps=[40.0, 51.0, 50.0, 49.0])
    plan = _plan([{"cam": "cam2", "heat_to": 50, "heat_max_sec": 60,
                   "cool_sec": 0.01}])
    runner = _runner(io, plan)
    runner.run()
    assert runner.exit_reason == "completed"
    assert io.state["rounds_done"] == 1


def test_anomaly_stop_marks_the_run_incomplete():
    io = FakeIo(temps=[40.0, 40.0, 20.0, 20.0, 20.0])
    io.pause_event.set()
    io.resume_action = "stop"
    plan = _plan([{"cam": "cam2", "heat_sec": 0.01, "cool_sec": 10,
                   "anomaly_below": 30}])
    runner = _runner(io, plan)
    runner.run()
    assert runner.exit_reason == "anomaly"
    assert io.state["anomaly_message"]
    assert io.state["running"] is False
    assert any(kind == "run_event" and payload.get("event") == "awaiting_operator"
               for kind, payload in io.broadcasts)


def test_external_stop_exits_as_stopped():
    io = FakeIo()
    io.stop_event.set()
    runner = _runner(io, _plan([{"cam": "cam2", "heat_sec": 1, "cool_sec": 1}]))
    runner.run()
    assert runner.exit_reason == "stopped"
    assert io.hardware == [("off",)]


def test_end_at_exits_without_running_a_round():
    io = FakeIo()
    runner = _runner(io, _plan(
        [{"cam": "cam2", "heat_sec": 1, "cool_sec": 1}], end_at="00:00:00",
    ))
    runner.run()
    assert runner.exit_reason == "end_at"
    assert io.samples == []


@pytest.fixture
def run_db(tmp_path, monkeypatch):
    engine = create_engine(
        f"sqlite:///{tmp_path / 'loop_runs.db'}", connect_args={"check_same_thread": False}
    )
    Base.metadata.create_all(bind=engine)
    Session = sessionmaker(bind=engine)
    monkeypatch.setattr(loop_runs, "SessionLocal", Session)
    yield Session
    engine.dispose()


def test_runner_records_a_durable_loop_run(run_db):
    io = FakeIo()
    plan = _plan([{"cam": "cam2", "heat_sec": 0.01, "cool_sec": 0.01}])
    runner = _runner(io, plan)
    loop_runs.start_loop_run("loop_20261206_120000", {
        **plan, "kind": "autonomous_loop", "name": "Loop 1 round",
    })
    runner.run_id = "loop_20261206_120000"
    runner.run()

    state = loop_runs.loop_runs()[0]
    assert state["kind"] == "autonomous_loop"
    assert state["status"] == "succeeded"
    assert state["phase"] == "finished"
    assert state["outcome"]["rounds_done"] == 1
    assert state["outcome"]["exit_reason"] == "completed"


def test_start_rejects_an_invalid_plan():
    io = FakeIo()
    with pytest.raises(ValueError, match="heat and cool must both be given"):
        loop.start(io, {"plan_id": "p", "rounds": [{"cam": "cam2", "heat_sec": 1}]})


def test_start_returns_none_while_running():
    io = FakeIo()
    io.state["running"] = True
    assert loop.start(io, _plan([{"cam": "cam2", "heat_sec": 1, "cool_sec": 1}])) is None


class LeasedIo(FakeIo):
    """FakeIo plus the Lab OS lease claim (``LabOsLoopIo.claim_devices``)."""

    def claim_devices(self, plan, run_id):
        from services import hardware_ownership, leases

        self.claimed = hardware_ownership.loop_resources(plan)
        return leases.Lease(self.claimed, f"run:{run_id}", "autonomous_loop")


def test_loop_holds_its_devices_until_the_thread_ends(monkeypatch):
    from core import power_supply
    from services import leases

    monkeypatch.setattr(power_supply.power_ctrl, "_active", "mp711057")

    monkeypatch.setattr(loop.loop_runs, "start_loop_run", lambda *a, **k: None)
    gate = threading.Event()
    io = LeasedIo()
    original = io.hardware_on

    def held_on(*args):
        original(*args)
        gate.wait(5)

    io.hardware_on = held_on
    runner = loop.start(io, _plan([{"cam": "cam2", "heat_sec": 0.01, "cool_sec": 0.01}]),
                        run_id="loop_lease")
    held = {item["resource"] for item in leases.list_leases()}
    assert held == {"dc:mp711057:*", "laser:808", "camera:cam2"}
    with pytest.raises(leases.HardwareBusyError):
        leases.acquire(["dc:mp711057:CH1"], "manual:x", "manual")
    gate.set()
    io.thread.join(5)
    assert runner.exit_reason == "completed"
    assert io.hardware[-1] == ("off",)          # orchestration unchanged
    assert leases.list_leases() == []


def test_loop_refused_when_a_device_is_leased_and_nothing_is_recorded(monkeypatch):
    from core import power_supply
    from services import leases

    monkeypatch.setattr(power_supply.power_ctrl, "_active", "mp711057")

    started = []
    monkeypatch.setattr(loop.loop_runs, "start_loop_run", lambda *a, **k: started.append(a))
    leases.acquire(["laser:808"], "run:other", "protocol")
    io = LeasedIo()
    with pytest.raises(leases.HardwareBusyError):
        loop.start(io, _plan([{"cam": "cam2", "heat_sec": 0.01, "cool_sec": 0.01}]))
    assert started == [] and io.thread is None
    assert {item["owner"] for item in leases.list_leases()} == {"run:other"}


def test_loop_releases_its_lease_when_launch_fails(monkeypatch):
    from core import power_supply
    from services import leases

    monkeypatch.setattr(power_supply.power_ctrl, "_active", "mp711057")

    monkeypatch.setattr(loop.loop_runs, "start_loop_run", lambda *a, **k: None)
    io = LeasedIo()

    def broken_reset():
        raise RuntimeError("io broke")

    io.reset_run = broken_reset
    with pytest.raises(RuntimeError, match="io broke"):
        loop.start(io, _plan([{"cam": "cam2", "heat_sec": 0.01, "cool_sec": 0.01}]))
    assert leases.list_leases() == []
