from devices.catalog import DeviceCatalog, build_catalog_probe
from devices.transport import MemoryTransport, parse_identity, probe_identity


def catalog(**kwargs):
    return DeviceCatalog(
        serial_ports=lambda: [],
        visa_resources=lambda: [],
        config_get=lambda key, default=None: kwargs.get(key, default),
    )


def test_catalog_identifies_known_and_unknown_instruments_read_only():
    transports = build_catalog_probe({
        "COM8": "multicomp pro,MP711057,SN123,FV:V5.1.0",
        "COM9": "Acme,Widget,42",
    })
    snapshot = catalog().scan(probe=True, _transports=transports)

    assert snapshot["summary"] == {
        "total": 2, "known": 1, "configured": 0, "unknown": 1,
        "unreachable": 0, "probed": True,
    }
    known, unknown = snapshot["entries"]
    assert known["status"] == "known"
    assert known["device"]["kind"] == "power_supply"
    assert known["identity"]["model"] == "MP711057"
    assert known["identity"]["firmware"] == "V5.1.0"
    assert known["read_only"] is True

    assert unknown["status"] == "unknown"
    assert unknown["known"] is False
    assert unknown["device"] is None
    assert unknown["identity"]["raw"] == "Acme,Widget,42"
    # The only command sent was the read-only identity query.
    assert transports[1].writes == ["*IDN?\n"]


def test_catalog_does_not_probe_unless_asked():
    transports = build_catalog_probe({"COM8": "multicomp pro,MP711057,SN123"})
    snapshot = catalog(mp711057_port="COM8").scan(probe=False, _transports=transports)

    entry = snapshot["entries"][0]
    assert entry["probe"] is None
    assert entry["status"] == "configured"
    assert entry["configured_role"]["kind"] == "power_supply"
    assert entry["device"] is None
    assert transports[0].writes == []


def test_catalog_prefers_identity_over_a_contradicting_configured_role():
    transports = build_catalog_probe({"COM8": "Acme,Widget,42"})
    snapshot = catalog(mp711057_port="COM8").scan(probe=True, _transports=transports)

    entry = snapshot["entries"][0]
    assert entry["status"] == "unknown"
    assert entry["known"] is False
    assert any("configured role" in reason for reason in entry["reasons"])


def test_catalog_reports_unreachable_transport():
    transport = MemoryTransport("COM7", responses={"*IDN?": "x"}, opens=False)
    snapshot = catalog().scan(probe=True, _transports=[transport])
    entry = snapshot["entries"][0]
    assert entry["status"] == "unreachable"
    assert entry["known"] is False
    assert "open failed" in entry["probe"]["error"]


def test_identity_parser_is_conservative():
    assert parse_identity("") == {}
    assert parse_identity("Vendor,Model,SN,FV:1.2.3")["firmware"] == "1.2.3"
    assert "serial" not in parse_identity("Vendor,Model")
    result = probe_identity(MemoryTransport("m", responses={"*IDN?": "V,M,S"}), timeout=0.1)
    assert result["ok"] is True
    assert result["identity"]["vendor"] == "V"
