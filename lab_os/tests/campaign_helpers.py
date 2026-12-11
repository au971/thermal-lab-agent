"""A stand-in agent for campaign tests.

Campaigns are agent-driven: the runner waits for a submitted candidate. Tests
that exercise the queue use this helper to submit the next unused point of a
small grid (lower / middle / upper of each numeric variable), the way the
agent would through action=submit.
"""

from itertools import product

from automation import campaign_runner, campaigns
from automation.candidates import canonical_params, passes_constraints


def _axis(variable):
    if variable["type"] == "categorical":
        return list(variable["values"])
    low, high = variable["lower"], variable["upper"]
    points = (low, (low + high) / 2, high)
    if variable["type"] == "int":
        return sorted({int(round(p)) for p in points})
    return [round(float(p), 3) for p in points]


def next_point(state):
    manifest = state["manifest"]
    variables = manifest["variables"]
    used = {canonical_params(c.get("parameters") or {}) for c in state.get("candidates") or []}
    for combo in product(*[_axis(v) for v in variables]):
        params = {v["name"]: value for v, value in zip(variables, combo)}
        if passes_constraints(params, manifest.get("constraints")) and canonical_params(params) not in used:
            return params
    raise LookupError("no unused grid point left")


def submit(campaign_id, count=1):
    """Submit ``count`` agent candidates; returns them like the old suggest did."""
    created = []
    for _ in range(count):
        state = campaigns.get_campaign(campaign_id)
        created.append(campaigns.submit_candidate(campaign_id, next_point(state))["candidate"])
    return {"candidates": created}


def agent_step(campaign_id, **kwargs):
    """One runner step; when the runner waits for the agent, submit the next point."""
    result = campaign_runner.step_campaign(campaign_id, **kwargs)
    if result.get("action") == "waiting_for_agent":
        try:
            submit(campaign_id)
        except LookupError:
            return result
        return {"action": "submitted"}
    return result
