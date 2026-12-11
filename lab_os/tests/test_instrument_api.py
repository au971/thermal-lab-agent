from fastapi import FastAPI
from fastapi.testclient import TestClient

import api.routes_instruments as routes
import instruments.hil as hil_module
from devices.transport import MemoryTransport
from instruments.profiles import InstrumentProfileStore


PROFILE = {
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
        {"name": "output_on", "request": "OUTP ON", "read_only": False},
        {"name": "all_off", "request": "OUTP OFF", "read_only": False},
    ],
    "capabilities": [
        {"name": "read_state", "read_only": True},
        {"name": "set_output", "unit": "V", "min": 0, "max": 30},
    ],
    "limits": {"max_voltage_v": 30, "max_current_a": 5, "max_power_w": 150},
    "safety": {"all_off_command": "all_off"},
    "sources": [{"type": "manual", "value": "acme manual"}],
    "confidence": "high",
}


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


def client(tmp_path, monkeypatch):
    monkeypatch.setattr(routes, "_store", InstrumentProfileStore())
    app = FastAPI()
    app.include_router(routes.router)
    return TestClient(app)


def create_profile(http):
    response = http.post("/api/instruments/profiles", json={"profile": PROFILE})
    assert response.status_code == 200
    return response.json()


def run_hil(http, pid):
    return http.post(
        f"/api/instruments/profiles/{pid}/hil",
        json={"confirm": True, "allow_writes": True, "allow_output_on": True},
    )


def test_research_search_is_opt_in_and_fetch_blocks_local_hosts(tmp_path, monkeypatch):
    monkeypatch.delenv("LAB_OS_WEB_RESEARCH", raising=False)
    http = client(tmp_path, monkeypatch)
    search = http.post("/api/instruments/research/search", json={"query": "Acme PSU-100"})
    assert search.status_code == 422
    assert "disabled" in search.json()["detail"]
    blocked = http.post("/api/instruments/research/fetch", json={"url": "http://127.0.0.1:8000/"})
    assert blocked.status_code == 422


def test_new_profile_is_proposed_and_prepares_a_driver(tmp_path, monkeypatch):
    http = client(tmp_path, monkeypatch)
    profile = create_profile(http)
    assert profile["status"] == "proposed"
    assert profile["actuation_allowed"] is False
    assert profile["driver"] is None


def test_hil_on_proposed_profile_auto_approves(tmp_path, monkeypatch):
    http = client(tmp_path, monkeypatch)
    profile = create_profile(http)
    pid = profile["profile_id"]

    plan = http.get(f"/api/instruments/profiles/{pid}/hil/plan")
    assert plan.status_code == 200
    assert plan.json()["requires_output_cycle"] is True
    monkeypatch.setattr(hil_module, "transport_for_profile",
                        lambda _profile: FakeSerialPower())
    unarmed = http.post(f"/api/instruments/profiles/{pid}/hil",
                        json={"confirm": True})
    assert unarmed.status_code == 422

    approved = run_hil(http, pid)
    assert approved.status_code == 200
    body = approved.json()
    assert body["status"] == "verified"
    assert body["actuation_allowed"] is True
    assert body["driver"]["status"] == "approved"
    assert body["driver"]["execution_allowed"] is True
    assert body["driver"]["approval"]["approved_by"] == "operator"


def test_delete_is_blocked_while_a_driver_binding_exists(tmp_path, monkeypatch):
    http = client(tmp_path, monkeypatch)
    profile = create_profile(http)
    pid = profile["profile_id"]
    monkeypatch.setattr(routes, "_profile_binding",
                        lambda _id: {"binding_id": "dc_driver_1"})
    blocked = http.delete(f"/api/instruments/profiles/{pid}")
    assert blocked.status_code == 409


def test_disable_driver_demotes_profile_then_delete(tmp_path, monkeypatch):
    http = client(tmp_path, monkeypatch)
    profile = create_profile(http)
    pid = profile["profile_id"]
    monkeypatch.setattr(hil_module, "transport_for_profile",
                        lambda _profile: FakeSerialPower())
    approved = run_hil(http, pid)
    assert approved.status_code == 200
    assert approved.json()["driver"]["status"] == "approved"

    revoked = http.post(f"/api/instruments/profiles/{pid}/revoke-driver",
                        json={"revoked_by": "test", "note": "wrong port"})
    assert revoked.status_code == 200
    assert revoked.json()["driver"]["status"] == "revoked"
    assert revoked.json()["status"] == "proposed"
    deleted = http.delete(f"/api/instruments/profiles/{pid}")
    assert deleted.status_code == 200
