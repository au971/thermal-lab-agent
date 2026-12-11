import pytest

from instruments import research
from instruments.profiles import (
    InstrumentProfileStore,
    ProfileError,
)


def profile_payload(**overrides):
    base = {
        "vendor": "Acme",
        "model": "PSU-100",
        "kind": "power_supply",
        "transport": {"type": "serial", "address_hint": "COM9", "baudrate": 9600},
        "protocol": {"language": "scpi", "notes": "ASCII line commands"},
        "commands": [
            {"name": "identify", "request": "*IDN?", "read_only": True,
             "expected_response": "Acme"},
            {"name": "measure_voltage", "request": "MEAS:VOLT?", "read_only": True,
             "capability": "read_state"},
            {"name": "output_off", "request": "OUTP OFF", "read_only": False,
             "capability": "set_output"},
        ],
        "capabilities": [
            {"name": "read_state", "read_only": True},
            {"name": "set_output", "unit": "V", "min": 0, "max": 30},
        ],
        "limits": {"max_voltage_v": 30, "max_current_a": 5, "max_power_w": 150},
        "sources": [{"type": "manual", "value": "https://example.test/manual.pdf"}],
        "confidence": "high",
        "unknowns": ["over-temperature behaviour"],
    }
    base.update(overrides)
    return base


def test_profile_lifecycle_is_proposed_then_human_verified(tmp_path):
    store = InstrumentProfileStore()
    created = store.upsert_profile(profile_payload())
    assert created["profile_id"] == "acme-psu-100"
    assert created["status"] == "proposed"
    assert created["verified"] is False
    assert created["actuation_allowed"] is False

    with pytest.raises(ProfileError, match="explicit human confirmation"):
        store.verify_profile(created["profile_id"], confirmed=False)

    verified = store.verify_profile(created["profile_id"], confirmed=True,
                                    verified_by="operator", note="checked manual")
    assert verified["status"] == "verified"
    assert verified["verified"] is True
    assert verified["actuation_allowed"] is False
    with pytest.raises(ProfileError, match="kept for audit"):
        store.delete_profile(created["profile_id"])


def test_editing_a_verified_profile_requires_reverification(tmp_path):
    store = InstrumentProfileStore()
    created = store.upsert_profile(profile_payload())
    store.verify_profile(created["profile_id"], confirmed=True)
    edited = store.upsert_profile({**profile_payload(display_name="Acme PSU 100"),
                                   "profile_id": created["profile_id"]})
    assert edited["status"] == "proposed"
    assert edited["verified"] is False
    assert edited["actuation_allowed"] is False


def test_profiles_require_sources_and_honest_confidence(tmp_path):
    store = InstrumentProfileStore()
    with pytest.raises(ProfileError, match="at least one source"):
        store.upsert_profile(profile_payload(sources=[]))
    with pytest.raises(ProfileError, match="high confidence requires"):
        store.upsert_profile(profile_payload(
            sources=[{"type": "agent_inference", "value": "model memory"}],
            confidence="high",
        ))
    low = store.upsert_profile(profile_payload(
        sources=[{"type": "agent_inference", "value": "model memory"}],
        confidence="low",
    ))
    assert low["confidence"] == "low"


def test_commands_reject_chaining_and_undeclared_capabilities(tmp_path):
    store = InstrumentProfileStore()
    with pytest.raises(ProfileError, match="one command"):
        store.upsert_profile(profile_payload(commands=[
            {"name": "identify", "request": "*IDN?;OUTP ON", "read_only": True},
        ]))
    with pytest.raises(ProfileError, match="not declared"):
        store.upsert_profile(profile_payload(commands=[
            {"name": "identify", "request": "*IDN?", "read_only": True,
             "capability": "missing_capability"},
        ]))


def test_structured_protocol_write_maps_are_validated(tmp_path):
    store = InstrumentProfileStore()
    created = store.upsert_profile(profile_payload(
        transport={
            "type": "opcua",
            "address_hint": "opc.tcp://127.0.0.1:4840",
            "nodes": {"temperature": "ns=2;i=1"},
            "writes": {"setpoint": {"node_id": "ns=2;i=3", "min": 0, "max": 100, "unit": "C"}},
            "all_off": {"ns=2;i=3": 0},
            "settings": {"allow_writes": True},
        },
    ))
    assert created["transport"]["writes"]["setpoint"]["max"] == 100.0
    assert created["transport"]["all_off"] == {"ns=2;i=3": 0}
    with pytest.raises(ProfileError, match="max must be >= min"):
        store.upsert_profile(profile_payload(
            transport={
                "type": "opcua", "address_hint": "opc.tcp://127.0.0.1:4840",
                "nodes": {"temperature": "ns=2;i=1"},
                "writes": {"setpoint": {"node_id": "ns=2;i=3", "min": 10, "max": 0}},
            },
        ))
    sila = store.upsert_profile(profile_payload(
        transport={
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
    ))
    assert sila["transport"]["operations"]["setpoint"]["command"] == "SetTemperature"


def test_store_persists_across_instances(tmp_path):
    first = InstrumentProfileStore()
    created = first.upsert_profile(profile_payload())
    second = InstrumentProfileStore()
    assert second.require_profile(created["profile_id"])["vendor"] == "Acme"
    assert len(second.list_profiles()) == 1


def test_research_blocks_private_and_non_http_urls():
    for url in ("file:///etc/passwd", "http://localhost/", "http://127.0.0.1:8000/",
                "http://[::1]/", "http://169.254.169.254/latest/meta-data/"):
        with pytest.raises(research.ResearchError):
            research._validate_url(url)


def test_fetch_document_extracts_text_and_drops_scripts(monkeypatch):
    html_body = b"""<html><head><title>PSU-100 Manual</title></head>
    <body><script>alert('x')</script><h1>Commands</h1>
    <p>*IDN? returns the identity.</p><style>.x{}</style></body></html>"""
    monkeypatch.setattr(research, "_fetch_raw", lambda *a, **k: {
        "url": "https://example.test/manual",
        "final_url": "https://example.test/manual",
        "content_type": "text/html",
        "charset": "utf-8",
        "body": html_body,
        "truncated": False,
    })
    document = research.fetch_document("https://example.test/manual")
    assert document["title"] == "PSU-100 Manual"
    assert "Commands" in document["text"]
    assert "*IDN?" in document["text"]
    assert "alert" not in document["text"]
    assert ".x{}" not in document["text"]


def test_web_search_is_opt_in_and_decodes_results(monkeypatch):
    with pytest.raises(research.ResearchDisabled):
        research.search_web("Acme PSU-100 manual")

    monkeypatch.setenv("LAB_OS_WEB_RESEARCH", "1")
    ddg = b"""<html><body>
    <a class="result__a" href="//duckduckgo.com/l/?uddg=https%3A%2F%2Fexample.test%2Fmanual">Acme PSU-100 manual</a>
    <a class="result__snippet">Programming guide and SCPI command reference.</a>
    <a class="result__a" href="https://example.test/other">Other result</a>
    </body></html>"""
    monkeypatch.setattr(research, "_fetch_raw", lambda *a, **k: {
        "url": "https://html.duckduckgo.com/html/",
        "final_url": "https://html.duckduckgo.com/html/",
        "content_type": "text/html",
        "charset": "utf-8",
        "body": ddg,
        "truncated": False,
    })
    result = research.search_web("Acme PSU-100 manual", 2)
    assert result["provider"] == "duckduckgo-html"
    assert result["results"][0]["url"] == "https://example.test/manual"
    assert "Programming guide" in result["results"][0]["snippet"]
    assert result["results"][1]["url"] == "https://example.test/other"
