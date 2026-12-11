import { callLabBackend } from "./api.js";

/** Report builders for controller (target / calibration) results. */
function reportNumber(value: any, digits = 2, unit = ""): string {
  return typeof value === "number" && Number.isFinite(value)
    ? `${value.toFixed(digits)}${unit}`
    : "n/a";
}

export async function fetchChartLastSample(r: any): Promise<any | null> {
  const plan = r?.monitor_plan_id || r?.monitor_plan;
  if (!plan) return null;
  try {
    const data = await callLabBackend(
      `/api/plans/${encodeURIComponent(plan)}/data?summary_only=false`, "GET",
    );
    const runs = Array.isArray(data?.runs) ? data.runs : [];
    const run = runs.find((item: any) => item.run_id === r?.monitor_batch) || runs.at(-1);
    if (!run) return null;
    const timeline = Array.isArray(run.timeline) ? run.timeline : [];
    const elapsed = Array.isArray(run.elapsed_sec) ? run.elapsed_sec : [];
    const temps = Array.isArray(run.t2) ? run.t2 : [];
    return {
      plan: data.plan_name || r?.monitor_plan,
      plan_id: data.plan_id || r?.monitor_plan_id,
      batch: run.run_id || r?.monitor_batch,
      sample_sec: run.sample_interval_sec ?? r?.monitor_sample_sec,
      time: timeline.at(-1) ?? null,
      elapsed: elapsed.at(-1) ?? null,
      temp: temps.at(-1) ?? null,
      points: timeline.length,
    };
  } catch {
    return null;
  }
}

/**
 * Put the required final-report fields directly into the tool result, not just
 * in prompt guidance. Explicitly separate the 2 s background control log from
 * the monitor's chart grid so the model never presents one as the other.
 */
function chartTailNote(r: any, chart: any): string {
  if (!chart || r?.stop_reason !== 'completed') return "";
  const planned = Number(r?.ramp_sec ?? 0) + Number(r?.hold_sec ?? 0) + Number(r?.cool_sec ?? 0);
  const chartEnd = Number(chart.elapsed);
  if (!Number.isFinite(planned) || !Number.isFinite(chartEnd) || planned - chartEnd < 0.1) return "";
  return ` (chart follows the 10 s grid; the final ${reportNumber(planned - chartEnd, 1, " s")} tail after this sample is not plotted)`;
}

export function buildTemperatureReport(r: any, chart: any = null): string {
  const finalPower =
    typeof r?.final_voltage_measured_v === "number" && typeof r?.final_current_a === "number"
      ? r.final_voltage_measured_v * r.final_current_a
      : null;
  const feedforwardInitial = r?.feedforward_initial_profile ?? r?.feedforward_profile ?? null;
  const feedforwardFinal = r?.feedforward_profile ?? null;
  const feedforwardModel = r?.feedforward_model || null;
  const feedforwardDetail =
    feedforwardModel
    && typeof feedforwardModel.c_thermal_j_per_k === "number"
    && typeof feedforwardModel.k_loss_w_per_k === "number"
      ? ` (C=${Number(feedforwardModel.c_thermal_j_per_k).toFixed(1)} J/K, k=${Number(feedforwardModel.k_loss_w_per_k).toFixed(3)} W/K)`
      : "";
  const feedforwardSwitch =
    feedforwardInitial && feedforwardFinal && feedforwardInitial !== feedforwardFinal
      ? ` The feedforward model changed mid-run from ${feedforwardInitial} to ${feedforwardFinal}${feedforwardDetail}; do not claim the selected profile matched the actual power for the whole run.`
      : "";
  const missedTarget = r?.target_reached_final === false
    || (r?.target_reached_final == null && r?.target_reached_any === false);
  const holdUnstable = r?.target_held === false;
  const diagnosisRequired = missedTarget || holdUnstable;
  const setupSec = Number(r?.setup_sec ?? 0);
  const controlSec = Number(r?.control_total_sec ?? 0);
  const coolingSec = Number(r?.cooling_actual_sec ?? 0);
  const finalizationSec = Number.isFinite(Number(r?.finalization_sec))
    ? Number(r.finalization_sec)
    : Math.max(0, Number(r?.total_duration_sec ?? 0) - setupSec - controlSec - coolingSec);
  const lines = [
    "FINAL ANSWER REQUIRED — write it in the user's language and include ALL FOUR numbered items; do not omit item 1.",
    "",
    `1) What I did to meet the goal: I selected profile ${r?.known_profile || "none"} and used the smooth feedforward + PI current controller to follow a ${reportNumber(r?.ramp_sec, 1, " s")} ramp to ${reportNumber(r?.target_c, 1, " °C")} (hold ${reportNumber(r?.hold_sec, 1, " s")}, cool ${reportNumber(r?.cool_sec, 1, " s")}), with a ${reportNumber(r?.max_power_w, 1, " W")} power budget; actual peak was ${reportNumber(r?.peak_power_w, 2, " W")}.${feedforwardSwitch}`,
    "",
    "2) Temperature — report exactly these two values; do not substitute final/max or average them:",
    `   - 后台最接近目标: ${reportNumber(r?.closest_to_target_temp_c, 2, " °C")} at ${reportNumber(r?.closest_to_target_elapsed_sec, 2, " s")} (delta ${reportNumber(r?.closest_to_target_delta_c, 2, " °C")})`,
    chart
      ? `   - 图表最后一点: ${reportNumber(chart.temp, 2, " °C")} at ${reportNumber(chart.elapsed, 2, " s")}${chart.time ? ` (${chart.time})` : ""}, ${reportNumber(chart.points, 0)} chart points${chartTailNote(r, chart)}`
      : r?.monitor_plan || r?.monitor_plan_id
        ? `   - 图表最后一点: not fetched; call tool_plan (action='data') for ${r?.monitor_plan || r?.monitor_plan_id} and report its last sample`
        : "   - 图表最后一点: no monitor chart was recorded",
    "",
    `3) Whole experiment process: ${reportNumber(r?.total_duration_sec, 2, " s")} total = ${reportNumber(r?.setup_sec, 2, " s")} setup + ${reportNumber(r?.control_total_sec, 2, " s")} control + ${reportNumber(r?.cooling_actual_sec, 2, " s")} cooling + ${reportNumber(finalizationSec, 2, " s")} finalization/monitor overhead. The control total INCLUDES the ${reportNumber(typeof r?.control_total_sec === "number" && typeof r?.control_elapsed_sec === "number" ? Math.max(0, r.control_total_sec - r.control_elapsed_sec) : null, 2, " s")} after the last control sample (last sample at ${reportNumber(r?.control_elapsed_sec, 2, " s")}); do not add that part again.`,
    "",
    `4) Voltage: ceiling/setpoint ${reportNumber(r?.voltage_set_v, 2, " V")}; measured start at first energize ${reportNumber(r?.first_energized_voltage_v, 3, " V")}; measured final ${reportNumber(r?.final_voltage_measured_v, 3, " V")}; measured max ${reportNumber(r?.max_voltage_measured_v, 3, " V")}; final current ${reportNumber(r?.final_current_a, 3, " A")}; final power ≈ ${reportNumber(finalPower, 2, " W")}. The 30 V value is the ceiling/setpoint, not a claim that measured voltage is constant; the loop regulates current.`,
    "",
    `Status: reached_any=${String(r?.target_reached_any ?? r?.target_reached)}${r?.target_reached_at_sec != null ? ` at ${reportNumber(r.target_reached_at_sec, 2, " s")}` : ""}; reached_final=${String(r?.target_reached_final)}; held_stable=${String(r?.target_held_stable ?? r?.target_held)}; held_final=${String(r?.target_held_final ?? r?.target_held)}; hold max deviation ${reportNumber(r?.hold_max_deviation_c, 2, " °C")} (band ±${reportNumber(r?.hold_band_c, 1, " °C")}); peak ${reportNumber(r?.peak_temp_c, 2, " °C")} at ${reportNumber(r?.peak_elapsed_sec, 2, " s")}; overshoot ${reportNumber(r?.overshoot_c, 2, " °C")}; power-cap saturated=${String(r?.power_cap_saturated)}; stop_reason=${r?.stop_reason || "n/a"}; max tracking error ${reportNumber(r?.max_error, 2, " °C")}.`,
    r?.report_finalized === true
      ? (diagnosisRequired
        ? "Run finalized after the required diagnosis. Present the diagnosis evidence and your own proposed correction as options; wait for the user before any retry."
        : "Run finalized. Target met; do not propose a retry or optimization unless the user asks.")
      : (diagnosisRequired
        ? "DIAGNOSIS REQUIRED: the final target was not reached or the hold was not stable. You MUST call tool_runs (action='control_diagnose') and present its evidence and your own proposed correction before tool_runs (action='control_finalize'); finalization will be blocked until that diagnosis decision is recorded. Do not present a final report or suggest a retry/optimization until the diagnosis is done."
        : "Target met: diagnosis is optional; do not propose a retry or optimization unless the user asks."),
    r?.profile_candidate
      ? (r.profile_candidate.profile_reviewed
        ? `Profile decision recorded: ${r.profile_candidate.profile_decision || "unknown"}; active=${String(r.profile_candidate.active)}; reason=${r.profile_candidate.profile_decision_reason || r.profile_candidate.save_reason || "n/a"}.`
        : `Profile review required: candidate ${r.profile_candidate.name || "unnamed"}, R² ${reportNumber(r.profile_candidate.fit_r2, 3)}, reliable=${String(r.profile_candidate.reliable)}, disturbance=${String(r.profile_candidate.disturbance_detected)}, conditions=${r.profile_candidate.conditions || "none"}, flags=${JSON.stringify(r.profile_candidate.quality_flags || [])}. Call tool_list_thermal_profiles and make an explicit promote/replace/keep_variant/discard decision with tool_update_thermal_profile before the final report. Then call tool_runs (action='control_finalize'); if it is blocked, do not report completion. If reliable=false or fit_valid=false, discard it; a disturbed run must not replace the trusted profile.`)
      : "Profile review: no candidate was produced for this run.",
    "The 后台 closest-to-target value and the 图表 last point are different observations; report them as written above and do not average or replace one with the other.",
    "After a miss, present the diagnosis's evidence and your own proposed correction as options and wait for the user's decision; do not start a retry. Do not recommend a higher power budget unless the diagnosis shows the power cap was actually saturated.",
    "STOP after this report. Do not call tool_plan (action='data'), bash, email, export, or start another run unless the user explicitly asks for it.",
  ];
  return lines.join("\n");
}

/**
 * Before finalization, return only the run status and the outstanding gates.
 * The ready-to-copy four-item report is deliberately not produced until
 * tool_runs (action='control_finalize') succeeds; otherwise a model can skip the gate
 * and present an unfinalized run as complete.
 */
export function buildPreFinalNotice(r: any): string {
  const missedTarget = r?.target_reached_final === false
    || (r?.target_reached_final == null && r?.target_reached_any === false);
  const holdUnstable = r?.target_held === false;
  const diagnosisRequired = missedTarget || holdUnstable;
  const candidate = r?.profile_candidate || null;
  const profilePending = Boolean(candidate && candidate.profile_reviewed !== true);
  const diagnosisRecorded = (r?.agent_decisions || []).some(
    (item: any) => String(item?.decision || '').toLowerCase() === 'diagnose',
  );
  const lines = [
    'RUN NOT FINALIZED — do not write the four-item final report yet.',
    `Status: reached_any=${String(r?.target_reached_any ?? r?.target_reached)}; ` +
      `reached_final=${String(r?.target_reached_final)}; ` +
      `held_stable=${String(r?.target_held_stable ?? r?.target_held)}; ` +
      `held_final=${String(r?.target_held_final ?? r?.target_held)}; ` +
      `hold max deviation=${reportNumber(r?.hold_max_deviation_c, 2, ' °C')}; ` +
      `stop_reason=${r?.stop_reason || 'n/a'}; max tracking error ${reportNumber(r?.max_error, 2, ' °C')}.`,
    diagnosisRequired
      ? (diagnosisRecorded
        ? 'Diagnosis is recorded. Next: finalize.'
        : 'Diagnosis is REQUIRED (target missed or hold not stable): call tool_runs (action="control_diagnose") and present its evidence and your own proposed correction before finalizing.')
      : 'Target met: diagnosis is optional.',
    !candidate
      ? 'No profile candidate was produced; no profile decision is needed.'
      : profilePending
        ? `Profile review is REQUIRED: candidate ${candidate?.name || 'unnamed'} (R² ${reportNumber(candidate?.fit_r2, 3)}, reliable=${String(candidate?.reliable)}, flags=${JSON.stringify(candidate?.quality_flags || [])}). Call tool_update_thermal_profile with promote/replace/keep_variant/discard.`
        : 'Profile decision is recorded.',
    'Next: call tool_runs (action="control_finalize"). Only its result contains the four-item final report. If it returns blocked, follow action_required and do not present the run as finalized.',
    'The background closest-to-target value and the chart last point are not in this pre-final notice; they will be in the finalized report.',
  ];
  return lines.join('\n');
}
