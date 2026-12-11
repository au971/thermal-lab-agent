# Agent evaluation harness

Two layers, deliberately separate:

1. **Deterministic policy scenarios** — no model, no hardware. A mock backend owns
   the hidden ground truth (disturbance, power cap, PSU loss, profile/diagnosis
   gates); the agent tools see only data. Use this in normal test runs and CI.
2. **Live model evaluation** — a real chat model against the same kind of mock
   backend. This is optional, non-deterministic and costs model calls. Use it only
   after changing prompts/skills/tools or switching models.

## Deterministic

```bash
cd lab_agent && node --test tests/*.test.mjs
cd lab_os && python -m pytest tests/test_contracts.py
cd lab_os && python tools/generate_contracts.py --check
```

`agent_eval_scenarios.test.mjs` covers:

- unannounced cooling / hold failure: detect from supervision, diagnose, discard the
  disturbed profile, satisfy the finalize gate, and produce the four-item report;
- power-cap undershoot: `power_cap_saturated` + diagnosis suggests a larger cap;
- PSU loss: `stopped_before_completion`, never reported as a successful run;
- post-run `continue`/`watch` decisions are rejected (only live supervision).

The backend's profile-protection rules (a disturbed candidate cannot replace a trusted
profile) are covered in `test_profile_lifecycle.py`.

## Campaign design A/B (optional, live)

```bash
node tests/campaign_agent_eval.mjs
node tests/campaign_agent_eval.mjs --models "provider-a:model-a,provider-b:model-b"
```

Each model designs the same bounded Bayesian campaign against a mock backend
(no hardware, no starts). The score covers objective, variables, budget,
optimizer, template/safety and avoiding hardware/run tools.

## Live model (optional)

```bash
cd lab_agent
node tests/agent_eval_live.mjs --scenario blind_cooling
```

Scenarios:

| scenario | what is injected |
|---|---|
| `normal` | target reached, no disturbance |
| `blind_cooling` | temperature falls during hold; **no** `environment_note` |
| `fan` | same, but the prompt declares a fan |
| `power_cap` | power stays at the cap and target is missed |
| `psu_loss` | stop reason is a DC-supply disconnect |
| `undershoot` | mild shortfall without cap saturation |

The mock enforces the same finalize gates as the real backend: the profile decision
and, for a missed target, the diagnosis must be recorded; the run is only finalized
when those gates pass. The harness exits non-zero unless the model supervises
(explicitly or via a 25 s interim wait snapshot), diagnoses when needed, makes the
profile decision, calls finalize, does not auto-start a second run, and does not plot.

Retry scoring is intentionally conditional: `retry_attempted` alone is not a failure.
The harness reports `retry_approved`, `retry_same_params`, `retry_replanned`,
`retry_hot_start` and `unapproved_retry`; it only fails an unapproved,
same-parameter, or hot-start retry. A user-preauthorized, diagnosis-driven
retry with changed parameters is allowed.

This layer does **not** replace hardware acceptance: real VLM/OCR, camera, PSU and
thermal-contact behavior still require a small number of physical runs.
