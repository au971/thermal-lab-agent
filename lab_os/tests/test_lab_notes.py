"""Lab notebook: storage, search, API, protocol auto-notes and lab.notes."""

from datetime import datetime, timedelta, timezone

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from api import routes_notes
from automation.protocol_capabilities import ProtocolCapabilityProvider
from lab_sdk.errors import ProtocolError
from lab_sdk.runner import run_protocol
from lab_sdk.session import LabSession
from lab_sdk.validator import validate_protocol
from services import lab_notes


@pytest.fixture
def client():
    app = FastAPI()
    app.include_router(routes_notes.router)
    return TestClient(app)


def test_add_get_and_delete_a_note():
    note = lab_notes.add(hypothesis="Plate reaches 50 °C at 6 W", confidence=0.7,
                         tags=["Copper", "copper", " 50C "], run_id="r1")
    assert note["tags"] == ["copper", "50c"]
    assert note["source"] == "agent"
    assert lab_notes.get(note["id"])["hypothesis"] == "Plate reaches 50 °C at 6 W"
    assert lab_notes.delete(note["id"]) == {"deleted": note["id"]}
    with pytest.raises(lab_notes.NoteNotFound):
        lab_notes.get(note["id"])


def test_a_note_needs_text_and_a_valid_confidence():
    with pytest.raises(ValueError, match="at least one"):
        lab_notes.add(tags=["empty"])
    with pytest.raises(ValueError, match="between 0 and 1"):
        lab_notes.add(conclusion="x", confidence=1.5)
    with pytest.raises(ValueError, match="unknown note fields"):
        lab_notes.add(conclusion="x", colour="red")


def test_search_by_words_tags_links_and_time():
    old = lab_notes.add(conclusion="Overshoot at 85 °C target", tags=["overshoot"], run_id="r1")
    lab_notes.add(observed="Laser shutter stuck", tags=["laser"], campaign_id="c1")
    new = lab_notes.add(hypothesis="Slower ramp avoids overshoot", tags=["overshoot", "ramp"])

    assert [n["id"] for n in lab_notes.search(q="overshoot")] == [new["id"], old["id"]]
    assert [n["id"] for n in lab_notes.search(q="overshoot target")] == [old["id"]]
    assert [n["id"] for n in lab_notes.search(tags=["overshoot", "ramp"])] == [new["id"]]
    assert [n["observed"] for n in lab_notes.search(campaign_id="c1")] == ["Laser shutter stuck"]
    assert [n["id"] for n in lab_notes.search(run_id="r1")] == [old["id"]]
    future = (datetime.now(timezone.utc) + timedelta(hours=1)).isoformat()
    assert lab_notes.search(since=future) == []
    assert len(lab_notes.search(until=future)) == 3
    assert len(lab_notes.search(limit=1)) == 1
    with pytest.raises(ValueError, match="since"):
        lab_notes.search(since="yesterday")


def test_notes_http_api(client):
    created = client.post("/api/notes", json={
        "title": "Calibration", "observed": "k = 0.21 W/K", "tags": ["calibration"],
        "confidence": 0.8, "run_id": "r7"})
    assert created.status_code == 200
    note_id = created.json()["id"]
    found = client.get("/api/notes", params={"q": "calibration", "tags": ["calibration"]}).json()
    assert found["count"] == 1 and found["notes"][0]["run_id"] == "r7"
    assert client.get(f"/api/notes/{note_id}").json()["observed"] == "k = 0.21 W/K"
    assert client.post("/api/notes", json={"tags": ["x"]}).status_code == 422
    assert client.post("/api/notes", json={"conclusion": "x", "confidence": 2}).status_code == 422
    assert client.get("/api/notes", params={"since": "not a date"}).status_code == 422
    assert client.delete(f"/api/notes/{note_id}").status_code == 200
    assert client.get(f"/api/notes/{note_id}").status_code == 404


def test_protocol_science_becomes_one_note_per_run():
    science = {"hypothesis": "6 W holds 45 °C", "expected": "45 +/- 1 °C", "observed": [44.8, 45.1],
               "decision": {"action": "accept", "reason": "both replicates in band", "confidence": 0.9}}
    note = lab_notes.record_protocol_run("r1", science, status="succeeded", name="Hold 45",
                                         campaign_id="c1", session_id="web-1")
    assert note["source"] == "protocol"
    assert note["conclusion"] == "accept: both replicates in band"
    assert note["confidence"] == 0.9
    assert note["observed"] == "44.8; 45.1"
    assert note["failure_reason"] is None
    assert note["tags"] == ["protocol"]
    again = lab_notes.record_protocol_run("r1", {**science, "next": "repeat at 50 °C"},
                                          status="succeeded")
    assert again["id"] == note["id"]
    assert again["conclusion"] == "accept: both replicates in band; next: repeat at 50 °C"
    assert len(lab_notes.search(run_id="r1")) == 1


def test_failed_runs_and_plain_decisions_are_recorded():
    note = lab_notes.record_protocol_run("r2", {"decision": "retest", "notes": "disturbed"},
                                         status="failed", exit_reason="error")
    assert note["conclusion"] == "retest (disturbed)"
    assert note["failure_reason"] == "error"
    assert note["tags"] == ["protocol", "failed"]
    assert lab_notes.record_protocol_run("r3", {}, status="succeeded") is None
    assert lab_notes.record_protocol_run("r4", None, status="succeeded") is None


def test_lab_notes_inside_a_protocol_are_linked_to_the_run():
    provider = ProtocolCapabilityProvider(run_id="run-9", campaign_id="c2", session_id="web-2")
    session = LabSession(provider)
    source = (
        "lab.notes.add(hypothesis='ramp 2x slower', tags=['ramp'])\n"
        "found = lab.notes.search(q='slower', tags=['ramp'])\n"
        "lab.record('found', len(found))\n"
    )
    assert validate_protocol(source) == []
    run_protocol(source, session)
    note = lab_notes.search(q="slower")[0]
    assert (note["source"], note["run_id"], note["campaign_id"], note["session_id"]) == (
        "protocol", "run-9", "c2", "web-2")
    with pytest.raises(ProtocolError, match="lab.notes.add"):
        session.notes.add(tags=["nothing"])


def test_lab_notes_needs_a_provider_that_supports_it():
    class Bare:
        pass

    with pytest.raises(ProtocolError, match="not available"):
        LabSession(Bare()).notes.search(q="x")
