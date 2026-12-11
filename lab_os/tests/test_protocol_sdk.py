import time
import pytest

from lab_sdk import (
    LabSession, ProtocolBudgetExceeded, ProtocolCancelled, ProtocolError, run_protocol,
    validate_protocol,
)


class FakeProvider:
    def __init__(self, heats=None, temps=None):
        self.heats = list(heats or [])
        self.temps = list(temps or [])
        self.calls = []
        self.entries = []
        self.stopped = False

    def read(self, capability, **kwargs):
        self.calls.append(("read", capability, kwargs))
        if capability == "temperature":
            return {"value": self.temps.pop(0) if self.temps else 25.0, "valid": True}
        return {"value": 0}

    def ensure(self, condition, **kwargs):
        self.calls.append(("ensure", condition, kwargs))
        return {"checked": True, "condition": condition}

    def controlled_heat(self, **kwargs):
        self.calls.append(("heat", kwargs))
        return self.heats.pop(0)

    def expose_laser(self, **kwargs):
        self.calls.append(("laser", kwargs))
        return {"dry_run": True, "planned": "shutter sequence", **kwargs}

    def wait(self, seconds):
        self.calls.append(("wait", seconds))

    def capture(self, camera_id, label=None):
        return {"camera_id": camera_id, "captured": True, "label": label}

    def record(self, entry):
        self.entries.append(entry)

    def stop_requested(self):
        return self.stopped

    def checkpoint(self):
        return {"skipped": False}

    def variable(self, name, default=None):
        return default

    def summary(self):
        return {"fake": True}


def _run(source, provider):
    return run_protocol(source, LabSession(provider))


def test_protocol_can_branch_on_observed_heat_result():
    provider = FakeProvider(heats=[
        {"final_temp": 38.0, "data_quality": 0.5, "power_cap_saturated": False},
        {"final_temp": 40.0, "data_quality": 0.9, "power_cap_saturated": False},
    ])
    result = _run("""
heat = lab.controlled_heat(target_c=40, max_power_w=6, cam_id="cam2")
if heat["data_quality"] < 0.8:
    lab.record("retry", "low data quality")
    heat = lab.controlled_heat(target_c=40, max_power_w=6, cam_id="cam2")
lab.record("final_temp_c", heat["final_temp"], unit="C")
""", provider)
    assert [call[0] for call in provider.calls].count("heat") == 2
    assert result["observations"][-1]["value"] == 40.0


def test_protocol_can_react_to_power_cap_and_laser_dry_run():
    provider = FakeProvider(heats=[{
        "final_temp": 55.0, "data_quality": 0.6, "power_cap_saturated": True,
    }])
    result = _run("""
heat = lab.controlled_heat(target_c=60, max_power_w=6, cam_id="cam2")
if heat["power_cap_saturated"]:
    lab.record("decision", "power cap saturated")
lab.ensure("shutter_closed")
laser = lab.expose_laser(device_id="laser:jasper", power_w=5, duration_sec=2, dry_run=True)
lab.record("laser_plan", laser["planned"])
""", provider)
    names = [entry["name"] for entry in result["observations"]]
    assert "decision" in names
    assert "laser_plan" in names
    assert provider.entries[-1]["name"] == "laser_plan"


@pytest.mark.parametrize("source", [
    "import os\nlab.record('x', 1)",
    "import subprocess",
    "from os import path",
    "import numpy.ctypeslib",
    "import numpy as np\nnp.load('x.npy')",
    "from numpy import save",
    "open('x', 'w')",
    "x = ().__class__",
    "class A:\n    pass",
    "with lab:\n    pass",
    "try:\n    lab.wait(1)\nexcept:\n    pass",
    "try:\n    lab.wait(1)\nexcept (ValueError, BaseException):\n    pass",
    "def _hidden():\n    return 1",
    "getattr(lab, 'wait')",
])
def test_validator_rejects_unsafe_protocol_source(source):
    assert validate_protocol(source)


def test_validator_accepts_a_normal_protocol():
    assert validate_protocol("""
heat = lab.controlled_heat(target_c=40, max_power_w=6)
if heat["data_quality"] < 0.8:
    lab.record("retry", "low quality")
""") == []


def test_validator_allows_raise_and_the_runner_reports_it():
    source = 'lab.record("x", 1)\nraise ValueError("readout invalid")\n'
    assert validate_protocol(source) == []
    with pytest.raises(ValueError, match="readout invalid"):
        _run(source, FakeProvider())


class ChildProvider(FakeProvider):
    def __init__(self, status="cancelled"):
        super().__init__()
        self.status = status

    def run_loop(self, **kwargs):
        return {"run_id": "loop_1", "status": self.status,
                "reason": "Stopped by the operator."}


def test_cancelled_child_run_fails_the_protocol_that_started_it():
    session = LabSession(ChildProvider("cancelled"))
    with pytest.raises(ProtocolError, match="loop_1 ended cancelled"):
        run_protocol("child = lab.run_loop(rounds=[])\nlab.science(observed=1)\n", session)
    assert session.observations[0]["name"] == "run_loop"
    assert session.linked_runs == [{"kind": "loop", "run_id": "loop_1"}]


def test_protocol_result_links_the_controller_run():
    provider = FakeProvider(heats=[{"run_id": "20260101_010101", "final_temp": 40.0}])
    result = _run("run = lab.controlled_heat(target_c=40, max_power_w=6)\n", provider)
    assert result["runs"] == [{"kind": "target", "run_id": "20260101_010101"}]


def test_incomplete_child_run_is_a_scientific_outcome():
    result = _run("child = lab.run_loop(rounds=[])\nlab.record('done', 1)\n",
                  ChildProvider("incomplete"))
    assert result["observations"][0]["value"]["status"] == "incomplete"


def test_protocol_builds_a_replicate_evidence_record():
    provider = FakeProvider(heats=[
        {"final_temp": 39.8, "data_quality": 1.0},
        {"final_temp": 40.2, "data_quality": 1.0},
    ])
    result = _run("""
values = []
for i in range(2):
    heat = lab.controlled_heat(target_c=40, max_power_w=6, cam_id="cam2")
    values.append(heat["final_temp"])
ev = lab.evidence(values, target=40, tolerance=1, min_repeats=2)
lab.science(
    question="Is the 40 °C hold repeatable?",
    hypothesis="two runs stay within 1 °C",
    observed=values,
    uncertainty=ev["sem"],
    decision="accept" if ev["sufficient"] else "retest",
)
""", provider)
    science = result["science"]
    assert science["decision"] == "accept"
    assert science["observed"] == [39.8, 40.2]
    assert science["uncertainty"] is not None


def test_protocol_treats_contradictory_replicates_as_insufficient():
    provider = FakeProvider(heats=[
        {"final_temp": 38.0, "data_quality": 1.0},
        {"final_temp": 42.0, "data_quality": 1.0},
    ])
    result = _run("""
values = []
for i in range(2):
    heat = lab.controlled_heat(target_c=40, max_power_w=6, cam_id="cam2")
    values.append(heat["final_temp"])
ev = lab.evidence(values, target=40, tolerance=1, min_repeats=2)
lab.science(observed=values, uncertainty=ev["sem"], decision="retest" if not ev["sufficient"] else "accept")
""", provider)
    assert result["science"]["decision"] == "retest"


def test_protocol_retests_after_a_disturbed_run():
    provider = FakeProvider(heats=[
        {"final_temp": 38.0, "data_quality": 0.4, "uncertainty": {"final_temp_c": 1.2}},
        {"final_temp": 40.0, "data_quality": 0.9, "uncertainty": {"final_temp_c": 0.4}},
    ])
    result = _run("""
run = lab.controlled_heat(target_c=40, max_power_w=6, cam_id="cam2")
if run["data_quality"] < 0.8:
    lab.science(decision="retest", notes="disturbed run rejected")
    run = lab.controlled_heat(target_c=40, max_power_w=6, cam_id="cam2")
lab.science(observed=run["final_temp"], uncertainty=run["uncertainty"]["final_temp_c"])
""", provider)
    assert [call[0] for call in provider.calls].count("heat") == 2
    assert result["science"]["observed"] == 40.0


def test_evidence_summary_exposes_tolerance_and_repeats():
    from lab_sdk.evidence import summarize
    ev = summarize([39.8, 40.2], target=40, tolerance=1, min_repeats=3)
    assert ev["n"] == 2
    assert ev["within_tolerance"] is True
    assert ev["sufficient"] is False
    assert any("need at least 3" in reason for reason in ev["reasons"])


def test_temperature_uncertainty_penalizes_unreliable_fits():
    from automation.evidence import uncertainty_from_result
    plain = uncertainty_from_result({"target_held": True})
    bad = uncertainty_from_result({
        "target_held": False, "max_error": 3,
        "profile_candidate": {"fit_r2": 0.8, "reliable": False},
    })
    assert bad["final_temp_c"] > plain["final_temp_c"]
    assert len(bad["basis"]) > len(plain["basis"])


def test_temperature_uncertainty_uses_calibration_file(tmp_path, monkeypatch):
    from automation import evidence
    calibration = tmp_path / "uncertainty.json"
    calibration.write_text('{"temperature_c": 0.8}', encoding="utf-8")
    monkeypatch.setattr(evidence, "CALIBRATION_PATH", calibration)
    result = evidence.uncertainty_from_result({"target_held": True})
    assert result["final_temp_c"] >= 0.8
    assert "calibrated" in result["basis"][0]


def test_runner_stops_a_protocol_that_cannot_finish():
    provider = FakeProvider()
    with pytest.raises(ProtocolBudgetExceeded, match="step budget"):
        run_protocol("""
for i in range(100000):
    lab.wait(0)
""", LabSession(provider), max_lines=1000)


def test_target_recipe_records_the_measured_facts_without_a_verdict():
    from automation.recipes import compile_recipe

    source = compile_recipe({"shape": "target", "params": {
        "target_c": 70, "max_power_w": 6, "ramp_sec": 80, "hold_sec": 10,
    }})

    def science(heat):
        session = LabSession(FakeProvider(heats=[heat]))
        run_protocol(source, session)
        return session.science_record

    # A late or unheld run is a fact for the agent to judge, never a reject.
    record = science({"target_c": 70, "target_reached": True, "target_reached_at_sec": 100,
                      "peak_temp_c": 71.2, "peak_elapsed_sec": 104, "overshoot_c": 1.2,
                      "final_temp_raw": 69.6, "hold_min_temp_c": 68.1, "hold_max_temp_c": 71.2,
                      "peak_power_w": 5.9, "stop_reason": "completed", "total_duration_sec": 130,
                      "target_held": False, "uncertainty": {"final_temp_c": 0.8}})
    assert "decision" not in record
    assert record["observed"] == {
        "target_c": 70, "reached_at_sec": 100, "peak_temp_c": 71.2, "peak_at_sec": 104,
        "overshoot_c": 1.2, "final_temp_c": 69.6, "hold_min_temp_c": 68.1,
        "hold_max_temp_c": 71.2, "peak_power_w": 5.9, "stop_reason": "completed",
        "duration_sec": 130,
    }
    assert record["uncertainty"] == 0.8
    # An empty result still records (empty) facts and no verdict.
    assert "decision" not in science({})


class SpecProvider(FakeProvider):
    def __init__(self, outcome):
        super().__init__()
        self.outcome = outcome

    def run_spec(self, **kwargs):
        return {"run_id": "spec_1", "status": "succeeded", "outcome": self.outcome}


def test_spec_recipe_keeps_the_criterion_as_a_fact_not_a_verdict():
    from automation.recipes import compile_recipe

    source = compile_recipe({"shape": "spec", "params": {
        "steps": [{"type": "wait", "until": {"max_sec": 1}}],
        "safety": {"max_power_w": 6}, "cam_id": "cam2", "plan_id": "plan_1",
    }})
    for outcome in ({}, {"met": True, "reason": "criteria"}, {"met": False, "reason": "criteria"}):
        session = LabSession(SpecProvider(outcome))
        run_protocol(source, session)
        assert "decision" not in session.science_record
        assert session.science_record["observed"] == outcome


def test_validator_accepts_functions_loops_try_and_allowed_imports():
    source = """
import math, statistics, random, json, datetime
import numpy as np
from statistics import mean

def settle(readings, tolerance=0.5):
    spread = max(readings) - min(readings)
    return spread <= tolerance

readings = []
attempt = 0
while attempt < 3:
    attempt += 1
    try:
        r = lab.read("temperature", cam_id="cam2")
    except Exception as exc:
        lab.record("read_failed", str(exc))
        continue
    readings.append(r["value"])
lab.record("settled", settle(readings), mean_c=mean(readings),
           std=float(np.std(readings)), root=math.sqrt(4), doc=json.dumps({"n": len(readings)}))
"""
    assert validate_protocol(source) == []
    provider = FakeProvider(temps=[40.0, 40.2, 40.1])
    result = _run(source, provider)
    settled = next(o for o in result["observations"] if o["name"] == "settled")
    assert settled["value"] is True
    assert settled["meta"]["root"] == 2.0


def test_protocol_functions_count_against_the_step_budget():
    with pytest.raises(ProtocolBudgetExceeded):
        run_protocol("""
def spin():
    n = 0
    while True:
        n += 1
spin()
""", LabSession(FakeProvider()), max_lines=500)


def test_except_exception_cannot_swallow_a_stop():
    class StoppingProvider(FakeProvider):
        def checkpoint(self):
            raise ProtocolCancelled("stopped by the operator")

    with pytest.raises(ProtocolCancelled):
        run_protocol("""
for i in range(3):
    try:
        lab.wait(1)
    except Exception:
        lab.record("swallowed", i)
""", LabSession(StoppingProvider()))


def test_time_sleep_in_a_protocol_is_an_interruptible_lab_wait():
    session = LabSession(FakeProvider())
    waits = []
    session.wait = lambda seconds: waits.append(seconds) or {"waited_sec": seconds}
    run_protocol("import time\nfrom time import sleep\ntime.sleep(2)\nsleep(0.5)\nt = time.monotonic()",
                 session)
    assert waits == [2, 0.5]


def test_a_disallowed_import_fails_at_run_time_too():
    from lab_sdk import runner

    importer = runner._importer(LabSession(FakeProvider()))
    with pytest.raises(ImportError):
        importer("os")
    assert importer("math").sqrt(9) == 3


class CoolingProvider(FakeProvider):
    def __init__(self, temps):
        super().__init__(temps=temps)
        self.off = 0

    def all_off(self):
        self.off += 1
        return {"CH1": "off"}

    def wait(self, seconds):
        # A real wait sleeps; keep the timeout case short but not a busy loop.
        super().wait(seconds)
        time.sleep(min(seconds, 0.4) if self.slow else 0)

    slow = False


def test_cool_recipe_switches_off_then_measures_until_cool():
    from automation.recipes import compile_recipe

    source = compile_recipe({"shape": "cool", "params": {"cam_id": "cam2", "below_c": 35, "sample_sec": 5}})
    provider = CoolingProvider([48.0, 41.5, 36.2, 34.8])
    session = LabSession(provider)
    run_protocol(source, session)
    assert provider.off == 1
    assert [c[2]["cam_id"] for c in provider.calls if c[0] == "read"] == ["cam2"] * 4
    assert [c[1] for c in provider.calls if c[0] == "wait"] == [5.0, 5.0, 5.0]
    observed = session.science_record["observed"]
    assert observed["target_c"] == 35 and observed["start_temp_c"] == 48.0
    assert observed["final_temp_c"] == 34.8 and observed["stop_reason"] == "reached"
    assert observed["readings"] == 4 and observed["reached_at_sec"] is not None
    assert "decision" not in session.science_record


def test_cool_recipe_reports_a_timeout_as_a_fact():
    from automation.recipes import compile_recipe

    source = compile_recipe({"shape": "cool", "params": {"cam_id": "cam2", "below_c": 20, "max_sec": 1, "sample_sec": 2}})
    provider = CoolingProvider([30.0] * 10)
    provider.slow = True
    session = LabSession(provider)
    run_protocol(source, session)
    observed = session.science_record["observed"]
    assert observed["stop_reason"] == "timeout" and observed["reached_at_sec"] is None
    with pytest.raises(ValueError, match="cam_id and below_c"):
        compile_recipe({"shape": "cool", "params": {"cam_id": "cam2"}})
