#!/usr/bin/env python
"""Export the FastAPI contract to contracts/openapi.json.

The Python Pydantic models are the authoritative definition of the HTTP API.
TypeScript consumers only use generated types; this script keeps the committed
OpenAPI document in sync.

Usage (from lab_os/):
    python tools/generate_contracts.py
    python tools/generate_contracts.py --check
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
LAB_OS = ROOT / "lab_os"
CONTRACTS = ROOT / "contracts"
OPENAPI = CONTRACTS / "openapi.json"
VERSION = CONTRACTS / "version.json"


def spec_text() -> str:
    sys.path.insert(0, str(LAB_OS))
    os.chdir(LAB_OS)
    from main import app  # noqa: WPS433 (import after sys.path setup)

    spec = app.openapi()
    return json.dumps(spec, indent=2, sort_keys=True, ensure_ascii=False) + "\n"


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--check", action="store_true", help="fail if the committed OpenAPI is stale")
    args = parser.parse_args()

    text = spec_text()
    digest = hashlib.sha256(text.encode("utf-8")).hexdigest()
    version = {"schema_version": 1, "openapi_sha256": digest}

    if args.check:
        current = OPENAPI.read_text(encoding="utf-8") if OPENAPI.exists() else ""
        if current != text:
            print(f"contracts/openapi.json is stale; run python tools/generate_contracts.py", file=sys.stderr)
            return 1
        current_version = json.loads(VERSION.read_text(encoding="utf-8")) if VERSION.exists() else {}
        if current_version != version:
            print(f"contracts/version.json is stale; run python tools/generate_contracts.py", file=sys.stderr)
            return 1
        print("contracts/openapi.json is up to date")
        return 0

    CONTRACTS.mkdir(parents=True, exist_ok=True)
    OPENAPI.write_text(text, encoding="utf-8")
    VERSION.write_text(json.dumps(version, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    print(f"wrote {OPENAPI} ({digest[:12]}…)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
