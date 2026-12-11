import pytest

from devices.profile_adapter import (
    ProfileBindingError,
    ProfileReadOnlyAdapter,
    adapters_from_profiles,
)
from devices.transport import MemoryTransport
from instruments.profiles import InstrumentProfileStore


def verified_profile(tmp_path):
    store = InstrumentProfileStore()
    profile = store.upsert_profile({
        "vendor": "Acme",
        "model": "PSU-100",
        "kind": "power_supply",
        "transport": {"type": "memory", "address_hint": "mem:psu"},
        "commands": [
            {"name": "identify", "request": "*IDN?", "read_only": True,
             "expected_response": "Acme"},
            {"name": "measure_voltage", "request": "MEAS:VOLT?", "read_only": True,
             "expected_response": r"\d"},
            {"name": "set_voltage", "request": "VOLT {value}", "read_only": False},
        ],
        "capabilities": [
            {"name": "read_state", "read_only": True},
            {"name": "measure_voltage", "read_only": True, "unit": "V"},
            {"name": "set_output", "read_only": False, "unit": "V", "max": 30},
        ],
        "sources": [{"type": "manual", "value": "acme manual"}],
        "confidence": "high",
    })
    return store.verify_profile(profile["profile_id"], confirmed=True)


def test_profile_adapter_is_read_only_and_does_not_probe_on_listing(tmp_path):
    profile = verified_profile(tmp_path)
    transport = MemoryTransport("mem:psu", responses={
        "*IDN?": "Acme,PSU-100,SN1", "MEAS:VOLT?": "12.5",
    })
    adapter = ProfileReadOnlyAdapter(profile, transport=transport)

    described = adapter.describe()
    assert described["kind"] == "power_supply"
    assert described["state"]["probed"] is False
    assert described["state"]["connected"] is None
    assert transport.writes == []
    names = {cap["name"] for cap in described["capabilities"]}
    assert {"read_state", "measure_voltage"} <= names
    assert "set_output" not in names
    with pytest.raises(ValueError, match="read-only"):
        adapter.apply("set_output", voltage=5, current=1)


def test_explicit_probe_runs_only_read_only_commands(tmp_path):
    profile = verified_profile(tmp_path)
    transport = MemoryTransport("mem:psu", responses={
        "*IDN?": "Acme,PSU-100,SN1", "MEAS:VOLT?": "12.5",
    })
    adapter = ProfileReadOnlyAdapter(profile, transport=transport)
    result = adapter.probe()
    assert result["connected"] is True
    assert result["values"]["identify"]["matched"] is True
    assert result["values"]["measure_voltage"]["response"] == "12.5"
    assert all(command.strip() != "VOLT" for command in transport.writes)
    assert adapter.health()["actuation_allowed"] is False


def test_unverified_profiles_cannot_be_registered(tmp_path):
    store = InstrumentProfileStore()
    profile = store.upsert_profile({
        "vendor": "Acme", "model": "Unverified", "kind": "power_supply",
        "transport": {"type": "memory", "address_hint": "mem:x"},
        "sources": ["manual note"], "confidence": "low",
    })
    with pytest.raises(ProfileBindingError, match="verified"):
        ProfileReadOnlyAdapter(profile)
    assert adapters_from_profiles([profile]) == []


def test_probe_failure_is_reported_not_raised(tmp_path):
    profile = verified_profile(tmp_path)
    transport = MemoryTransport("mem:psu", opens=False)
    adapter = ProfileReadOnlyAdapter(profile, transport=transport)
    result = adapter.probe()
    assert result["connected"] is False
    assert "open" in result["error"]
