import pytest

from devices import sila2 as sila2_device
from devices.opcua import OpcUaAdapter, OpcUaError, OpcUaSession, opcua_adapter_from_profile


class FakeOpcUaSession:
    def __init__(self, values=None, error=None):
        self.values = values or {}
        self.error = error
        self.calls = []
        self.writes = []

    def read_nodes(self, nodes):
        self.calls.append(nodes)
        if self.error:
            raise self.error
        return self.values

    def write_nodes(self, values):
        self.writes.append(values)
        return values


def test_opcua_adapter_exposes_read_only_nodes_and_never_writes():
    session = FakeOpcUaSession({"temperature": 42.5, "door_open": False})
    adapter = OpcUaAdapter(
        "opc.tcp://127.0.0.1:4840", {"temperature": "ns=2;i=1", "door_open": "ns=2;i=2"},
        kind="oven", device_id="opcua:oven", profile_id="acme-oven", session=session,
    )
    described = adapter.describe()
    assert described["state"]["probed"] is False
    assert described["state"]["read_only"] is True
    assert session.calls == []
    names = {cap["name"] for cap in described["capabilities"]}
    assert {"read_state", "read_temperature", "read_door_open"} <= names

    probed = adapter.probe()
    assert probed["connected"] is True
    assert probed["values"] == {"temperature": 42.5, "door_open": False}
    assert session.calls == [{"temperature": "ns=2;i=1", "door_open": "ns=2;i=2"}]
    with pytest.raises(ValueError, match="read-only"):
        adapter.apply("write_temperature", value=50)


def test_opcua_writes_require_confirmation_and_respect_bounds():
    session = FakeOpcUaSession({"temperature": 42.5})
    adapter = OpcUaAdapter(
        "opc.tcp://127.0.0.1:4840", {"temperature": "ns=2;i=1"},
        kind="oven", device_id="opcua:oven",
        writes={"setpoint": {"node_id": "ns=2;i=3", "min": 0, "max": 100, "unit": "C"}},
        all_off={"ns=2;i=3": 0},
        session=session,
    )
    described = adapter.describe()
    assert described["state"]["execution_allowed"] is True
    assert described["constraints"]["read_only"] is False
    names = {cap["name"]: cap for cap in described["capabilities"]}
    assert names["write_setpoint"]["read_only"] is False

    with pytest.raises(ValueError, match="confirm=true"):
        adapter.apply("write_setpoint", value=50)
    with pytest.raises(ValueError, match="outside the approved range"):
        adapter.apply("write_setpoint", value=150, confirm=True)
    result = adapter.apply("write_setpoint", value=55, confirm=True)
    assert result["status"] == "success"
    assert session.writes == [{"ns=2;i=3": 55.0}]

    stopped = adapter.stop()
    assert stopped["status"] == "stopped"
    assert session.writes[-1] == {"ns=2;i=3": 0}


def test_opcua_writes_are_not_exposed_without_a_write_map():
    session = FakeOpcUaSession()
    adapter = OpcUaAdapter("opc.tcp://127.0.0.1:4840", {"t": "ns=2;i=1"}, session=session)
    assert adapter.constraints()["execution_allowed"] is False
    with pytest.raises(ValueError, match="read-only"):
        adapter.apply("write_setpoint", value=1, confirm=True)


def test_opcua_profile_parses_declared_writes():
    profile = {
        "profile_id": "acme-oven",
        "transport": {
            "type": "opcua",
            "address_hint": "opc.tcp://127.0.0.1:4840",
            "nodes": {"temperature": "ns=2;i=1"},
            "writes": {"setpoint": {"node_id": "ns=2;i=3", "min": 0, "max": 100}},
            "all_off": {"ns=2;i=3": 0},
            "settings": {"allow_writes": True},
        },
    }
    adapter = opcua_adapter_from_profile(profile)
    assert adapter.constraints()["execution_allowed"] is True
    assert adapter.writes["setpoint"]["node_id"] == "ns=2;i=3"


def test_opcua_probe_failure_is_reported():
    adapter = OpcUaAdapter(
        "opc.tcp://127.0.0.1:4840", {"temperature": "ns=2;i=1"},
        session=FakeOpcUaSession(error=RuntimeError("connection refused")),
    )
    result = adapter.probe()
    assert result["connected"] is False
    assert "connection refused" in result["error"]


def test_opcua_endpoint_validation():
    with pytest.raises(OpcUaError, match="opc.tcp"):
        OpcUaSession("http://example.test")
    with pytest.raises(OpcUaError, match="at least one"):
        OpcUaAdapter("opc.tcp://127.0.0.1:4840", {})


def test_opcua_adapter_from_verified_profile_shape():
    profile = {
        "profile_id": "acme-oven",
        "kind": "oven",
        "transport": {
            "type": "opcua",
            "address_hint": "opc.tcp://127.0.0.1:4840",
            "nodes": {"temperature": "ns=2;i=1"},
            "settings": {},
        },
    }
    adapter = opcua_adapter_from_profile(profile)
    assert adapter.device_id == "profile:acme-oven"
    assert adapter.profile_id == "acme-oven"
    assert adapter.kind == "oven"
    assert opcua_adapter_from_profile({"transport": {"type": "serial"}}) is None


class FakeSilaSession:
    def __init__(self):
        self.calls = []
        self.values = {"CurrentTemperature": 42.5}

    def read_property(self, feature, prop):
        self.calls.append(("read", feature, prop))
        return self.values.get(prop, 0)

    def call_command(self, feature, command, argument, value):
        self.calls.append(("call", feature, command, argument, value))
        return "OK"


def test_sila2_adapter_executes_only_declared_bounded_commands():
    from devices.sila2 import Sila2Adapter

    session = FakeSilaSession()
    adapter = Sila2Adapter(
        "127.0.0.1", 50052,
        commands={"setpoint": {
            "feature": "OvenService", "command": "SetTemperature",
            "argument": "Temperature", "min": 0, "max": 100, "unit": "C",
        }},
        reads={"temperature": {"feature": "OvenService", "property": "CurrentTemperature"}},
        stop_command={"feature": "OvenService", "command": "SetTemperature",
                      "argument": "Temperature", "value": 0},
        session=session,
    )
    assert adapter.probe()["values"] == {"temperature": 42.5}
    assert adapter.constraints()["execution_allowed"] is True
    with pytest.raises(ValueError, match="confirm=true"):
        adapter.apply("write_setpoint", value=50)
    with pytest.raises(ValueError, match="outside the approved range"):
        adapter.apply("write_setpoint", value=120, confirm=True)
    assert adapter.apply("write_setpoint", value=50, confirm=True)["status"] == "success"
    assert session.calls[-1] == ("call", "OvenService", "SetTemperature", "Temperature", 50.0)
    assert adapter.stop()["status"] == "stopped"
    assert session.calls[-1][-1] == 0


def test_sila2_profile_factory_is_allowlisted():
    from devices.sila2 import sila2_adapter_from_profile

    profile = {
        "profile_id": "acme-oven",
        "kind": "oven",
        "transport": {
            "type": "sila2", "address_hint": "127.0.0.1:50052",
            "operations": {"setpoint": {
                "feature": "OvenService", "command": "SetTemperature",
                "argument": "Temperature", "min": 0, "max": 100,
            }},
            "properties": {"temperature": {
                "feature": "OvenService", "property": "CurrentTemperature",
            }},
            "settings": {"allow_writes": True},
        },
    }
    adapter = sila2_adapter_from_profile(profile)
    assert adapter.device_id == "profile:acme-oven"
    assert adapter.commands["setpoint"]["max"] == 100
    assert sila2_adapter_from_profile({"transport": {"type": "serial"}}) is None


class _FakeProperty:
    def __init__(self, value):
        self.value = value

    def get(self):
        return self.value


class _FakeService:
    ServerName = _FakeProperty("Acme Oven")
    ServerType = _FakeProperty("OvenServer")
    ServerVersion = _FakeProperty("1.2")
    ServerUUID = _FakeProperty("uuid-1")
    ImplementedFeatures = _FakeProperty(["SiLAService", "OvenService"])


class _FakeClient:
    SiLAService = _FakeService()


class _FakeBrowser:
    clients = [_FakeClient()]

    def __enter__(self):
        return self

    def __exit__(self, *args):
        return False


def test_sila2_discovery_is_read_only_and_deduplicates(monkeypatch):
    import importlib
    discovery = importlib.import_module("sila2.discovery")
    monkeypatch.setattr(discovery, "SilaDiscoveryBrowser", lambda **kwargs: _FakeBrowser())
    result = sila2_device.discover_sila2(timeout=0.2)
    assert result["count"] == 1
    server = result["servers"][0]
    assert server["name"] == "Acme Oven"
    assert server["uuid"] == "uuid-1"
    assert "allowlisted" in result["note"]


def test_opcua_writes_a_real_local_server():
    pytest.importorskip("asyncua")
    import asyncio
    import threading
    from asyncua import Server

    url = "opc.tcp://127.0.0.1:48404"
    ready = threading.Event()
    stop = threading.Event()
    nodeids = []

    async def serve():
        server = Server()
        await server.init()
        server.set_endpoint(url)
        idx = await server.register_namespace("urn:lab-os:test-write")
        obj = await server.nodes.objects.add_object(idx, "Oven")
        var = await obj.add_variable(idx, "Setpoint", 20.0)
        await var.set_writable(True)
        nodeids.append(var.nodeid.to_string())
        await server.start()
        ready.set()
        while not stop.is_set():
            await asyncio.sleep(0.05)
        await server.stop()

    thread = threading.Thread(target=lambda: asyncio.run(serve()), daemon=True)
    thread.start()
    try:
        assert ready.wait(10), "OPC UA test server did not start"
        adapter = OpcUaAdapter(
            url, {"setpoint": nodeids[0]}, kind="oven",
            writes={"setpoint": {"node_id": nodeids[0], "min": 0, "max": 100, "unit": "C"}},
        )
        assert adapter.apply("write_setpoint", value=55, confirm=True)["status"] == "success"
        assert adapter.probe()["values"]["setpoint"] == 55.0
        assert adapter.stop()["status"] == "noop"
    finally:
        stop.set()
        thread.join(timeout=5)


def test_opcua_reads_a_real_local_server():
    pytest.importorskip("asyncua")
    import asyncio
    import threading
    from asyncua import Server

    url = "opc.tcp://127.0.0.1:48403"
    ready = threading.Event()
    stop = threading.Event()
    nodeids = []

    async def serve():
        server = Server()
        await server.init()
        server.set_endpoint(url)
        idx = await server.register_namespace("urn:lab-os:test")
        obj = await server.nodes.objects.add_object(idx, "Oven")
        var = await obj.add_variable(idx, "Temperature", 42.5)
        await var.set_writable(False)
        nodeids.append(var.nodeid.to_string())
        await server.start()
        ready.set()
        while not stop.is_set():
            await asyncio.sleep(0.05)
        await server.stop()

    thread = threading.Thread(target=lambda: asyncio.run(serve()), daemon=True)
    thread.start()
    try:
        assert ready.wait(10), "OPC UA test server did not start"
        adapter = OpcUaAdapter(url, {"temperature": nodeids[0]}, kind="oven")
        result = adapter.probe()
        assert result["connected"] is True
        assert result["values"]["temperature"] == 42.5
    finally:
        stop.set()
        thread.join(timeout=5)


def test_missing_optional_protocol_packages_report_how_to_install(monkeypatch):
    import asyncio
    import sys

    from devices.opcua import OpcUaError, OpcUaSession

    for name in ("asyncua", "sila2", "sila2.client", "sila2.discovery"):
        monkeypatch.setitem(sys.modules, name, None)
    with pytest.raises(OpcUaError, match="requirements-optional.txt"):
        asyncio.run(OpcUaSession("opc.tcp://127.0.0.1:4840")._read({"t": "ns=2;i=1"}))
    with pytest.raises(sila2_device.Sila2DiscoveryError, match="requirements-optional.txt"):
        sila2_device.discover_sila2(timeout=0.2)
    with pytest.raises(sila2_device.Sila2Error, match="requirements-optional.txt"):
        sila2_device.Sila2Session("127.0.0.1", 50052)._client()
