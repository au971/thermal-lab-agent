import pytest

from devices.driver_adapter import ApprovedDriverAdapter
from devices.transport import MemoryTransport
from instruments.drivers import (
    DriverError,
    approve_driver,
    declaration_checks,
    driver_view,
    prepare_driver,
    profile_hash,
    revoke_driver,
)
from instruments.hil import attach_hil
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
            {"name": "measure_voltage", "request": "MEAS:VOLT?", "read_only": True,
             "expected_response": r"\d"},
            {"name": "read_output", "request": "OUTP?", "read_only": True,
             "expected_response": "ON|OFF"},
            {"name": "set_voltage", "request": "VOLT {value}", "read_only": False,
             "value_bounds": {"min": 0, "max": 30, "limit_key": "max_voltage_v"}},
            {"name": "set_current", "request": "CURR {value}", "read_only": False,
             "value_bounds": {"min": 0, "max": 5, "limit_key": "max_current_a"}},
            {"name": "output_on", "request": "OUTP ON", "read_only": False},
            {"name": "all_off", "request": "OUTP OFF", "read_only": False},
        ],
        "capabilities": [
            {"name": "read_state", "read_only": True},
            {"name": "set_output", "unit": "V", "min": 0, "max": 30},
        ],
        "limits": {"max_voltage_v": 30, "max_current_a": 5, "max_power_w": 150},
        "safety": {"all_off_command": "all_off", "notes": ["output off at end"]},
        "sources": [{"type": "manual", "value": "acme-psu-100 manual"}],
        "confidence": "high",
    }
    base.update(overrides)
    return base


def profile_store(tmp_path):
    store = InstrumentProfileStore()
    profile = store.upsert_profile(profile_payload())
    return store, store.verify_profile(profile["profile_id"], confirmed=True)


class FakeSerialPower(MemoryTransport):
    name = "serial"

    def __init__(self, address: str = "COM9"):
        super().__init__(address, responses={
            "*IDN?": "Acme,PSU-100,SN1",
            "MEAS:VOLT?": "0.5",
        }, opens=True)
        self.output = False

    def write(self, data: str) -> None:
        text = str(data).strip()
        if text == "OUTP ON":
            self.output = True
        elif text == "OUTP OFF":
            self.output = False
        super().write(data)

    def query(self, command: str, timeout=1.0) -> str:
        if str(command).strip() == "OUTP?":
            self.writes.append(str(command))
            return "ON" if self.output else "OFF"
        return super().query(command, timeout)


def attach_and_approve(store, profile):
    return attach_hil(
        store, profile["profile_id"],
        confirmed=True, allow_writes=True, allow_output_on=True,
        transport=FakeSerialPower(), operator="test",
    )


def test_prepare_driver_infers_writes_and_checks_the_declaration(tmp_path):
    _, profile = profile_store(tmp_path)
    driver = prepare_driver(profile)
    commands = {item["name"]: item for item in driver["commands"]}
    assert commands["set_voltage"]["read_only"] is False
    assert commands["output_on"]["read_only"] is False
    assert commands["all_off"]["read_only"] is False
    assert commands["identify"]["read_only"] is True
    assert all(item["ok"] for item in declaration_checks(driver, profile))

    missing_off = profile_payload(safety={})
    missing_off["commands"] = [c for c in missing_off["commands"]
                              if c["name"] != "all_off"]
    store = InstrumentProfileStore()
    created = store.upsert_profile(missing_off)
    verified = store.verify_profile(created["profile_id"], confirmed=True)
    with pytest.raises(DriverError, match="all_off"):
        prepare_driver(verified)


def test_driver_requires_bounded_actuation_and_output_readback(tmp_path):
    payload = profile_payload()
    for command in payload["commands"]:
        if command["name"] == "set_voltage":
            command.pop("value_bounds")
    store = InstrumentProfileStore()
    created = store.upsert_profile(payload)
    verified = store.verify_profile(created["profile_id"], confirmed=True)
    with pytest.raises(DriverError, match="value_bounds"):
        prepare_driver(verified)

    payload = profile_payload()
    payload["commands"] = [c for c in payload["commands"] if c["name"] != "read_output"]
    store = InstrumentProfileStore()
    created = store.upsert_profile(payload)
    verified = store.verify_profile(created["profile_id"], confirmed=True)
    with pytest.raises(DriverError, match="read_output"):
        prepare_driver(verified)


def test_profile_hash_covers_knowledge_only(tmp_path):
    _, profile = profile_store(tmp_path)
    first = profile_hash(profile)
    profile["driver"] = {"status": "approved", "commands": []}
    profile["updated_at"] = "later"
    assert profile_hash(profile) == first
    changed = {**profile, "display_name": "Acme PSU-100 revised"}
    assert profile_hash(changed) != first


def test_hil_then_approve_and_revoke_lifecycle(tmp_path):
    store, profile = profile_store(tmp_path)
    validated = attach_hil(
        store, profile["profile_id"],
        confirmed=True, allow_writes=True, allow_output_on=True,
        transport=FakeSerialPower(),
    )
    driver = validated["driver"]
    assert driver["status"] == "approved"
    assert driver["execution_allowed"] is True
    assert driver["hil"]["passed"] is True
    assert validated["actuation_allowed"] is True
    assert validated["status"] == "verified"
    assert driver["approval"]["approved_by"] == "operator"

    revoked = revoke_driver(store, profile["profile_id"], revoked_by="operator",
                            note="wrong port")
    assert revoked["driver"]["status"] == "revoked"
    assert revoked["driver"]["execution_allowed"] is False
    assert revoked["actuation_allowed"] is False
    assert revoked["driver"]["revocation"]["revoked_by"] == "operator"


def test_approval_requires_hil_and_confirm(tmp_path):
    store, profile = profile_store(tmp_path)
    with pytest.raises(DriverError, match="human confirmation"):
        approve_driver(store, profile["profile_id"], confirmed=False)
    with pytest.raises(DriverError, match="no prepared driver"):
        approve_driver(store, profile["profile_id"], confirmed=True)


def test_profile_edit_invalidates_driver_authority(tmp_path):
    store, profile = profile_store(tmp_path)
    approved = attach_and_approve(store, profile)
    assert approved["driver"]["status"] == "approved"

    edited = store.upsert_profile({
        **profile,
        "profile_id": profile["profile_id"],
        "display_name": "Acme PSU-100 revised",
    })
    assert edited["status"] == "proposed"
    assert edited["actuation_allowed"] is False
    assert not (edited.get("driver") or {}).get("commands")
    assert driver_view(edited) is None


def test_profile_edit_changes_hash_and_blocks_stale_approval(tmp_path):
    store, profile = profile_store(tmp_path)
    approved = attach_and_approve(store, profile)
    driver = driver_view(approved)
    edited = {**profile, "display_name": "changed"}
    assert driver["profile_hash"] != profile_hash(edited)


def test_approved_driver_executes_only_bounded_declared_commands(tmp_path):
    store, profile = profile_store(tmp_path)
    approved = attach_and_approve(store, profile)
    driver = driver_view(approved)
    transport = MemoryTransport("mem:driver", responses={
        "VOLT 5.0": "OK", "OUTP OFF": "OK",
    })
    adapter = ApprovedDriverAdapter(driver, approved, transport=transport)
    described = adapter.describe()
    assert described["state"]["execution_allowed"] is True
    assert "set_output" in {cap["name"] for cap in described["capabilities"]}
    assert "set_voltage" in described["constraints"]["write_commands"]

    with pytest.raises(ValueError, match="confirm=true"):
        adapter.apply("set_voltage", value=5)
    with pytest.raises(ValueError, match="outside the approved range"):
        adapter.apply("set_voltage", value=40, confirm=True)
    result = adapter.apply("set_voltage", value=5, confirm=True)
    assert result["status"] == "success"
    assert transport.writes == ["VOLT 5.0\n"]
    stopped = adapter.stop()
    assert stopped["status"] == "stopped"
    assert transport.writes[-1] == "OUTP OFF\n"


def test_write_only_commands_do_not_wait_for_a_reply(tmp_path):
    store, profile = profile_store(tmp_path)
    approved = attach_and_approve(store, profile)
    driver = driver_view(approved)

    class NoReadTransport(MemoryTransport):
        def read(self, timeout=None):
            raise AssertionError("write-only command must not read")

    transport = NoReadTransport("mem:driver", responses={})
    adapter = ApprovedDriverAdapter(driver, approved, transport=transport)
    result = adapter.apply("set_voltage", value=5, confirm=True)
    assert result["status"] == "success"
    assert transport.writes == ["VOLT 5.0\n"]
    stopped = adapter.stop()
    assert stopped["status"] == "stopped"
    assert transport.writes[-1] == "OUTP OFF\n"
