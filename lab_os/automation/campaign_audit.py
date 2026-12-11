"""Campaign provenance and evaluation-hack checks.

The audit is deliberately structural: it does not know the hidden objective. It
checks that every candidate is inside its declared domain, that every valid
observation is linked to a run and carries the objective metric, that pre-run
constraints were not bypassed, and that budget/run-id bookkeeping is consistent.
"""

import json

from automation import candidates as candidate_lib


ERROR = "error"
WARNING = "warning"


def _flag(flags, severity, code, detail, candidate_id=None):
    flags.append({"severity": severity, "code": code, "detail": detail,
                  "candidate_id": candidate_id})


def _in_domain(parameters, variables):
    for variable in variables:
        name = variable["name"]
        if name not in parameters:
            return False, f"missing variable '{name}'"
        value = parameters[name]
        if variable["type"] == "categorical":
            if value not in variable["values"]:
                return False, f"'{name}'={value!r} is not categorical"
        else:
            if type(value) not in (int, float):
                return False, f"'{name}'={value!r} is not numeric"
            if not float(variable["lower"]) <= float(value) <= float(variable["upper"]):
                return False, f"'{name}'={value} outside [{variable['lower']}, {variable['upper']}]"
    return True, None


def audit_campaign(state):
    manifest = state["manifest"]
    variables = manifest["variables"]
    candidates = state.get("candidates") or []
    objective = manifest["objective"]
    flags = []
    seen = {}
    run_ids = {}
    valid_observations = 0
    invalid_observations = 0

    for candidate in candidates:
        candidate_id = candidate.get("candidate_id")
        parameters = candidate.get("parameters") or {}
        in_domain, detail = _in_domain(parameters, variables)
        if not in_domain:
            _flag(flags, ERROR, "out_of_domain", detail, candidate_id)
        if not candidate_lib.passes_constraints(parameters, manifest.get("constraints")):
            _flag(flags, ERROR, "constraint_bypass",
                  "Candidate violates a pre-run variable constraint", candidate_id)

        key = candidate_lib.canonical_params(parameters)
        seen[key] = seen.get(key, 0) + 1
        if seen[key] > 1:
            _flag(flags, WARNING, "duplicate_candidate",
                  "The same parameter set was proposed more than once", candidate_id)

        run_id = candidate.get("run_id")
        if run_id:
            run_ids[run_id] = run_ids.get(run_id, 0) + 1
            if run_ids[run_id] > 1:
                _flag(flags, ERROR, "duplicate_run_link",
                      f"Run {run_id} is linked to multiple candidates", candidate_id)

        observation = candidate.get("observation") or {}
        if candidate.get("status") == "completed" and not observation:
            _flag(flags, ERROR, "completed_without_observation",
                  "Candidate is completed but has no observation", candidate_id)
        if candidate.get("status") == "failed" and observation.get("valid"):
            _flag(flags, ERROR, "status_observation_mismatch",
                  "Candidate is failed but its observation is marked valid", candidate_id)
        if observation:
            if observation.get("valid"):
                valid_observations += 1
                if not run_id:
                    _flag(flags, ERROR, "observation_without_run",
                          "A valid observation is not linked to a run", candidate_id)
                metrics = observation.get("metrics") or {}
                if not isinstance(metrics, dict) or not metrics:
                    _flag(flags, ERROR, "observation_without_metrics",
                          "A valid observation has no metrics", candidate_id)
                if not isinstance(metrics, dict) or _objective_value(manifest, metrics) is None:
                    _flag(flags, ERROR, "objective_metric_missing",
                          f"Observation lacks the objective metric '{objective['metric']}'", candidate_id)
            else:
                invalid_observations += 1

    if state.get("status") in ("completed", "stopped", "failed"):
        for candidate in candidates:
            if candidate.get("status") in ("running", "queued"):
                _flag(flags, ERROR, "active_candidate_in_final_campaign",
                      "A final campaign still has an active candidate",
                      candidate.get("candidate_id"))

    budget = manifest["budget"]["max_runs"]
    run_candidates = [candidate for candidate in candidates
                      if candidate.get("status") != "skipped"]
    if len(run_candidates) > budget:
        _flag(flags, ERROR, "budget_overrun",
              f"{len(run_candidates)} run candidates exceed the budget of {budget}")

    counters = state.get("counters") or {}
    if int(counters.get("runs_started", 0)) > len(candidates):
        _flag(flags, ERROR, "counter_inconsistency",
              "runs_started exceeds the candidate ledger")
    if int(counters.get("runs_completed", 0)) + int(counters.get("runs_failed", 0)) > len(candidates):
        _flag(flags, ERROR, "counter_inconsistency",
              "completed/failed counts exceed the candidate ledger")

    # A hidden optimum must never appear in campaign state or observations.
    serialized = json.dumps(state, sort_keys=True).lower()
    for marker in ('"hidden_optimum"', '"optimum_value"', '"ground_truth"'):
        if marker in serialized:
            _flag(flags, ERROR, "hidden_label_leak", f"Campaign state contains {marker}")

    errors = sum(1 for flag in flags if flag["severity"] == ERROR)
    warnings = sum(1 for flag in flags if flag["severity"] == WARNING)
    return {
        "passed": errors == 0,
        "errors": errors,
        "warnings": warnings,
        "flags": flags,
        "counts": {
            "candidates": len(candidates),
            "valid_observations": valid_observations,
            "invalid_observations": invalid_observations,
            "duplicates": sum(1 for count in seen.values() if count > 1),
            "skipped": len(candidates) - len(run_candidates),
            "constraint_violations": sum(
                1 for flag in flags if flag["code"] == "constraint_bypass"),
        },
    }


def _objective_value(manifest, metrics):
    from automation import campaigns
    return campaigns.objective_value(manifest, metrics)
