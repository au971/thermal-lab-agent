# Contracts

Single source of truth for every cross-language boundary in the lab harness.

## Ownership

| Contract | Source of truth | Checked by |
|---|---|---|
| `openapi.json` | Python FastAPI/Pydantic (`main.app`), generated | `lab_os/tests/test_contracts.py` |
| `sse-events.schema.json` | This file (Node writes, Vue reads) | `shared/tests/contracts.test.mjs` |
| `temperature-control-result.schema.json` | This file (Python returns) | `shared/tests/contracts.test.mjs` |
| `supervision.schema.json` | This file (Python returns) | `shared/tests/contracts.test.mjs` |
| `device-capability.schema.json` | This file (device adapters) | `shared/tests/contracts.test.mjs` |
| `observation-health.schema.json` | This file (observation plane) | `shared/tests/contracts.test.mjs` |

Rules:

- One object has exactly one authoritative schema. Never hand-write the same
  model on both sides.
- Additive changes only: add optional fields, never remove or retype. A
  breaking change bumps `version.json`.
- `openapi.json` is generated and committed. Runtime code never runs a
  generator. No TypeScript types are generated from these files.

## Generate

```bash
# from the repository root
npm run contracts:generate      # API -> contracts/openapi.json
# or, from lab_os/
python tools/generate_contracts.py
```

## Check

```bash
npm run contracts:check                       # from the repository root
node --test shared/tests/contracts.test.mjs   # schema fixtures
```

The check regenerates to a temp file and fails if the committed
`contracts/openapi.json` is stale.

## Adding a contract

1. Change the authoritative Python model or JSON Schema.
2. Regenerate `openapi.json` if the API changed.
3. Commit the schema and any fixture changes.
4. Add a fixture to `shared/tests/contracts.test.mjs` if a consumer depends on the
   new shape.
