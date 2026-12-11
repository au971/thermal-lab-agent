import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from api import routes_power
from devices.bindings import (
    BindingConflict, BindingError, DeviceBindingStore, builtin_binding,
)


@pytest.fixture
def store():
    return DeviceBindingStore()


class FakePower:
    active = "mp711057"

    def __init__(self):
        self.calls = []

    def get_devices(self):
        return [
            {
                "id": "mp711057", "name": "MP711057", "connected": False,
                "is_on": False, "capabilities": {"channels": ["MAIN"]},
            },
            {
                "id": "spd3303c", "name": "SPD3303C", "connected": False,
                "is_on": False, "capabilities": {"channels": ["CH1", "CH2", "CH3"]},
            },
        ]

    def set_active(self, device_id):
        self.calls.append(device_id)
        self.active = device_id


def test_builtin_bindings_are_seeded_and_carry_channel_limits(store):
    bindings = store.list_bindings("dc")
    assert {row["device_id"] for row in bindings} == {"mp711057", "spd3303c"}
    mp = next(row for row in bindings if row["device_id"] == "mp711057")
    assert mp["nameplate"]["text"] == "30V/10A/300W"
    assert mp["channels"][0]["max_voltage_v"] == 30
    assert mp["channels"][0]["max_current_a"] == 10
    assert mp["control_eligible"] is True
    spd = next(row for row in bindings if row["device_id"] == "spd3303c")
    assert [channel["id"] for channel in spd["channels"]] == ["CH1", "CH2"]


def test_removed_builtin_can_be_added_back_from_available_candidates(store):
    store.delete_binding("dc_spd3303c")
    assert "spd3303c" not in {row["device_id"] for row in store.list_bindings("dc")}
    available = store.available_builtins()
    candidate = next(item for item in available if item["candidate_id"] == "builtin:spd3303c")
    assert candidate["ready"] is True
    binding = candidate["suggested_binding"]
    created = store.create_binding(binding)
    assert created["device_id"] == "spd3303c"
    with pytest.raises(BindingConflict):
        store.create_binding(binding)


def test_driver_runtime_requires_a_profile(store):
    payload = builtin_binding("spd3303c")
    payload["runtime"] = {"type": "driver", "adapter": "driver:abc"}
    with pytest.raises(BindingError, match="profile_id"):
        store.create_binding(payload)
    payload["runtime"] = {"type": "driver", "adapter": "driver:driver_abc",
                          "proposal_id": "driver_abc"}
    with pytest.raises(BindingError, match="profile_id"):
        store.create_binding(payload)
    with pytest.raises(BindingError, match="not enabled"):
        store.create_binding({**builtin_binding("spd3303c"),
                              "runtime": {"type": "profile", "adapter": "profile:x"}})


def test_binding_api_lists_adds_selects_and_removes(store, monkeypatch):
    fake = FakePower()
    monkeypatch.setattr(routes_power, "get_binding_store", lambda: store)
    monkeypatch.setattr(routes_power, "power_ctrl", fake)
    app = FastAPI()
    app.include_router(routes_power.router)
    client = TestClient(app)

    listed = client.get("/api/power/bindings")
    assert listed.status_code == 200
    assert {row["device_id"] for row in listed.json()["bindings"]} == {"mp711057", "spd3303c"}
    assert not any(item["candidate_id"].startswith("builtin:")
                   for item in listed.json()["available"])

    removed = client.delete("/api/power/bindings/dc_spd3303c")
    assert removed.status_code == 200
    assert "spd3303c" not in {row["device_id"] for row in removed.json()["devices"]}
    available = client.get("/api/power/bindings").json()["available"]
    candidate = next(item for item in available
                     if item["candidate_id"] == "builtin:spd3303c")

    re_added = client.post("/api/power/bindings", json=candidate["suggested_binding"])
    assert re_added.status_code == 201

    selected = client.post("/api/power/device", json={"device_id": "spd3303c"})
    assert selected.status_code == 200
    assert fake.active == "spd3303c"

    active_delete = client.delete("/api/power/bindings/dc_spd3303c")
    assert active_delete.status_code == 409


def test_localized_serial_permission_error_is_reported_in_english():
    error = Exception(
        "cannot open COM4: could not open port 'COM4': "
        "PermissionError(13, '拒绝访问。', None, 5)"
    )
    message = routes_power._friendly_power_error(error)
    assert "already in use" in message
    assert "拒绝访问" not in message


def _approved_profile(profile_id, address="COM4"):
    return {
        "profile_id": profile_id, "vendor": "Acme", "model": "PSU",
        "kind": "power_supply", "status": "verified",
        "limits": {"max_voltage_v": 30, "max_current_a": 10},
        "transport": {"type": "serial", "address_hint": address},
        "commands": [{"name": "identify", "request": "*IDN?", "read_only": True}],
        "sources": [{"type": "manual", "value": "manual"}],
        "driver": {
            "status": "approved", "execution_allowed": True,
            "commands": [{"name": "identify", "request": "*IDN?", "read_only": True}],
            "hil": {"passed": True},
        },
    }


def test_available_candidates_offer_only_one_driver_per_transport(monkeypatch):
    from instruments import profiles as profile_module

    profiles = [_approved_profile("psu-a"), _approved_profile("psu-b")]

    class FakeProfileStore:
        def list_profiles(self):
            return profiles

    class FakeBindingStore:
        def available_builtins(self):
            return []

    monkeypatch.setattr(profile_module, "InstrumentProfileStore", FakeProfileStore)
    monkeypatch.setattr(routes_power, "get_binding_store", lambda: FakeBindingStore())
    monkeypatch.setattr(routes_power.dc_driver, "driver_transport_addresses", lambda: set())
    monkeypatch.setattr(
        routes_power.dc_driver, "driver_binding_candidate",
        lambda prof, drv: {
            "candidate_id": f"driver:{prof['profile_id']}",
            "ready": True, "reason": "", "source": "approved_profile",
        },
    )
    candidates = routes_power._available_candidates(set(), set())
    by_id = {item["candidate_id"]: item for item in candidates}
    assert by_id["driver:psu-a"]["ready"] is True
    assert by_id["driver:psu-b"]["ready"] is False
    assert "already targets COM4" in by_id["driver:psu-b"]["reason"]


def test_builtin_mp_stays_available_when_driver_is_only_a_candidate(monkeypatch):
    from types import SimpleNamespace
    from instruments import profiles as profile_module

    profiles = [_approved_profile("psu-test")]

    class FakeProfileStore:
        def list_profiles(self):
            return profiles

    class FakeBindingStore:
        def available_builtins(self):
            return [{
                "candidate_id": "builtin:mp711057", "ready": True, "reason": "",
                "source": "builtin",
            }]

    monkeypatch.setattr(profile_module, "InstrumentProfileStore", FakeProfileStore)
    monkeypatch.setattr(routes_power, "get_binding_store", lambda: FakeBindingStore())
    monkeypatch.setattr(routes_power, "power_ctrl", SimpleNamespace(
        mp=SimpleNamespace(port="COM4", candidate_ports=lambda: ["COM4"])))
    monkeypatch.setattr(
        routes_power.dc_driver, "driver_binding_candidate",
        lambda prof, drv: {
            "candidate_id": f"driver:{prof['profile_id']}",
            "ready": True, "reason": "", "source": "approved_profile",
        },
    )
    monkeypatch.setattr(routes_power.dc_driver, "driver_transport_addresses", lambda: set())
    candidates = routes_power._available_candidates(set(), set())
    builtin = next(item for item in candidates if item["candidate_id"] == "builtin:mp711057")
    assert builtin["ready"] is True

    monkeypatch.setattr(routes_power.dc_driver, "driver_transport_addresses",
                        lambda: {"COM4"})
    candidates = routes_power._available_candidates(set(), set())
    builtin = next(item for item in candidates if item["candidate_id"] == "builtin:mp711057")
    assert builtin["ready"] is False
