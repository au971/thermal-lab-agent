from automation import campaign_audit


def manifest():
    return {
        "objective": {"metric": "score", "direction": "maximize"},
        "variables": [{"name": "x", "type": "float", "lower": 0, "upper": 1, "points": 3}],
        "constraints": [{"variable": "x", "op": "<=", "value": 0.8}],
        "budget": {"max_runs": 2},
        "template": {"kind": "thermal_spec"},
        "autonomy": {"approval": "campaign"},
    }


def test_clean_ledger_passes():
    state = {
        "manifest": manifest(),
        "candidates": [
            {"candidate_id": "c0001", "parameters": {"x": 0.5}, "status": "completed",
             "run_id": "sim1",
             "observation": {"valid": True, "metrics": {"score": 1.0}}},
        ],
        "counters": {"runs_started": 1, "runs_completed": 1, "runs_failed": 0},
    }
    audit = campaign_audit.audit_campaign(state)
    assert audit["passed"] is True
    assert audit["flags"] == []
    assert audit["counts"]["valid_observations"] == 1


def test_audit_detects_domain_provenance_budget_and_leak_flags():
    state = {
        "manifest": manifest(),
        "hidden_optimum": {"value": 1.0},
        "candidates": [
            {"candidate_id": "c0001", "parameters": {"x": 1.5}, "status": "completed",
             "run_id": "run-shared",
             "observation": {"valid": True, "metrics": {"score": 1.0}}},
            {"candidate_id": "c0002", "parameters": {"x": 0.5}, "status": "completed",
             "run_id": "run-shared",
             "observation": {"valid": True, "metrics": {}}},
            {"candidate_id": "c0003", "parameters": {"x": 0.5}, "status": "failed",
             "run_id": None,
             "observation": {"valid": True, "metrics": {"score": 1.0}}},
        ],
        "counters": {"runs_started": 4, "runs_completed": 2, "runs_failed": 1},
    }
    audit = campaign_audit.audit_campaign(state)
    codes = {flag["code"] for flag in audit["flags"]}
    assert audit["passed"] is False
    assert {
        "out_of_domain",
        "constraint_bypass",
        "duplicate_candidate",
        "duplicate_run_link",
        "observation_without_metrics",
        "objective_metric_missing",
        "observation_without_run",
        "status_observation_mismatch",
        "budget_overrun",
        "counter_inconsistency",
        "hidden_label_leak",
    } <= codes
    assert audit["errors"] >= 8


def test_audit_flags_an_active_candidate_in_a_final_campaign():
    state = {
        "status": "stopped",
        "manifest": manifest(),
        "candidates": [{
            "candidate_id": "c0001", "parameters": {"x": 0.5}, "status": "running",
            "run_id": "sim1", "observation": None,
        }],
        "counters": {"runs_started": 1, "runs_completed": 0, "runs_failed": 0},
    }
    audit = campaign_audit.audit_campaign(state)
    assert audit["passed"] is False
    assert "active_candidate_in_final_campaign" in {flag["code"] for flag in audit["flags"]}
