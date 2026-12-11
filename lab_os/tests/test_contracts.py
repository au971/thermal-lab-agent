import json
import subprocess
import sys
from pathlib import Path


ROOT = Path(__file__).resolve().parents[2]
LAB_OS = ROOT / "lab_os"
CONTRACTS = ROOT / "contracts"


def test_openapi_contract_is_current():
    result = subprocess.run(
        [sys.executable, str(LAB_OS / "tools" / "generate_contracts.py"), "--check"],
        cwd=str(LAB_OS),
        capture_output=True,
        text=True,
    )
    assert result.returncode == 0, result.stderr + result.stdout


def test_openapi_contains_the_agent_facing_endpoints():
    spec = json.loads((CONTRACTS / "openapi.json").read_text(encoding="utf-8"))
    paths = spec["paths"]
    for path in [
        "/api/temp-control/result",
        "/api/temp-control/supervision",
        "/api/temp-control/finalize",
        "/api/temp-control/decision",
        "/api/protocols/run",
    ]:
        assert path in paths, path
    schemas = spec["components"]["schemas"]
    assert "ProtocolRequest" in schemas
    assert "AgentDecisionSchema" in schemas


def test_contract_schemas_are_valid_json():
    for path in sorted(CONTRACTS.glob("*.schema.json")):
        value = json.loads(path.read_text(encoding="utf-8"))
        assert value["$schema"].startswith("https://json-schema.org/"), path
