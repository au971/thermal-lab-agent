"""Replaceable plant models used for pre-run feasibility.

A plant model predicts what a candidate would do before the harness spends a
real run.  It is deliberately separate from the controller and the optimizer:
the thermal model reads the learned thermal profile, the simulated-oven model is
a first-order approximation, and a future vendor/GP model only has to implement
``predict``.

Predictions are advisory evidence.  Only the deterministic controller and safety
envelope may stop a live run.
"""
from __future__ import annotations

from abc import ABC, abstractmethod
from dataclasses import dataclass, field

FEASIBLE = "feasible"
UNCERTAIN = "uncertain"
INFEASIBLE = "infeasible"


@dataclass
class PlantPrediction:
    status: str
    predicted: dict = field(default_factory=dict)
    reasons: list = field(default_factory=list)


class PlantModel(ABC):
    kind = "plant"

    @abstractmethod
    def predict(self, manifest, candidate) -> PlantPrediction:
        raise NotImplementedError

    def describe(self) -> dict:
        return {"kind": self.kind, "model": type(self).__name__}


class ThermalPlantModel(PlantModel):
    """Prediction from the learned thermal profile and plan estimator."""

    kind = "thermal_spec"

    def predict(self, manifest, candidate) -> PlantPrediction:
        template = manifest.get("template") or {}
        parameters = candidate.get("parameters") or {}
        target = parameters.get("target_c")
        power = parameters.get("max_power_w")
        ramp = parameters.get("ramp_sec")
        if target is None or power is None:
            return PlantPrediction(UNCERTAIN, reasons=["candidate lacks target/power"])
        try:
            from automation import controller  # noqa: PLC0415 - avoids hardware imports
            estimate = controller.estimate_temperature_plan(
                float(target),
                ramp_sec=float(ramp or template.get("ramp_sec") or 100),
                max_power_w=float(power),
                profile_name=template.get("profile_name"),
            )
        except Exception as exc:  # noqa: BLE001 - an unavailable estimator is not proof
            return PlantPrediction(UNCERTAIN, reasons=[f"estimator unavailable: {exc}"])

        profiles = estimate.get("profiles") or []
        if not profiles:
            return PlantPrediction(UNCERTAIN, reasons=["no matching thermal profile"])
        profile = profiles[0]
        predicted = {
            "final_temp_c": profile.get("estimated_final_c"),
            "max_steady_c": profile.get("max_steady_c_at_max_power"),
            "peak_power_w": profile.get("estimated_peak_power_w"),
            "feasible": bool(profile.get("feasible")),
        }
        if not profile.get("feasible"):
            warnings = list(profile.get("warnings") or ["plan is physically infeasible"])
            return PlantPrediction(INFEASIBLE, predicted, warnings)
        return PlantPrediction(FEASIBLE, predicted, [])


_MODELS: dict[str, PlantModel] = {
    ThermalPlantModel.kind: ThermalPlantModel(),
}


def register(model: PlantModel, *, replace: bool = False) -> None:
    if not replace and model.kind in _MODELS:
        raise ValueError(f"Plant model already registered: {model.kind}")
    _MODELS[model.kind] = model


def get(kind: str) -> PlantModel | None:
    return _MODELS.get(kind)


def all_models() -> list[PlantModel]:
    return list(_MODELS.values())
