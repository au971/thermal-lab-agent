from types import SimpleNamespace

from devices.adapters.camera import CameraAdapter
from devices.adapters.laser import JasperLaserAdapter, SmallLaserAdapter
from devices.adapters.power import PowerProxyAdapter
from devices.registry import create_registry


class FakePower:
    active = "mp711057"

    def __init__(self):
        self.writes = []
        self.cuts = []
        self.protection = None

    def get_devices(self):
        return [{"id": "mp711057", "name": "MP711057", "connected": True},
                {"id": "spd3303c", "name": "SPD3303C", "connected": False}]

    def get_status(self, channel="CH1"):
        return {"voltage": "12.0", "current": "0.5", "is_on": True, "channel": channel}

    def is_connected(self):
        return True

    def write_channel_params(self, channel, voltage, current, is_on):
        self.writes.append((channel, voltage, current, is_on))
        return {"status": "success"}

    def cut_output(self, channel):
        self.cuts.append(channel)
        return True

    def set_protection(self, ovp=None, ocp=None):
        self.protection = (ovp, ocp)
        return {"status": "success"}


class FakeCameraManager:
    def __init__(self):
        self.active_statuses = {"cam2": True}
        self.frame_ts = {"cam2": 123.0}
        self.toggled = []

    def get_frame_ts(self, cam_id):
        return self.frame_ts.get(cam_id)

    def get_frame(self, cam_id):
        return object() if cam_id == "cam2" else None

    def toggle_stream(self, cam_id, run):
        self.toggled.append((cam_id, run))
        return True


class FakeSmallLaser:
    port = "COM9"
    ser = SimpleNamespace(is_open=True)
    is_on = False

    def turn_on(self):
        self.is_on = True
        return {"status": "on"}

    def turn_off(self):
        self.is_on = False
        return {"status": "off"}


class FakeJasper:
    max_power_w = 30
    closed = False
    power = None

    def is_connected(self):
        return True

    def get_status(self):
        return {"shutter": "CLOSED", "power_setpoint_w": 1.0}

    def set_shutter(self, open_shutter, confirm=False):
        if open_shutter and not confirm:
            raise ValueError("confirm required")
        self.closed = not open_shutter
        return {"shutter": "OPEN" if open_shutter else "CLOSED"}

    def set_power(self, power_w):
        self.power = power_w
        return {"power_setpoint_w": power_w}

    def close_shutter(self):
        self.closed = True
        return {"shutter": "CLOSED"}


def test_power_adapter_describes_and_executes_normalized_commands():
    proxy = FakePower()
    adapter = PowerProxyAdapter(proxy=proxy)

    desc = adapter.describe()
    assert desc["device_id"] == "dc"
    assert desc["kind"] == "power_supply"
    assert desc["state"]["connected"] is True
    assert {cap["name"] for cap in desc["capabilities"]} >= {"set_output", "read_state"}
    assert desc["constraints"]["active_device"] == "mp711057"

    adapter.apply("set_output", channel="CH1", voltage=12.0, current=0.5, is_on=True)
    assert proxy.writes == [("CH1", 12.0, 0.5, True)]
    adapter.apply("set_protection", ovp=30, ocp=2)
    assert proxy.protection == (30, 2)
    stopped = adapter.stop()
    assert stopped["status"] == "stopped"
    assert proxy.cuts == ["CH1", "CH2"]


def test_camera_adapter_reports_state_and_toggles_stream():
    manager = FakeCameraManager()
    adapter = CameraAdapter("cam2", manager)

    desc = adapter.describe()
    assert desc["kind"] == "camera"
    assert desc["state"]["streaming"] is True
    assert desc["state"]["has_frame"] is True
    adapter.apply("stream_toggle", run=False)
    assert manager.toggled == [("cam2", False)]


def test_laser_adapters_expose_safe_commands():
    small = SmallLaserAdapter(FakeSmallLaser())
    assert small.apply("turn_on")["status"] == "on"
    assert small.read_state()["is_on"] is True
    assert small.apply("turn_off")["status"] == "off"

    jasper = JasperLaserAdapter(FakeJasper())
    assert jasper.apply("set_power", power_w=2.5)["power_setpoint_w"] == 2.5
    assert jasper.apply("set_shutter", open=False)["shutter"] == "CLOSED"
    assert jasper.stop()["status"] == "stopped"


def test_registry_filters_by_kind_and_capability():
    registry = create_registry([
        PowerProxyAdapter(FakePower()),
        CameraAdapter("cam2", FakeCameraManager()),
        JasperLaserAdapter(FakeJasper()),
    ])
    assert [d.device_id for d in registry.find(kind="power_supply")] == ["dc"]
    assert [d.device_id for d in registry.find(capability="set_shutter")] == ["jasper"]
    assert len(registry.describe_all()) == 3
    assert registry.require("dc").kind == "power_supply"
