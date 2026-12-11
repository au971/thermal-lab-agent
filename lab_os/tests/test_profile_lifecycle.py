import json
from pathlib import Path

import pytest

from automation import controller
from automation.control import profiles as control_profiles
from automation.control import runtime as control_runtime


RUN_ID = "20261121_021722"
FINISHED = "2026-11-21T02:19:04"


def _candidate(**overrides):
    profile = {
        "name": "plate_r27",
        "mode": "learned",
        "ambient_c": 29.95,
        "r_cold_ohm": 26.968,
        "target_c": 80.0,
        "target_reached": False,
        "temp_start_c": 30.1,
        "temp_end_c": 78.9,
        "rise_c": 48.95,
        "c_thermal_j_per_k": 9.466,
        "k_loss_w_per_k": 0.2015,
        "tau_sec": 46.99,
        "fit_r2": 0.996,
        "samples": 50,
        "run_id": RUN_ID,
        "fit_valid": True,
        "active": False,
        "saved_by_agent": False,
    }
    profile.update(overrides)
    return profile


def _active_profile(name, c, k, r, r2, updated="2026-11-21T01:58:45", trusted=False):
    return {
        "name": name,
        "valid": True,
        "fit_valid": True,
        "active": True,
        "r_cold_ohm": r,
        "c_thermal_j_per_k": c,
        "k_loss_w_per_k": k,
        "fit_r2": r2,
        "updated_at": updated,
        "trusted": trusted,
        "source_run_id": "source-" + name,
    }


@pytest.fixture
def lab(tmp_path, monkeypatch):
    data_dir = tmp_path / "temp_control"
    data_dir.mkdir()
    profiles = {
        "plate_r27": _active_profile("plate_r27", 9.785, 0.1991, 26.968, 0.991),
        "plate_r28": _active_profile(
            "plate_r28", 10.825, 0.2949, 27.661, 0.995,
            updated="2026-11-20T02:04:27", trusted=True,
        ),
        "copper_plate_A": _active_profile(
            "copper_plate_A", 8.5117, 0.1665, 27.412, 0.953,
            updated="2026-10-24T18:08:29",
        ),
    }
    for profile in profiles.values():
        control_profiles.save_profile(profile)
    control_profiles._append_run_history({
        "profile_used": "plate_r27", "target_c": 80.0, "final_temp": 79.5,
        "stop_reason": "completed", "valid": False, "ts": FINISHED,
    })
    monkeypatch.setattr(control_runtime, "DATA_DIR", str(data_dir))
    monkeypatch.setattr(control_runtime, "_last_result", {})
    run_dir = data_dir / RUN_ID
    run_dir.mkdir()
    summary = {
        "run_id": RUN_ID,
        "stop_reason": "completed",
        "ambient_c": 29.95,
        "target_c": 80.0,
        "target_reached": False,
        "target_reached_final": False,
        "finished_at": FINISHED,
        "max_power_w": 24.0,
        "samples": 50,
        "profile_candidate": _candidate(),
    }
    (run_dir / "summary.json").write_text(json.dumps(summary), encoding="utf-8")
    return {
        "data_dir": data_dir,
        "run_dir": run_dir,
        "summary_path": run_dir / "summary.json",
    }


def _profiles():
    return control_profiles.all_profiles()


def _history():
    return control_profiles.get_run_history()


def test_promote_replace_updates_active_profile_and_history(lab):
    result = controller.promote_profile(
        RUN_ID, "replace", target_profile="plate_r27",
        reason="completed near target; candidate is consistent and better supported",
    )

    assert result["status"] == "saved"
    profiles = _profiles()
    assert profiles["plate_r27"]["c_thermal_j_per_k"] == pytest.approx(9.466)
    assert profiles["plate_r27"]["active"] is True
    assert profiles["plate_r27"]["source_run_id"] == RUN_ID
    assert profiles["plate_r27"]["replaces"] == "source-plate_r27"
    assert "plate_r28" in profiles
    summary = json.loads(lab["summary_path"].read_text(encoding="utf-8"))
    assert summary["profile_candidate"]["profile_reviewed"] is True
    assert summary["profile_candidate"]["profile_decision"] == "replace"
    assert summary["profile_candidate"]["profile_decision_reason"]
    history = _history()
    assert history[-1]["profile_reviewed"] is True
    assert history[-1]["profile_decision"] == "replace"

    summary = json.loads(lab["summary_path"].read_text(encoding="utf-8"))
    assert summary["profile_candidate"]["active"] is True
    assert summary["profile_candidate"]["valid"] is True
    history = _history()[0]
    assert history["run_id"] == RUN_ID
    assert history["valid"] is True
    assert history["profile_saved"] is True
    assert history["profile_name"] == "plate_r27"
    assert history["strict_target_reached"] is False


def test_keep_variant_requires_and_saves_a_distinct_name(lab):
    with pytest.raises(ValueError, match="new_name"):
        controller.promote_profile(RUN_ID, "keep_variant", reason="different contact")
    with pytest.raises(ValueError, match="already exists"):
        controller.promote_profile(
            RUN_ID, "keep_variant", new_name="plate_r28", reason="different contact"
        )

    result = controller.promote_profile(
        RUN_ID, "keep_variant", new_name="plate_r27_low_contact",
        reason="different thermal contact; keep both models",
    )

    assert result["status"] == "saved"
    profiles = _profiles()
    assert profiles["plate_r27"]["c_thermal_j_per_k"] == pytest.approx(9.785)
    assert profiles["plate_r27_low_contact"]["c_thermal_j_per_k"] == pytest.approx(9.466)


def test_discard_does_not_change_active_profiles(lab):
    result = controller.promote_profile(
        RUN_ID, "discard", reason="candidate is not better than the active model"
    )

    assert result["status"] == "discarded"
    assert result["profile"] is None
    profiles = _profiles()
    assert set(profiles) == {"plate_r27", "plate_r28", "copper_plate_A"}
    summary = json.loads(lab["summary_path"].read_text(encoding="utf-8"))
    assert summary["profile_candidate"]["active"] is False
    history = _history()[0]
    assert history["profile_action"] == "discard"
    assert history["profile_saved"] is False


def test_invalid_candidate_and_resistance_mismatch_are_rejected(lab):
    summary = json.loads(lab["summary_path"].read_text(encoding="utf-8"))
    summary["profile_candidate"]["fit_valid"] = False
    lab["summary_path"].write_text(json.dumps(summary), encoding="utf-8")

    with pytest.raises(ValueError, match="not valid"):
        controller.promote_profile(
            RUN_ID, "replace", target_profile="plate_r27", reason="bad fit"
        )

    # Restore a valid candidate but make the target profile a different plate.
    summary["profile_candidate"]["fit_valid"] = True
    lab["summary_path"].write_text(json.dumps(summary), encoding="utf-8")
    control_profiles.save_profile(_active_profile("plate_r30", 9.5, 0.2, 30.4, 0.99))

    with pytest.raises(ValueError, match="different cold resistance"):
        controller.promote_profile(
            RUN_ID, "replace", target_profile="plate_r30", reason="wrong plate"
        )


def test_delete_profile_and_prune_invalid(lab):
    result = controller.delete_profile("copper_plate_A", reason="stale duplicate")
    assert result["status"] == "deleted"
    assert "copper_plate_A" not in _profiles()

    control_profiles.save_profile({"name": "bad", "valid": False})
    pruned = controller.prune_invalid_profiles()
    assert pruned["pruned"] == ["bad"]
    assert "bad" not in _profiles()


def test_auto_selection_prefers_trusted_then_fit_and_explicit_checks_resistance(lab):
    profiles = _profiles()

    assert controller._choose_warm_profile(profiles, None, 26.968)["name"] == "plate_r28"
    assert controller._choose_warm_profile(profiles, "plate_r27", 26.968)["name"] == "plate_r27"
    assert controller._choose_warm_profile(profiles, "plate_r28", 26.968)["name"] == "plate_r28"
    assert controller._choose_warm_profile(profiles, "plate_r28", 40.0) is None


def test_plan_estimator_reports_hold_peak_and_feasibility(lab):
    result = controller.estimate_temperature_plan(
        90.0, ramp_sec=100.0, max_power_w=40.0,
        ambient_c=30.0, profile_name="plate_r27",
    )
    estimate = result["profiles"][0]

    assert estimate["profile_name"] == "plate_r27"
    assert estimate["hold_power_w"] == pytest.approx(
        0.1991 * (90.0 - 30.0), rel=1e-3
    )
    assert estimate["estimated_peak_power_w"] > estimate["hold_power_w"]
    assert estimate["feasible"] is True
    assert estimate["margin_to_max_c"] == pytest.approx(10.0)

    low = controller.estimate_temperature_plan(
        90.0, ramp_sec=100.0, max_power_w=5.0,
        ambient_c=30.0, profile_name="plate_r27",
    )["profiles"][0]
    assert low["feasible"] is False
    assert low["warnings"]


def test_multiple_matching_profiles_require_explicit_selection(lab):
    profiles = _profiles()
    matches = controller._active_matching_profiles(profiles, 26.968)

    assert {profile["name"] for profile in matches} == {
        "plate_r27", "plate_r28", "copper_plate_A"
    }
    assert controller._choose_warm_profile(
        profiles, "plate_r27", 26.968
    )["name"] == "plate_r27"


def test_unreliable_disturbed_candidate_cannot_be_promoted(lab):
    summary = json.loads(lab["summary_path"].read_text(encoding="utf-8"))
    summary["profile_candidate"]["reliable"] = False
    summary["profile_candidate"]["quality_flags"] = [
        "weak_fit", "temperature_drop_under_power", "tracking_error_high",
    ]
    lab["summary_path"].write_text(json.dumps(summary), encoding="utf-8")

    with pytest.raises(ValueError, match="unreliable"):
        controller.promote_profile(
            RUN_ID, "replace", target_profile="plate_r27",
            reason="try to promote a disturbed run",
        )


def test_disturbed_candidate_cannot_replace_but_can_be_discarded(lab):
    summary = json.loads(lab["summary_path"].read_text(encoding="utf-8"))
    summary["profile_candidate"]["reliable"] = True
    summary["profile_candidate"]["disturbance_detected"] = True
    summary["profile_candidate"]["conditions"] = "fan cooling"
    lab["summary_path"].write_text(json.dumps(summary), encoding="utf-8")

    with pytest.raises(ValueError, match="disturbed"):
        controller.promote_profile(
            RUN_ID, "replace", target_profile="plate_r27",
            reason="fan-conditioned run",
        )
    assert controller.promote_profile(RUN_ID, "discard", reason="disturbed run")["status"] == "discarded"


def test_finalize_requires_profile_decision(lab):
    with pytest.raises(ValueError, match="Profile decision pending"):
        controller.finalize_temperature_run(RUN_ID)

    controller.promote_profile(RUN_ID, "discard", reason="not needed")
    with pytest.raises(ValueError, match="diagnos"):
        controller.finalize_temperature_run(RUN_ID)

    controller.record_agent_decision(
        "diagnose", "final 54.7 °C vs target 60 °C; power stayed below cap", RUN_ID
    )
    result = controller.finalize_temperature_run(RUN_ID)
    assert result["status"] == "finalized"
    summary = json.loads(lab["summary_path"].read_text(encoding="utf-8"))
    assert summary["report_finalized"] is True
    assert summary["agent_phase"] == "finalized"


def test_control_record_discard_profile_is_the_profile_decision(lab):
    # Hardware-test regression: discard_profile was recorded, finalize stayed
    # blocked on "Profile decision pending" and the agent looped.
    controller.record_agent_decision("diagnose", "final below target", RUN_ID)
    result = controller.record_agent_decision("discard_profile", "duplicate of the active fit", RUN_ID)
    assert result["profile_decision"] == "discard"
    summary = json.loads(lab["summary_path"].read_text(encoding="utf-8"))
    assert summary["profile_candidate"]["profile_reviewed"] is True
    assert summary["profile_candidate"]["profile_decision"] == "discard"
    assert [d["decision"] for d in summary["agent_decisions"]][-2:] == ["diagnose", "discard_profile"]
    assert controller.finalize_temperature_run(RUN_ID)["status"] == "finalized"
    # Repeating it changes nothing and does not re-open the gate.
    again = controller.record_agent_decision("discard_profile", "again", RUN_ID)
    assert "profile_decision" not in again


def test_finalize_requires_diagnosis_when_hold_is_not_stable(lab):
    summary = json.loads(lab["summary_path"].read_text(encoding="utf-8"))
    summary["target_reached"] = True
    summary["target_reached_final"] = True
    summary["target_held"] = False
    lab["summary_path"].write_text(json.dumps(summary), encoding="utf-8")
    controller.promote_profile(RUN_ID, "discard", reason="not needed")

    with pytest.raises(ValueError, match="hold was not stable"):
        controller.finalize_temperature_run(RUN_ID)

    controller.record_agent_decision("diagnose", "hold overshoot", RUN_ID)
    assert controller.finalize_temperature_run(RUN_ID)["status"] == "finalized"


def test_finalize_target_met_does_not_require_diagnosis(lab):
    summary = json.loads(lab["summary_path"].read_text(encoding="utf-8"))
    summary["target_reached"] = True
    summary["target_reached_final"] = True
    lab["summary_path"].write_text(json.dumps(summary), encoding="utf-8")
    controller.promote_profile(RUN_ID, "discard", reason="not needed")

    result = controller.finalize_temperature_run(RUN_ID)
    assert result["status"] == "finalized"


def test_agent_decisions_are_persisted_for_audit(lab):
    controller.record_agent_decision("replan", "fan disturbance made the first ramp unreliable", RUN_ID)

    summary = json.loads(lab["summary_path"].read_text(encoding="utf-8"))
    assert summary["agent_phase"] == "replan"
    assert summary["agent_decisions"][-1]["decision"] == "replan"
    assert "fan disturbance" in summary["agent_decisions"][-1]["reason"]


def test_decision_defaults_to_active_run_not_last_finished(lab, monkeypatch):
    active_id = "20261126_999999"
    active_dir = lab["data_dir"] / active_id
    active_dir.mkdir()
    active_summary = active_dir / "summary.json"
    active_summary.write_text(json.dumps({"run_id": active_id}), encoding="utf-8")
    before_old = json.loads(lab["summary_path"].read_text(encoding="utf-8"))

    monkeypatch.setattr(control_runtime, "_state", {"running": True, "run_id": active_id})
    monkeypatch.setattr(control_runtime, "_last_result", {"run_id": RUN_ID})
    monkeypatch.setattr(control_runtime, "_agent_decisions", [])

    result = controller.record_agent_decision("watch", "hold dip under power")

    assert result["run_id"] == active_id
    active = json.loads(active_summary.read_text(encoding="utf-8"))
    assert active["agent_decisions"][-1]["decision"] == "watch"
    after_old = json.loads(lab["summary_path"].read_text(encoding="utf-8"))
    assert after_old.get("agent_decisions") == before_old.get("agent_decisions")


def test_decision_during_start_before_run_id_does_not_touch_last_run(lab, monkeypatch):
    before_old = json.loads(lab["summary_path"].read_text(encoding="utf-8"))
    monkeypatch.setattr(control_runtime, "_state", {"running": True, "run_id": None})
    monkeypatch.setattr(control_runtime, "_last_result", {"run_id": RUN_ID})
    monkeypatch.setattr(control_runtime, "_agent_decisions", [])

    result = controller.record_agent_decision("continue", "startup decision")

    assert result["run_id"] is None
    after_old = json.loads(lab["summary_path"].read_text(encoding="utf-8"))
    assert after_old.get("agent_decisions") == before_old.get("agent_decisions")


def test_live_feedforward_must_stay_close_to_the_warm_model():
    reference = {"c_thermal_j_per_k": 10.825, "k_loss_w_per_k": 0.295}

    # A live fit that cut power and missed 60 °C.
    assert controller._feedforward_live_consistent(8.6, 0.175, reference, 0.94) is False
    # A fit that caused a real 7 °C hold dip under the old bands.
    assert controller._feedforward_live_consistent(9.2367, 0.2182, reference, 0.96) is False
    # A modest update is still allowed.
    assert controller._feedforward_live_consistent(10.2, 0.26, reference, 0.96) is True
    # A 15% lower k is already too far.
    assert controller._feedforward_live_consistent(10.2, 0.25, reference, 0.96) is False
    # A large heat-loss change must not replace a warm model either.
    assert controller._feedforward_live_consistent(10.2, 0.45, reference, 0.96) is False
    # A weak fit is never used for feedforward.
    assert controller._feedforward_live_consistent(10.2, 0.26, reference, 0.80) is False
    # With no warm model, a good live fit can initialise feedforward.
    assert controller._feedforward_live_consistent(10.2, 0.26, None, 0.96) is True


def test_public_result_exposes_one_measured_temperature(monkeypatch):
    monkeypatch.setattr(control_runtime, "_last_result", {
        "run_id": "x",
        "final_temp": 78.9,
        "final_temp_raw": 79.5,
        "final_temp_control": 79.0,
        "max_temp": 78.9,
        "max_temp_raw": 79.5,
        "max_temp_control": 79.0,
        "target_reached": False,
    })

    result = controller.get_last_result()

    assert result["final_temp"] == 79.5
    assert result["max_temp"] == 79.5
    assert "final_temp_raw" not in result
    assert "final_temp_control" not in result
    assert "max_temp_raw" not in result
    assert "max_temp_control" not in result
    assert result["target_reached"] is False
