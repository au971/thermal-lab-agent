import csv
import glob
import json
from threading import Event
from unittest.mock import Mock

import pytest

from automation import controller
from automation.control import profiles as control_profiles
from automation.control import runtime as control_runtime


class FakeLabOsClient:
    def __init__(self, fail_start=False):
        self.fail_start = fail_start
        self.started_monitor = None
        self.reads = []
        self.stopped = False
        self.history = []

    def start_monitor(self, **kwargs):
        self.started_monitor = kwargs
        if self.fail_start:
            raise RuntimeError("monitor unavailable")
        return {
            "monitor_id": "monitor-1",
            "batch_id": "batch-1",
            "plan_id": "copper",
            "plan_name": "copper",
        }

    def read_vlm(self, cam_id, **kwargs):
        self.reads.append((cam_id, kwargs))
        return {"valid": True, "temp_c": 30.0, "error": None}

    def stop_monitor(self):
        self.stopped = True
        return {"status": "success"}


def _run(monkeypatch, tmp_path, fake, power=(10.0, 1.0, True), max_temp=100.0, target=40.0):
    monkeypatch.setattr(control_runtime, "_max_temp_jump", lambda _dt: 100.0)
    monkeypatch.setattr(control_runtime, "lab_os_client", fake)
    monkeypatch.setattr(control_runtime, "DATA_DIR", str(tmp_path))
    monkeypatch.setattr(control_runtime, "get_video_manager", lambda: Mock())
    monkeypatch.setattr(control_runtime, "_read_power", lambda channel: power)
    monkeypatch.setattr(control_runtime, "_energize", lambda *args: True)
    monkeypatch.setattr(control_runtime, "_fit_thermal_model", lambda samples, ambient: (None, None, None))
    monkeypatch.setattr(control_profiles, "_append_run_history", lambda row: fake.history.append(row))
    monkeypatch.setattr(control_runtime, "broadcast_event", lambda *args, **kwargs: None)
    monkeypatch.setattr(control_runtime, "power_ctrl", Mock())
    monkeypatch.setattr(control_runtime, "_stop_event", Event())
    monkeypatch.setattr(control_runtime, "_state", controller.get_status())
    monkeypatch.setattr(control_runtime, "_last_result", {})

    cfg = {
        "channel": "CH1",
        "cam_id": "cam2",
        "target_c": target,
        "ramp_sec": 0.2,
        "hold_sec": 0.0,
        "max_temp_c": max_temp,
        "max_current_a": 10.0,
        "max_voltage_v": 30.0,
        "max_power_w": 20.0,
        "sample_interval_sec": 0.05,
        "profile_name": None,
        "cool_sec": 0.0,
        "sample_sec": 10.0,
        "ambient": 30.0,
        "probe_r": 27.0,
        "known_profile": False,
        "warm_model": None,
        "plan_id": "copper",
        "request_started_at": "2026-01-01T00:00:00",
    }

    controller._run(cfg)
    summary_path = glob.glob(str(tmp_path / "*" / "summary.json"))[0]
    with open(summary_path, encoding="utf-8") as f:
        return json.load(f)


class HotLabOsClient(FakeLabOsClient):
    def read_vlm(self, cam_id, **kwargs):
        self.reads.append((cam_id, kwargs))
        return {"valid": True, "temp_c": 60.0, "error": None}


class NearTargetLabOsClient(FakeLabOsClient):
    def read_vlm(self, cam_id, **kwargs):
        self.reads.append((cam_id, kwargs))
        return {"valid": True, "temp_c": 79.5, "error": None}


def test_safety_stop_reading_is_recorded_in_summary_and_csv(tmp_path, monkeypatch):
    fake = HotLabOsClient()

    summary = _run(monkeypatch, tmp_path, fake, max_temp=50.0)

    assert "over-temperature 60.0 °C" in summary["stop_reason"]
    assert summary["stop_temp_c"] == 60.0
    assert summary["stop_elapsed_sec"] is not None
    assert summary["max_temp_raw"] == 60.0
    csv_path = summary["csv"]
    with open(csv_path, encoding="utf-8") as f:
        rows = list(csv.DictReader(f))
    assert rows[-1]["temp_raw_c"] == "60.0"
    assert "safety stop" in rows[-1]["note"]


def test_a_finished_run_is_available_as_the_last_result(tmp_path, monkeypatch):
    _run(monkeypatch, tmp_path, FakeLabOsClient())
    result = controller.get_last_result()
    assert result["run_id"]
    assert result["target_c"] == 40.0


def test_target_reached_requires_the_raw_reading_not_a_one_degree_band(tmp_path, monkeypatch):
    fake = NearTargetLabOsClient()

    summary = _run(monkeypatch, tmp_path, fake, target=80.0)

    assert summary["max_temp_raw"] == 79.5
    assert summary["target_reached"] is False
    assert summary["target_reached_any"] is False
    assert summary["target_reached_final"] is False
    assert summary["target_held"] is None
    assert summary["target_reached_at_sec"] is None
    assert summary["closest_to_target_temp_c"] == 79.5
    assert summary["closest_to_target_delta_c"] == -0.5
    assert summary["profile_candidate"]["target_reached"] is False


def test_duration_breakdown_includes_finalization(tmp_path, monkeypatch):
    summary = _run(monkeypatch, tmp_path, FakeLabOsClient())

    parts = (
        summary["setup_sec"]
        + summary["control_total_sec"]
        + summary["cooling_actual_sec"]
        + summary["finalization_sec"]
    )
    assert summary["finalization_sec"] >= 0
    assert parts == pytest.approx(summary["total_duration_sec"], abs=0.01)


def test_hold_stability_requires_every_hold_sample_in_the_band():
    stable = controller._hold_stability(
        [
            {"phase": "hold", "temp_raw": 70.5, "valid": True},
            {"phase": "hold", "temp_raw": 69.2, "valid": True},
            {"phase": "hold", "temp_raw": 70.8, "valid": True},
        ], 70.0, 60.0, 70.8,
    )
    assert stable["target_held"] is True
    assert stable["target_held_final"] is True
    assert stable["hold_max_deviation_c"] == pytest.approx(0.8)

    overshoot = controller._hold_stability(
        [
            {"phase": "hold", "temp_raw": 70.5, "valid": True},
            {"phase": "hold", "temp_raw": 75.3, "valid": True},
            {"phase": "hold", "temp_raw": 73.8, "valid": True},
        ], 70.0, 60.0, 73.8,
    )
    assert overshoot["target_held"] is False
    assert overshoot["target_held_final"] is True
    assert overshoot["hold_max_deviation_c"] == pytest.approx(5.3)

    dip = controller._hold_stability(
        [
            {"phase": "hold", "temp_raw": 70.5, "valid": True},
            {"phase": "hold", "temp_raw": 62.8, "valid": True},
            {"phase": "hold", "temp_raw": 70.3, "valid": True},
        ], 70.0, 60.0, 70.3,
    )
    assert dip["target_held"] is False
    assert dip["target_held_final"] is True

    no_hold = controller._hold_stability([], 70.0, 0.0, 70.0)
    assert no_hold["target_held"] is None
    assert no_hold["target_held_final"] is None


def test_controller_starts_the_monitor_and_reads_fresh_temperature(tmp_path, monkeypatch):
    fake = FakeLabOsClient()

    summary = _run(monkeypatch, tmp_path, fake)

    assert fake.started_monitor["plan_id"] == "copper"
    assert fake.started_monitor["sample_sec"] == 10.0
    assert fake.started_monitor["heat_sec"] == 0.2
    assert fake.reads
    assert fake.reads[0][0] == "cam2"
    assert fake.stopped is True

    assert summary["monitor_plan"] == "copper"
    assert summary["monitor_plan_id"] == "copper"
    assert summary["monitor_batch"] == "batch-1"
    assert summary["monitor_sample_sec"] == 10.0
    assert summary["monitor_error"] is None
    assert summary["voltage_set_v"] == 30.0
    assert summary["final_voltage_measured_v"] == 10.0
    assert summary["peak_power_w"] == 10.0
    assert summary["total_duration_sec"] >= 0
    assert summary["control_samples"] >= 1
    assert summary["stop_reason"] == "completed"
    assert summary["profile_candidate"]["fit_valid"] is False
    assert summary["profile_candidate"]["active"] is False
    assert fake.history[0]["valid"] is False
    assert fake.history[0]["profile_fit_valid"] is False
    assert fake.history[0]["note"]


def test_controller_aborts_before_heating_if_the_monitor_cannot_start(tmp_path, monkeypatch):
    fake = FakeLabOsClient(fail_start=True)

    summary = _run(monkeypatch, tmp_path, fake)

    assert fake.stopped is False
    assert fake.reads == []
    assert summary["monitor_plan"] is None
    assert summary["monitor_error"]
    assert summary["stop_reason"].startswith("error:")
    assert summary["final_temp"] is None
    assert fake.history[0]["valid"] is False


def _run_spec(monkeypatch, tmp_path, fake, *, energize=None, **overrides):
    monkeypatch.setattr(control_runtime, "_max_temp_jump", lambda _dt: 100.0)
    monkeypatch.setattr(control_runtime, "lab_os_client", fake)
    monkeypatch.setattr(control_runtime, "_stop_event", Event())
    monkeypatch.setattr(control_runtime, "_state", controller.get_status())
    monkeypatch.setattr(control_runtime, "_last_result", {})
    monkeypatch.setattr(control_runtime, "get_video_manager", lambda: Mock())
    monkeypatch.setattr(control_runtime, "_read_power", lambda channel: (10.0, 1.0, True))
    monkeypatch.setattr(control_runtime, "_energize", energize or (lambda *args: True))
    monkeypatch.setattr(control_runtime, "broadcast_event", lambda *args, **kwargs: None)
    monkeypatch.setattr(control_runtime, "power_ctrl", Mock())
    monkeypatch.setattr(control_runtime, "DATA_DIR", str(tmp_path))
    cfg = {
        "name": "spec monitor test",
        "channel": "CH1",
        "cam_id": "cam2",
        "steps": [{"type": "wait", "title": "wait", "until": {"max_sec": 0.2}}],
        "max_temp_c": 100.0,
        "max_current_a": 10.0,
        "max_voltage_v": 30.0,
        "max_power_w": 20.0,
        "sample_interval_sec": 0.05,
        "sample_sec": 10.0,
        "ambient": 30.0,
        "probe_r": 27.0,
        "profile_name": None,
        "known_profile": False,
        "warm_model": None,
        "plan_id": "copper",
        "heat_sec": 0.2,
        "cool_sec": 0.0,
        "control_tuning": controller._resolve_control_tuning(),
        "strategy": "smooth",
    }
    cfg.update(overrides)
    summary = controller._run_spec(cfg)
    summary_path = glob.glob(str(tmp_path / "*" / "summary.json"))[0]
    with open(summary_path, encoding="utf-8") as f:
        saved = json.load(f)
    return summary, saved


def test_spec_starts_and_stops_the_monitor(tmp_path, monkeypatch):
    fake = FakeLabOsClient()

    summary, saved = _run_spec(monkeypatch, tmp_path, fake)

    assert fake.started_monitor["plan_id"] == "copper"
    assert fake.started_monitor["sample_sec"] == 10.0
    assert fake.stopped is True
    assert summary["monitor_plan"] == "copper"
    assert summary["monitor_batch"] == "batch-1"
    assert summary["monitor_sample_sec"] == 10.0
    assert saved["monitor_plan_id"] == "copper"


def test_spec_aborts_before_heating_if_the_monitor_cannot_start(tmp_path, monkeypatch):
    fake = FakeLabOsClient(fail_start=True)

    summary, _ = _run_spec(monkeypatch, tmp_path, fake)

    assert fake.reads == []
    assert fake.stopped is False
    assert summary["stop_reason"].startswith("error:")
    assert summary["monitor_error"]
    assert summary["samples"] == 0


def test_spec_uses_a_fixed_two_second_tick_and_monitor_sample(monkeypatch):
    spec = controller._normalize_spec({
        "cam_id": "cam2",
        "steps": [{"type": "wait", "until": {"max_sec": 10}},
                  {"type": "hold_temp", "target_c": 35, "until": {"max_sec": 20}}],
        "safety": {"max_power_w": 6},
        "sample_sec": 30,
        "sample_interval_sec": 15,
    })

    assert spec["sample_interval_sec"] == 2.0
    assert spec["sample_sec"] == 30.0
    assert spec["heat_sec"] == 20.0
    assert spec["cool_sec"] == 10.0
    assert "record" not in spec


def test_controller_stops_when_the_psu_does_not_deliver_power(tmp_path, monkeypatch):
    fake = FakeLabOsClient()

    summary = _run(monkeypatch, tmp_path, fake, power=(0.0, 0.0, False))

    assert "DC supply" in summary["stop_reason"]
    assert fake.stopped is True
    assert summary["profile_candidate"]["fit_valid"] is False
    assert summary["profile_candidate"]["active"] is False
    assert fake.history[0]["valid"] is False


def test_model_consistency_rejects_a_different_thermal_plate():
    good = {"c_thermal_j_per_k": 10.825, "k_loss_w_per_k": 0.295}
    copper = {"c_thermal_j_per_k": 8.51, "k_loss_w_per_k": 0.166}

    assert controller._model_consistent(8.5, 0.189, good) is True
    assert controller._model_consistent(19.1, 0.342, good) is False
    assert controller._model_consistent(22.35, 0.408, copper) is False
    assert controller._model_consistent(10.9, 0.30) is True


def test_strategy_defaults_to_smooth_and_allows_advanced_overrides():
    tuning = controller._resolve_control_tuning()

    assert tuning["strategy"] == "smooth"
    assert tuning["temp_filter_samples"] == 3
    assert tuning["max_power_slew_w_per_s"] == 1.5

    custom = controller._resolve_control_tuning("fast", 7, 99)
    assert custom["strategy"] == "fast"
    assert custom["temp_filter_samples"] == 7
    assert custom["max_power_slew_w_per_s"] == 50.0

    with pytest.raises(ValueError):
        controller._resolve_control_tuning("turbo")


def test_spec_normalizes_environment_note(monkeypatch):
    spec = controller._normalize_spec({
        "cam_id": "cam2",
        "steps": [{"type": "wait", "until": {"max_sec": 10}}],
        "safety": {"max_power_w": 6},
        "environment_note": "fan cooling the plate",
    })

    assert spec["environment_note"] == "fan cooling the plate"


def test_supervision_flags_a_falling_run_at_the_power_cap(monkeypatch):
    rows = []
    for index in range(5):
        rows.append({
            "elapsed": index * 2.0,
            "phase": "ramp",
            "temp_set": 60.0,
            "temp": 60.0 - index * 2.0,
            "temp_raw": 60.0 - index * 2.0,
            "temp_control": 60.0 - index * 2.0,
            "error": 8.0,
            "power": 10.0,
            "valid": True,
            "max_power": 10.0,
            "mode": "CC",
        })
    monkeypatch.setattr(control_runtime, "_supervision_samples", rows)
    monkeypatch.setattr(control_runtime, "_state", {
        **controller.get_status(), "running": True, "phase": "ramp", "target_c": 70.0,
    })

    state = controller.get_supervision(20)

    assert state["recommendation"] == "consider_stop"
    assert state["flags"]["tracking_error_high"] is True
    assert state["flags"]["power_cap_saturated"] is True
    assert state["flags"]["temp_falling_while_heating"] is True
    assert state["power_cap_ratio"] == 1.0
    assert state["temp_rate_c_per_sec"] < 0


def test_supervision_reports_the_live_phase_during_passive_cooling(monkeypatch):
    rows = [{
        "elapsed": 178.2, "phase": "hold", "temp_set": 45.0, "temp": 44.8,
        "temp_raw": 44.8, "temp_control": 45.0, "error": 0.0, "power": 2.0,
        "valid": True, "max_power": 8.0, "mode": "CC",
    }]
    monkeypatch.setattr(control_runtime, "_supervision_samples", rows)
    monkeypatch.setattr(control_runtime, "_state", {
        **controller.get_status(), "running": True, "phase": "cooling",
        "target_c": 45.0, "elapsed_sec": 195.0,
    })

    state = controller.get_supervision(20)

    assert state["phase"] == "cooling"
    assert state["stale"] is True
    assert state["run_phase"] == "cooling"
    assert state["elapsed_sec"] == 195.0
    assert state["recommendation"] == "continue"


def test_supervision_keeps_a_normal_ramp_on_continue(monkeypatch):
    rows = []
    for index in range(5):
        rows.append({
            "elapsed": index * 2.0,
            "phase": "ramp",
            "temp_set": 30.0 + index * 2.0,
            "temp": 30.0 + index * 2.0,
            "temp_raw": 30.0 + index * 2.0,
            "temp_control": 30.0 + index * 2.0,
            "error": 0.2,
            "power": 5.0,
            "valid": True,
            "max_power": 10.0,
            "mode": "CC",
        })
    monkeypatch.setattr(control_runtime, "_supervision_samples", rows)
    monkeypatch.setattr(control_runtime, "_state", {
        **controller.get_status(), "running": True, "phase": "ramp", "target_c": 60.0,
    })

    state = controller.get_supervision(20)

    assert state["recommendation"] == "continue"
    assert state["flags"]["tracking_error_high"] is False
    assert state["flags"]["temp_falling_while_heating"] is False
    assert state["temp_rate_c_per_sec"] > 0


def test_temperature_filter_removes_a_single_ocr_dip():
    window = [79.8, 80.1, 61.0, 80.0, 79.9]

    assert controller._filtered_temperature(window, 3) == 79.9
    assert controller._filtered_temperature(window, 5) == 79.9
    assert controller._filtered_temperature([], 3) is None


def test_control_temperature_rejects_downward_dips_but_tracks_upward_rise():
    # Downward outlier: keep the median.
    assert controller._control_temperature(80.0, 61.0) == 80.0
    # Upward movement: follow the latest raw reading with only a 0.5 °C margin.
    assert controller._control_temperature(79.0, 86.0) == 85.5
    # Small differences: median still wins.
    assert controller._control_temperature(80.0, 80.2) == 80.0


def test_amp_rate_clamp_never_turns_a_zero_command_back_on():
    assert controller._amp_rate_limit(0.0, 0.9) == 0.0
    assert controller._amp_rate_limit(0.01, 0.9) == 0.0
    # Normal downward changes still use the coarse amp guard.
    assert controller._amp_rate_limit(0.1, 0.9) == 0.4
    # Upward changes are limited too.
    assert controller._amp_rate_limit(2.0, 0.9) == 1.4


def test_power_slew_limits_normal_changes_but_zero_is_immediate():
    # 0.60 A into 27 ohm is 9.72 W. At 2.5 W/s over 2 s the command may only
    # rise to 14.72 W, i.e. sqrt(14.72/27) A.
    limited = controller._limit_power_slew(
        0.86, 0.60, 16.2, 0.60, 27.0, 2.5, 2.0
    )
    assert limited == pytest.approx((14.72 / 27.0) ** 0.5, abs=1e-6)

    # A downward change is bounded too.
    lowered = controller._limit_power_slew(
        0.50, 0.90, 24.3, 0.90, 27.0, 2.5, 2.0
    )
    assert lowered == pytest.approx(((0.9 ** 2 * 27.0 - 5.0) / 27.0) ** 0.5, abs=1e-6)

    # A measured power that lags the previous command is the real starting
    # point; the next command may only add another slew step from it.
    measured = controller._limit_power_slew(
        0.86, 0.60, 16.2, 0.60, 27.0, 1.5, 2.0, measured_power=3.6
    )
    assert measured == pytest.approx(((3.6 + 3.0) / 27.0) ** 0.5, abs=1e-6)

    # But cutting to zero is a safety action and must not be ramped.
    assert controller._limit_power_slew(
        0.0, 0.90, 24.3, 0.90, 27.0, 2.5, 2.0
    ) == 0.0


def test_integral_has_deadband_and_anti_windup():
    tuning = controller._resolve_control_tuning("smooth")

    # Inside the deadband, do nothing (here +0.2 °C with a 0.5 °C band).
    assert controller._update_integral(0.2, 0.2, 2.0, tuning) == 0.2
    # Do not keep integrating further into saturation, even from zero.
    assert controller._update_integral(0.10, 5.0, 2.0, tuning, saturated=True) == 0.10
    assert controller._update_integral(0.0, 5.0, 2.0, tuning, saturated=True) == 0.0
    # Unwind when the error reverses.
    assert controller._update_integral(0.10, -1.0, 2.0, tuning) < 0.10


def test_feedforward_catchup_slope_is_bounded():
    model = {"c_thermal_j_per_k": 10.825, "k_loss_w_per_k": 0.295}
    tuning = controller._resolve_control_tuning("smooth")

    i_ff, p_ff, slope_ff = controller._feedforward_current(
        model, temp=70.0, ambient=30.0, phase="ramp", target=80.0,
        ramp_sec=100.0, elapsed=95.0, v_last=16.0, probe_r=27.0,
        tuning=tuning,
    )

    # Nominal slope is 0.5 °C/s; smooth caps catch-up at 1.2x = 0.60 °C/s.
    assert slope_ff == pytest.approx(0.60)
    assert p_ff > 0
    assert i_ff == pytest.approx((p_ff / 27.0) ** 0.5)


def test_invalid_profiles_never_warm_start():
    profiles = {
        "bad": {
            "name": "bad", "valid": False, "r_cold_ohm": 27.6,
            "c_thermal_j_per_k": 22.35, "k_loss_w_per_k": 0.408,
            "updated_at": "2026-11-21T12:00:00",
        },
        "good": {
            "name": "good", "valid": True, "r_cold_ohm": 27.661,
            "c_thermal_j_per_k": 10.825, "k_loss_w_per_k": 0.295,
            "updated_at": "2026-11-20T02:04:27",
        },
    }

    assert controller._choose_warm_profile(profiles, None, 27.7)["name"] == "good"
    assert controller._choose_warm_profile(profiles, "bad", 27.7) is None


def test_hot_start_feedforward_uses_the_profile_room_ambient():
    model = {"c_thermal_j_per_k": 10.2, "k_loss_w_per_k": 0.169}
    tuning = controller._resolve_control_tuning("smooth")
    common = dict(temp=41.3, ambient=41.3, phase="ramp", target=46.25,
                  ramp_sec=120.0, elapsed=30.0, v_last=5.7, probe_r=27.1,
                  tuning=tuning)
    _, hot_start, _ = controller._feedforward_current(model, **common)
    _, room_ambient, _ = controller._feedforward_current(
        model, model_ambient=27.3, **common,
    )
    # The loss term must use room ambient, not the hot plate start reading.
    expected = tuning["feedforward_scale"] * model["k_loss_w_per_k"] * (41.3 - 27.3)
    assert room_ambient - hot_start == pytest.approx(expected, abs=1e-9)
    assert room_ambient > hot_start


def test_spec_hot_start_feedforward_uses_profile_ambient(tmp_path, monkeypatch):
    captured = []

    def capture(channel, voltage, current):
        captured.append(current)
        return True

    summary, _ = _run_spec(
        monkeypatch, tmp_path, FakeLabOsClient(), energize=capture,
        ambient=30.0,
        model_ambient=25.0,
        warm_model={"name": "plate_r27", "c_thermal_j_per_k": 12.54,
                    "k_loss_w_per_k": 0.175},
        steps=[{"type": "ramp_temp", "title": "Ramp", "target_c": 48.0,
                "duration_sec": 120.0, "until": {"max_sec": 0.1}}],
    )
    assert captured
    # With loss ambient 30 the first feedforward would be ~0.18 A; with the
    # profile's room ambient 25 it must be above 0.24 A.
    assert captured[0] > 0.24
    assert summary["stop_reason"] == "completed"


def test_feedforward_loss_is_capped_at_the_setpoint():
    model = {"c_thermal_j_per_k": 10.2, "k_loss_w_per_k": 0.175}
    tuning = controller._resolve_control_tuning("smooth")
    common = dict(temp=51.9, ambient=44.7, phase="hold", target=50.0,
                  ramp_sec=120.0, elapsed=90.0, v_last=10.0, probe_r=27.0,
                  tuning=tuning, model_ambient=26.9)
    _, above_target, _ = controller._feedforward_current(model, **common)
    _, capped, _ = controller._feedforward_current(model, loss_temp=48.7, **common)
    assert capped < above_target


def test_recent_trend_and_overshoot_guard_soften_a_falling_plate():
    rising = [
        {"elapsed": 0, "temp_raw": 50.0}, {"elapsed": 2, "temp_raw": 50.6},
        {"elapsed": 4, "temp_raw": 51.2}, {"elapsed": 6, "temp_raw": 51.8},
    ]
    falling = [
        {"elapsed": 0, "temp_raw": 52.0}, {"elapsed": 2, "temp_raw": 51.4},
        {"elapsed": 4, "temp_raw": 50.8}, {"elapsed": 6, "temp_raw": 50.2},
    ]
    assert controller._recent_trend(rising) > 0
    assert controller._recent_trend(falling) < 0
    tuning = controller._resolve_control_tuning("smooth")
    rising_bleed = 0.30 - controller._apply_overshoot_guard(
        0.30, 51.8, 52.0, 50.0, controller._recent_trend(rising), tuning)
    falling_bleed = 0.30 - controller._apply_overshoot_guard(
        0.30, 50.2, 52.0, 50.0, controller._recent_trend(falling), tuning)
    assert falling_bleed < rising_bleed


def test_feedforward_uses_stable_resistance_instead_of_alternating_voltage():
    model = {"c_thermal_j_per_k": 10.2, "k_loss_w_per_k": 0.175}
    tuning = controller._resolve_control_tuning("smooth")
    base = dict(temp=50.0, ambient=44.0, phase="hold", target=50.0,
                ramp_sec=120.0, elapsed=120.0, probe_r=27.0,
                tuning=tuning, model_ambient=26.9, resistance=27.0)
    low_v = controller._feedforward_current(model, v_last=5.0, **base)
    high_v = controller._feedforward_current(model, v_last=11.0, **base)
    assert low_v[0] == pytest.approx(high_v[0])
    assert low_v[1] == pytest.approx(high_v[1])


def test_control_temperature_follows_a_real_fall_but_not_a_single_dip():
    # After an overshoot, three falling readings are
    # real cooling, so the controller must see 37.8 °C, not the 39.5 median.
    assert controller._control_temperature(39.5, 37.8, [41.5, 39.5, 37.8]) == 37.8
    # One OCR dip after a steady reading keeps the median.
    assert controller._control_temperature(80.0, 61.0, [80.1, 80.0, 61.0]) == 80.0
    # A large drop inside a falling run is still treated as a possible dip.
    assert controller._control_temperature(79.5, 70.0, [80.5, 80.0, 70.0]) == 79.5
    # Flat or rising windows keep the existing rule.
    assert controller._control_temperature(36.4, 36.4, [36.9, 36.4, 36.4]) == 36.4
    assert controller._control_temperature(79.0, 86.0, [70.0, 79.0, 86.0]) == 85.5
    # Too few readings: existing rule.
    assert controller._control_temperature(80.0, 61.0, [80.0, 61.0]) == 80.0


def test_hold_feedforward_supplies_the_loss_at_the_setpoint():
    model = {"c_thermal_j_per_k": 10.11, "k_loss_w_per_k": 0.301}
    tuning = controller._resolve_control_tuning("smooth")
    common = dict(ambient=27.7, target=40.0, ramp_sec=30.0, elapsed=53.0,
                  v_last=10.0, probe_r=27.564, tuning=tuning, loss_temp=40.0)
    _, below, _ = controller._feedforward_current(model, temp=36.4, phase="hold", **common)
    _, at, _ = controller._feedforward_current(model, temp=40.0, phase="hold", **common)
    _, above, _ = controller._feedforward_current(model, temp=42.8, phase="hold", **common)
    expected = tuning["feedforward_scale"] * 0.301 * (40.0 - 27.7)
    # Below the setpoint the hold still supplies the 40 °C loss (was 2.5 W).
    assert below == pytest.approx(expected)
    assert at == pytest.approx(expected)
    # Above it the loss stays capped at the setpoint.
    assert above == pytest.approx(expected)
    # The ramp keeps using the measured temperature (no extra heat while behind).
    _, ramp, _ = controller._feedforward_current(
        model, temp=36.4, phase="ramp", **{**common, "elapsed": 10.0})
    ramp_loss_only = ramp - tuning["feedforward_scale"] * 10.11 * min(
        (40.0 - 36.4) / 20.0, (40.0 - 27.7) / 30.0 * tuning["catchup_slope_factor"])
    assert ramp_loss_only == pytest.approx(tuning["feedforward_scale"] * 0.301 * (36.4 - 27.7))


def test_spec_hold_feedforward_supplies_the_loss_at_the_setpoint(tmp_path, monkeypatch):
    captured = []

    def capture(channel, voltage, current):
        captured.append(current)
        return True

    monkeypatch.setattr(control_runtime, "_limit_power_slew", lambda i_cmd, *args, **kwargs: i_cmd)
    monkeypatch.setattr(control_runtime, "_amp_rate_limit", lambda i_cmd, i_prev: i_cmd)
    tuning = controller._resolve_control_tuning("smooth")
    tuning = {**tuning, "kp_a_per_c": 0.0, "ki_a_per_c_s": 0.0}
    _run_spec(
        monkeypatch, tmp_path, FakeLabOsClient(), energize=capture,
        ambient=30.0, model_ambient=25.0, control_tuning=tuning,
        warm_model={"name": "plate", "c_thermal_j_per_k": 10.0, "k_loss_w_per_k": 0.3},
        steps=[{"type": "hold_temp", "title": "Hold", "target_c": 40.0,
                "until": {"max_sec": 0.1}}],
    )
    assert captured
    # The plate reads 30 °C; the hold must supply the 40 °C loss
    # (0.95 * 0.3 * 15 W at 27 ohm = 0.398 A), not the 30 °C loss (0.230 A).
    expected = (tuning["feedforward_scale"] * 0.3 * (40.0 - 25.0) / 27.0) ** 0.5
    assert captured[0] == pytest.approx(expected, rel=1e-3)
