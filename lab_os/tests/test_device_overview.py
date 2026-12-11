"""The Devices view: one row per device with online state, enabled state and lease."""

from types import SimpleNamespace

from fastapi import FastAPI
from fastapi.testclient import TestClient

from api import routes_devices, routes_power
from services import leases


class Adapter(SimpleNamespace):
    def health(self):
        if self.broken:
            raise RuntimeError("serial port vanished")
        return {"connected": self.connected, "is_on": self.is_on}


def adapter(device_id, kind, connected=True, is_on=None, broken=False):
    return Adapter(device_id=device_id, kind=kind, connected=connected, is_on=is_on, broken=broken)


def test_overview_lists_devices_with_state_enablement_and_lease_holder(monkeypatch):
    monkeypatch.setattr(routes_power, "list_bindings", lambda: {
        "active": "mp711057",
        "bindings": [
            {"device_id": "mp711057", "name": "MP711057", "binding_id": "b1", "active": True,
             "connected": True, "is_on": True, "control_eligible": True,
             "channels": [{"id": "CH1", "max_voltage_v": 30, "max_current_a": 5}]},
            {"device_id": "driver:psu_x", "name": "PSU X", "binding_id": "b2", "active": False,
             "probed": False, "channels": []},
        ],
        "available": [{"candidate_id": "spd3303c", "display_name": "SPD3303C", "ready": True}],
    })
    registry = SimpleNamespace(all=lambda: [
        adapter("dc", "power_supply"),            # the DC proxy: listed through its bindings
        adapter("driver:psu_x", "power_supply"),  # a bound driver: listed once
        adapter("laser808", "laser", connected=True, is_on=False),
        adapter("jasper", "laser", broken=True),
        adapter("cam2", "camera", connected=False),
    ])
    monkeypatch.setattr(routes_devices, "get_registry", lambda: registry)
    leases.acquire(["dc:mp711057:CH1", "camera:cam2"], "run:protocol_20261209_100000", "protocol")
    leases.acquire(["laser:jasper"], "session:web-1", "manual")
    leases.acquire(["device:sila_pump"], "run:other", "protocol")

    app = FastAPI()
    app.include_router(routes_devices.router)
    body = TestClient(app).get("/api/devices/overview").json()
    rows = {row["device_id"]: row for row in body["devices"]}

    assert list(rows) == ["mp711057", "driver:psu_x", "laser808", "jasper", "cam2"]
    mp = rows["mp711057"]
    assert (mp["kind"], mp["enabled"], mp["active"], mp["connected"], mp["is_on"]) == ("dc", True, True, True, True)
    assert mp["detail"] == "CH1: 30 V / 5 A"
    assert mp["lease"]["owner"] == "run:protocol_20261209_100000"
    assert mp["lease"]["run_id"] == "protocol_20261209_100000"   # a channel lease covers the supply row
    assert (rows["driver:psu_x"]["connected"], rows["driver:psu_x"]["state_label"]) == (None, "Not probed")
    assert rows["driver:psu_x"]["lease"] is None

    assert rows["laser808"]["enabled"] is None and rows["laser808"]["state_label"] == "Connected"
    assert rows["jasper"]["connected"] is False and "vanished" in rows["jasper"]["detail"]
    assert rows["jasper"]["lease"]["owner"] == "session:web-1" and rows["jasper"]["lease"]["run_id"] is None
    assert (rows["cam2"]["state_label"], rows["cam2"]["lease_resource"]) == ("Stream off", "camera:cam2")
    assert rows["cam2"]["lease"]["run_id"] == "protocol_20261209_100000"

    assert body["active_dc"] == "mp711057"
    assert body["available"][0]["candidate_id"] == "spd3303c"
    assert [lease["resource"] for lease in body["other_leases"]] == ["device:sila_pump"]
