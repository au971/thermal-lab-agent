"""Process-level feasibility checks for campaign candidates.

The queue asks whether a candidate is worth a real instrument run before it
compiles or occupies the device.  Prediction comes from a registered plant model
(see ``automation.plant_model``); this module only turns that prediction into a
feasibility result and applies the manifest's metric constraints.
"""

from dataclasses import dataclass, field

from automation import plant_model


FEASIBLE = "feasible"
UNCERTAIN = "uncertain"
INFEASIBLE = "infeasible"


@dataclass
class FeasibilityResult:
    status: str
    predicted: dict = field(default_factory=dict)
    reasons: list = field(default_factory=list)


def _constraint_ok(actual, op, expected):
    if actual is None:
        return True
    try:
        if op == "<=":
            return actual <= expected
        if op == "<":
            return actual < expected
        if op == ">=":
            return actual >= expected
        if op == ">":
            return actual > expected
        if op == "==":
            return actual == expected
        return actual != expected
    except TypeError:
        return False


def _evaluate(model: plant_model.PlantModel, manifest, candidate) -> FeasibilityResult:
    prediction = model.predict(manifest, candidate)
    if prediction.status == plant_model.INFEASIBLE:
        return FeasibilityResult(INFEASIBLE, prediction.predicted, list(prediction.reasons))
    if prediction.status == plant_model.UNCERTAIN:
        return FeasibilityResult(UNCERTAIN, prediction.predicted, list(prediction.reasons))

    reasons = []
    for constraint in manifest.get("constraints") or []:
        metric = constraint.get("metric")
        if not metric:
            continue
        actual = prediction.predicted.get(metric)
        if actual is None:
            continue
        if not _constraint_ok(actual, constraint.get("op"), constraint.get("value")):
            reasons.append(
                f"predicted {metric}={actual} violates {constraint.get('op')} {constraint.get('value')}"
            )
    if reasons:
        return FeasibilityResult(INFEASIBLE, prediction.predicted, reasons)
    return FeasibilityResult(FEASIBLE, prediction.predicted, [])


def thermal_feasibility(manifest, candidate):
    """Feasibility of a candidate under the built-in thermal model."""
    model = plant_model.get("thermal_spec")
    if model is None:
        return FeasibilityResult(UNCERTAIN, reasons=["no thermal feasibility model"])
    return _evaluate(model, manifest, candidate)


def check(manifest, candidate):
    kind = (manifest.get("template") or {}).get("kind", "thermal_spec")
    model = plant_model.get(kind)
    if model is not None:
        return _evaluate(model, manifest, candidate)
    return FeasibilityResult(UNCERTAIN, reasons=[f"no feasibility model for '{kind}'"])


def register(model):
    """Register (or replace) a plant model for its process kind."""
    plant_model.register(model, replace=True)
