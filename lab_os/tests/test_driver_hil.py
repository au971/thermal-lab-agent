import pytest

from devices.transport import MemoryTransport
from instruments.drivers import (
    DriverError,
    approve_driver,
    driver_view,
    prepare_driver,
)
from instruments.hil import (
    HardwareValidationError,
    attach_hil,
    hil_plan,
    run_hil,
)
from instruments.profiles import InstrumentProfileStore


def profile_payload(**overrides):
    base = {
        "vendor": "Acme",
        "model": "PSU-100",
        "kind": "power_supply",
        "transport": {"type": "serial", "address_hint": "COM9", "baudrate": 9600},
        "commands": [
            {"name": "identify", "request": "*IDN?", "read_only": True,
             "expected_response": "Acme"},
            {"name": "read_output", "request": "OUTP?", "read_only": True,
             "expected_response": "ON|OFF"},
            {"name": "read_voltage", "request": "MEAS:VOLT?", "read_only": True,
             "expected_response": r"\d"},
            {"name": "set_voltage", "request": "VOLT {value}", "read_only": False,
             "value_bounds": {"min": 0, "max": 30, "limit_key": "max_voltage_v"}},
            {"name": "set_current", "request": "CURR {value}", "read_only": False,
             "value_bounds": {"min": 0, "max": 5, "limit_key": "max_current_a"}},
            {"name": "output_on", "request": "OUTP ON", "read_only": False},
            {"name": "all_off", "request": "OUTP OFF", "read_only": False},
        ],
        "capabilities": [{"name": "read_state", "read_only": True}],
        "limits": {"max_voltage_v": 30, "max_current_a": 5, "max_power_w": 150},
        "safety": {"all_off_command": "all_off"},
        "sources": [{"type": "manual", "value": "acme manual"}],
        "confidence": "high",
    }
    base.update(overrides)
    return base


def profile_store(tmp_path, payload=None):
    store = InstrumentProfileStore()
    profile = store.upsert_profile(payload or profile_payload())
    return store, store.verify_profile(profile["profile_id"], confirmed=True)


class FakePower(MemoryTransport):
    name = "serial"

    def __init__(self, address="COM9", *, stuck_on=False):
        super().__init__(address, responses={
            "*IDN?": "Acme,PSU-100,SN1",
            "MEAS:VOLT?": "0.5",
        }, opens=True)
        self.output = False
        self.stuck_on = stuck_on
        self.offs = 0

    def write(self, data):
        text = str(data).strip()
        if text == "OUTP ON":
            self.output = True
        elif text == "OUTP OFF":
            self.offs += 1
            if not self.stuck_on:
                self.output = False
        super().write(data)

    def query(self, command, timeout=1.0):
        if str(command).strip() == "OUTP?":
            self.writes.append(str(command))
            return "ON" if self.output else "OFF"
        return super().query(command, timeout)


def prepared(tmp_path, payload=None):
    store, profile = profile_store(tmp_path, payload)
    return store, profile, prepare_driver(profile)


def test_actuation_requires_an_armed_hil_run(tmp_path):
    store, profile, driver = prepared(tmp_path)
    with pytest.raises(HardwareValidationError, match="confirm"):
        run_hil(driver, profile, confirmed=False, transport=FakePower())
    with pytest.raises(HardwareValidationError, match="arm writes"):
        run_hil(driver, profile, confirmed=True, transport=FakePower())
    with pytest.raises(HardwareValidationError, match="output-on cycle"):
        run_hil(driver, profile, confirmed=True, allow_writes=True,
                transport=FakePower())


def test_hil_plan_exposes_the_safe_trial_values(tmp_path):
    _, profile, driver = prepared(tmp_path)
    plan = hil_plan(driver, profile)
    assert plan["requires_writes"] is True
    assert plan["requires_output_cycle"] is True
    assert plan["trial"] == {"voltage": 0.5, "current": 0.1}
    assert plan["all_off_command"] == "all_off"
    assert "output_on_cycle" in plan["phases"]


def test_passing_hil_enables_approval_and_records_evidence(tmp_path):
    store, profile, _ = prepared(tmp_path)
    fake = FakePower()
    result = attach_hil(
        store, profile["profile_id"], confirmed=True,
        allow_writes=True, allow_output_on=True, transport=fake, operator="test",
    )
    driver = result["driver"]
    assert result["status"] == "verified"
    assert driver["status"] == "approved"
    assert driver["execution_allowed"] is True
    assert result["actuation_allowed"] is True
    assert driver["approval"]["approved_by"] == "test"
    assert driver["hil"]["passed"] is True
    assert driver["hil"]["write_path_validated"] is True
    assert driver["hil"]["output_cycle_validated"] is True
    assert driver["hil"]["off_state_verified"] is True
    assert driver["hil"]["simulated"] is False
    assert driver["hil"]["trial"] == {"voltage": 0.5, "current": 0.1}
    assert driver["hil"]["transcript"][0]["phase"] == "read_only"
    assert any(row["phase"] == "output_on_cycle" for row in driver["hil"]["transcript"])
    assert fake.offs >= 2


def test_hil_does_not_approve_when_the_all_off_is_not_acknowledged(tmp_path):
    store, profile, _ = prepared(tmp_path)
    result = attach_hil(
        store, profile["profile_id"], confirmed=True,
        allow_writes=True, allow_output_on=True,
        transport=FakePower(stuck_on=True),
    )
    assert result["driver"]["status"] == "proposed"
    assert result["driver"]["hil"]["passed"] is False
    assert any("output state" in failure.lower()
               for failure in result["driver"]["hil"]["failures"])
    with pytest.raises(DriverError, match="hardware-in-the-loop"):
        approve_driver(store, profile["profile_id"], confirmed=True)


def test_hil_always_attempts_all_off_after_an_output_cycle(tmp_path):
    store, profile, _ = prepared(tmp_path)
    fake = FakePower()
    attach_hil(
        store, profile["profile_id"], confirmed=True,
        allow_writes=True, allow_output_on=True, transport=fake,
    )
    assert fake.offs >= 2
    assert fake.output is False


def test_out_of_bounds_trial_value_is_refused(tmp_path):
    store, profile, driver = prepared(tmp_path)
    with pytest.raises(HardwareValidationError, match="outside the approved bounds"):
        run_hil(driver, profile, confirmed=True, allow_writes=True,
                allow_output_on=True, voltage=40, transport=FakePower())


def test_read_only_profile_passes_without_arming_writes(tmp_path):
    payload = profile_payload()
    payload["commands"] = [
        {"name": "identify", "request": "*IDN?", "read_only": True,
         "expected_response": "Acme"},
    ]
    payload["safety"] = {}
    store, profile, driver = prepared(tmp_path, payload)
    result = attach_hil(store, profile["profile_id"], confirmed=True,
                        transport=FakePower())
    assert result["driver"]["status"] == "approved"
    assert result["driver"]["execution_allowed"] is True
    assert result["driver"]["hil"]["passed"] is True
    assert result["driver"]["hil"]["write_path_validated"] is True
    assert result["driver"]["hil"]["output_cycle_validated"] is False


def test_prose_expected_responses_are_not_enforced_by_hil(tmp_path):
    payload = profile_payload()
    for command in payload["commands"]:
        if command["name"] == "identify":
            command["expected_response"] = "vendor-specific identity text"
        if command["name"] == "read_voltage":
            command["expected_response"] = "numeric (live output voltage, V)"
        if command["name"] == "set_voltage":
            command["expected_response"] = "silent ack; verify with VOLT?"
    store, profile, _ = prepared(tmp_path, payload)
    result = attach_hil(
        store, profile["profile_id"], confirmed=True,
        allow_writes=True, allow_output_on=True, transport=FakePower(),
    )
    assert result["driver"]["hil"]["passed"] is True


def test_hil_rejects_a_setpoint_that_does_not_take_effect(tmp_path):
    store, profile, _ = prepared(tmp_path)

    class BadSetpoint(FakePower):
        def __init__(self):
            super().__init__()
            self.responses["MEAS:VOLT?"] = "0.010"

    result = attach_hil(
        store, profile["profile_id"], confirmed=True,
        allow_writes=True, allow_output_on=True, transport=BadSetpoint(),
    )
    assert result["driver"]["status"] == "proposed"
    assert result["driver"]["hil"]["passed"] is False
    assert any("measured" in failure.lower() or "trial" in failure.lower()
               for failure in result["driver"]["hil"]["failures"])


def test_hil_polls_until_the_measurement_settles(tmp_path):
    store, profile, _ = prepared(tmp_path)
    fake = FakePower()
    fake.responses["MEAS:VOLT?"] = ["0.01", "0.30", "0.50"]
    result = attach_hil(
        store, profile["profile_id"], confirmed=True,
        allow_writes=True, allow_output_on=True, transport=fake,
    )
    assert result["driver"]["status"] == "approved"
    assert result["driver"]["hil"]["passed"] is True
    assert result["driver"]["hil"]["measured"]["read_voltage"] == 0.5
