import type { ExtensionAPI } from "@earendil-works/pi-coding-agent";
import { Type } from "typebox";
import { callLabBackend, notifyStateChanged } from "../utils/api.js";
import {
  buildPreFinalNotice, buildTemperatureReport, fetchChartLastSample,
} from "../utils/temperature_report.js";

/**
 * Everything about runs after they start: read, list, annotate, wait, stop,
 * live protocol control, and the controller (target / calibration) report
 * gate. It never starts an experiment; tool_run does.
 */

const TERMINAL = new Set(["succeeded", "incomplete", "cancelled", "interrupted", "failed"]);
const COMMANDS = new Set(["pause", "resume", "skip", "continue", "modify"]);

function text(value: any, details: any = {}) {
  return { content: [{ type: "text" as const, text: typeof value === "string" ? value : JSON.stringify(value) }], details };
}

async function controllerRunning(): Promise<boolean> {
  try {
    const status: any = await callLabBackend("/api/temp-control/status", "GET");
    return Boolean(status?.running);
  } catch {
    return false;
  }
}

async function readRun(runId?: string): Promise<any> {
  return callLabBackend("/api/experiment-runs/" + (runId ? encodeURIComponent(runId) : "latest"));
}

function diagnoseRecorded(state: any) {
  const outcome = state.outcome || {};
  const evidence = [state.reason || outcome.reason || "no reason recorded"];
  if (Array.isArray(outcome.steps)) {
    for (const step of outcome.steps) {
      evidence.push(`step ${step.index ?? "?"} ${step.type || ""}: ${step.temp_end ?? "n/a"} / target ${step.target_c ?? "n/a"} (${step.end_condition || "n/a"})`);
    }
  }
  const plan = state.plan || {};
  const facts = {
    status: state.status,
    exit_reason: state.exit_reason ?? null,
    plan_name: plan.name ?? null,
    kind: state.kind ?? plan.kind ?? null,
    cam_id: plan.cam_id ?? null,
    max_power_w: plan.max_power_w ?? null,
    criterion: plan.criterion ?? null,
    max_attempts: plan.max_attempts ?? null,
    steps: Array.isArray(plan.spec?.steps) ? plan.spec.steps : [],
    rounds: Array.isArray(plan.rounds) ? plan.rounds : [],
    attempts: Array.isArray(state.attempts) ? state.attempts.length : null,
    children: Array.isArray(state.children) ? state.children : [],
    outcome: outcome || null,
    stop_reason: state.reason || outcome.reason || null,
  };
  return text({ run_id: state.run_id, status: state.status, evidence, facts },
              { run_id: state.run_id, status: state.status, facts });
}

async function diagnoseController(reason: string) {
  const r: any = await callLabBackend("/api/temp-control/result", "GET");
  if (!r || !r.run_id) throw new Error("No finished controller run is available");
  const candidate = r.profile_candidate || {};
  const delta = typeof r.closest_to_target_delta_c === "number" ? r.closest_to_target_delta_c : null;
  const capSat = Boolean(r.power_cap_saturated);
  const evidence: string[] = [];
  if (delta != null) evidence.push(`closest-to-target delta ${delta.toFixed(2)} °C`);
  if (r.peak_temp_c != null) evidence.push(`peak ${Number(r.peak_temp_c).toFixed(2)} °C at ${r.peak_elapsed_sec}s`);
  if (r.final_temp != null) evidence.push(`final ${Number(r.final_temp).toFixed(2)} °C`);
  if (r.overshoot_c != null) evidence.push(`overshoot ${Number(r.overshoot_c).toFixed(2)} °C`);
  if (capSat) evidence.push(`power reached >=95% of cap for ${r.power_cap_hit_samples ?? "several"} samples`);
  if (r.max_error != null) evidence.push(`max tracking error ${Number(r.max_error).toFixed(2)} °C`);
  if (candidate.fit_r2 != null) evidence.push(`profile candidate R² ${Number(candidate.fit_r2).toFixed(3)}`);
  if (candidate.reliable === false) {
    evidence.push(`profile candidate unreliable (${(candidate.quality_flags || []).join(", ") || "quality flags"})`);
  }
  if (candidate.disturbance_detected) {
    evidence.push(`disturbance detected${candidate.conditions ? ` (${candidate.conditions})` : ""}`);
  }
  const facts = {
    status: r.stop_reason ?? null,
    target_c: r.target_c ?? null,
    ramp_sec: r.ramp_sec ?? null,
    hold_sec: r.hold_sec ?? null,
    max_power_w: r.max_power_w ?? null,
    target_reached_any: Boolean(r.target_reached_any ?? r.target_reached),
    target_reached_final: Boolean(r.target_reached_final),
    target_held: r.target_held == null ? null : Boolean(r.target_held),
    closest_to_target_delta_c: delta,
    peak_temp_c: r.peak_temp_c ?? null,
    peak_elapsed_sec: r.peak_elapsed_sec ?? null,
    final_temp_c: r.final_temp ?? null,
    overshoot_c: r.overshoot_c ?? null,
    max_error_c: r.max_error ?? null,
    power_cap_saturated: capSat,
    power_cap_hit_samples: r.power_cap_hit_samples ?? null,
    profile_candidate: {
      name: candidate.name ?? null,
      fit_r2: candidate.fit_r2 ?? null,
      reliable: candidate.reliable ?? null,
      disturbance_detected: candidate.disturbance_detected ?? null,
      quality_flags: candidate.quality_flags || [],
    },
  };
  let recorded = false;
  try {
    await callLabBackend("/api/temp-control/decision", "POST", {
      decision: "diagnose",
      reason: reason || `Agent-reviewed run evidence: ${evidence.slice(0, 3).join("; ")}`,
      run_id: r.run_id,
    });
    recorded = true;
  } catch { /* finalize stays blocked until the decision record succeeds */ }
  return text({ run_id: r.run_id, evidence, facts, decision_recorded: recorded },
              { run_id: r.run_id, facts, decision_recorded: recorded });
}

export function registerRunsTools(pi: ExtensionAPI) {
  pi.registerTool({
    name: "tool_runs",
    label: "Read, wait for, stop or steer runs",
    description:
      "Runs after they start (it never starts one; use tool_run). " +
      "Records: get (one run; detail=diagnose returns the recorded evidence), list (recent runs with kind/status/plan/query filters), annotate (structured science notes). " +
      "Live: wait (poll until the run changes or ends; while the controller runs it returns an interim supervision snapshot every 25 s), stop (cancel the run and cut output; omit run_id for the active run), pause/resume/skip/continue/modify (protocol checkpoints; modify updates lab.variable values; continue resumes a loop paused on an anomaly), withdraw (drop a run still awaiting approval). " +
      "Controller (target / calibration): control_status, control_supervision (window_sec), control_result (pre-final notice, or the four-item report once finalized), control_history, control_diagnose (records the diagnosis), control_record (continue/watch/stop/replan audit), control_finalize (gate: profile decision and any required diagnosis).",
    promptSnippet: "Read, wait for, stop or steer runs; controller report and finalize gate",
    promptGuidelines: [
      "Runs started from this conversation wake this session when they finish (a [Lab run event] prompt), so one wait is usually enough; re-calling only produces interim snapshots.",
      "Use action=wait instead of bash sleep. Terminal statuses: succeeded, incomplete, cancelled, interrupted, failed.",
      "A stop cuts hardware output; report the returned state truthfully.",
      "After a controller run: control_result; if the target was missed or not held, control_diagnose (required) with your conclusion as reason; make the profile decision once (tool_update_thermal_profile, or control_record decision=discard_profile to discard); then control_finalize. Only its result is the final report.",
      "Use get with detail=diagnose for spec, loop and protocol evidence after the run ends; list with kind/status filters to compare runs.",
    ],
    parameters: Type.Object({
      action: Type.Union([
        Type.Literal("get"), Type.Literal("list"), Type.Literal("annotate"),
        Type.Literal("wait"), Type.Literal("stop"), Type.Literal("withdraw"),
        Type.Literal("pause"), Type.Literal("resume"), Type.Literal("skip"),
        Type.Literal("continue"), Type.Literal("modify"),
        Type.Literal("control_status"), Type.Literal("control_supervision"),
        Type.Literal("control_result"), Type.Literal("control_history"),
        Type.Literal("control_diagnose"), Type.Literal("control_record"),
        Type.Literal("control_finalize"),
      ]),
      run_id: Type.Optional(Type.String({ description: "Run id; get/stop default to the latest run" })),
      detail: Type.Optional(Type.Union([Type.Literal("summary"), Type.Literal("diagnose")])),
      science: Type.Optional(Type.Object({
        question: Type.Optional(Type.String()),
        hypothesis: Type.Optional(Type.String()),
        expected: Type.Optional(Type.Any()),
        observed: Type.Optional(Type.Any()),
        uncertainty: Type.Optional(Type.Any()),
        decision: Type.Optional(Type.Any()),
        next: Type.Optional(Type.String()),
        notes: Type.Optional(Type.String()),
      })),
      variables: Type.Optional(Type.Object({}, { additionalProperties: true, description: "modify: new lab.variable values" })),
      limit: Type.Optional(Type.Integer({ minimum: 1, maximum: 200, description: "list: maximum rows (default 20)" })),
      kind: Type.Optional(Type.String({ description: "list: protocol | spec | autonomous_loop" })),
      status: Type.Optional(Type.String({ description: "list: running | succeeded | incomplete | cancelled | interrupted | failed" })),
      plan_id: Type.Optional(Type.String({ description: "list: filter by plan id" })),
      query: Type.Optional(Type.String({ description: "list: search name, plan, reason, science and outcome text" })),
      max_wait_sec: Type.Optional(Type.Number({ description: "wait: maximum wait (default 120, cap 600)" })),
      window_sec: Type.Optional(Type.Number({ description: "control_supervision: lookback 5-120 s (default 20)" })),
      decision: Type.Optional(Type.String({ description: "control_record: continue | watch | stop | replan | discard_profile" })),
      reason: Type.Optional(Type.String({ description: "control_record/control_diagnose: short evidence-based reason" })),
    }),
    async execute(_toolCallId, params, signal) {
      const p: any = params;
      const action = p.action;
      const runId = String(p.run_id || "").trim();

      if (action === "list") {
        const query = new URLSearchParams();
        query.set("limit", String(p.limit ?? 20));
        for (const key of ["kind", "status", "plan_id"]) {
          if (p[key]) query.set(key, String(p[key]));
        }
        if (p.query) query.set("q", String(p.query));
        const rows = await callLabBackend(`/api/experiment-runs?${query.toString()}`);
        return text({ runs: rows }, { runs: rows });
      }
      if (action === "get") {
        const state: any = await readRun(runId);
        if (p.detail !== "diagnose") return text(state);
        if (!state || !state.run_id) throw new Error("No experiment run is available");
        return diagnoseRecorded(state);
      }
      if (action === "annotate") {
        if (!runId) throw new Error("action=annotate requires run_id");
        if (!p.science || !Object.keys(p.science).length) throw new Error("action=annotate requires science fields");
        const state: any = await callLabBackend(
          `/api/experiment-runs/${encodeURIComponent(runId)}/science`, "POST", p.science);
        return text({ run_id: runId, science: state?.science }, { run_id: runId, science: state?.science });
      }

      if (action === "wait") {
        if (!runId) throw new Error("action=wait requires run_id");
        const maxMs = Math.min(600, Math.max(1, Number(p.max_wait_sec ?? 120))) * 1000;
        const sliceMs = Math.max(5, Number(process.env.LAB_WAIT_SLICE_SEC || 25)) * 1000;
        const started = Date.now();
        let previous: string | null = null;
        let latest: any = null;
        while (Date.now() - started < maxMs) {
          if (signal?.aborted) return text("Wait aborted (the run is still active).");
          latest = await readRun(runId);
          const signature = JSON.stringify({ status: latest.status, phase: latest.phase, batch_id: latest.batch_id });
          if (TERMINAL.has(latest.status) || (previous !== null && signature !== previous)) {
            return text({ changed: previous !== null, run: latest },
                        { changed: previous !== null, status: latest.status, phase: latest.phase });
          }
          previous = signature;
          if (Date.now() - started >= sliceMs && await controllerRunning()) {
            let snapshot: any = null;
            try {
              snapshot = await callLabBackend("/api/temp-control/supervision?window_sec=20", "GET");
            } catch { /* the run is still being polled */ }
            return text(
              `Still running after ${(sliceMs / 1000).toFixed(0)} s. Interim supervision: ${JSON.stringify(snapshot)}\n` +
              `Decide continue/watch; if this looks like a miss, stop with tool_runs(action="stop", run_id="${runId}") ` +
              `before waiting again. Otherwise call wait again.`,
              { interim: true, supervision: snapshot, status: latest.status },
            );
          }
          await new Promise((resolve) => setTimeout(resolve, 2000));
        }
        return text({ changed: false, timed_out: true, run: latest },
                    { changed: false, timed_out: true, status: latest?.status, phase: latest?.phase });
      }

      if (action === "stop") {
        let target = runId;
        if (!target) {
          const latest: any = await readRun().catch(() => null);
          if (latest?.run_id && !TERMINAL.has(latest.status)) target = latest.run_id;
        }
        if (!target) {
          // No recorded run is active: still cut a controller that is running.
          const result = await callLabBackend("/api/temp-control/stop", "POST");
          await notifyStateChanged("temp_control", {});
          return text(result);
        }
        const result: any = await callLabBackend(`/api/experiment-runs/${encodeURIComponent(target)}/cancel`, "POST");
        await notifyStateChanged("experiment_run", { run_id: target });
        return text({ run_id: target, status: result.status, phase: result.phase, output: result.output },
                    { run_id: target, status: result.status });
      }
      if (action === "withdraw") {
        if (!runId) throw new Error("action=withdraw requires run_id");
        const result = await callLabBackend(`/api/experiment-runs/${encodeURIComponent(runId)}/withdraw`, "POST");
        await notifyStateChanged("experiment_run", { run_id: runId });
        return text(result);
      }
      if (COMMANDS.has(action)) {
        if (!runId) throw new Error(`action=${action} requires run_id`);
        const result = await callLabBackend(`/api/protocols/${encodeURIComponent(runId)}/command`, "POST",
                                            { action, variables: p.variables || {} });
        await notifyStateChanged("experiment_run", { run_id: runId });
        return text(result, { run_id: runId, action });
      }

      if (action === "control_status") {
        const s: any = await callLabBackend("/api/temp-control/status", "GET");
        return text(s.running
          ? `Running: phase ${s.phase}, target ${s.temp_set}°C, actual ${s.temp_raw ?? s.temp}°C, error ${s.error}°C, ` +
            `power ${s.power}W, current ${s.current}A, mode ${s.mode}, elapsed ${s.elapsed}s. ` +
            `Recording: ${s.recording ? `on (${s.monitor_plan})` : "off"}.`
          : `Not running (${s.phase}): ${s.message || ""}`, { status: s });
      }
      if (action === "control_supervision") {
        const w = Math.max(5, Math.min(120, Math.round(p.window_sec ?? 20)));
        const result = await callLabBackend(`/api/temp-control/supervision?window_sec=${w}`, "GET");
        return text(result, { result });
      }
      if (action === "control_history") {
        const result: any = await callLabBackend("/api/temp-control/history", "GET");
        const runs = result?.runs || [];
        return text({ recent_runs: runs.slice(-10).reverse() }, { runs });
      }
      if (action === "control_record") {
        const decision = String(p.decision || "");
        const reason = String(p.reason || "").trim();
        if (!decision || !reason) throw new Error("action=control_record requires decision and reason");
        if (["continue", "watch"].includes(decision) && !(await controllerRunning())) {
          return text({
            status: "rejected",
            message: "The controller is not running; continue/watch is only for live supervision. After the diagnosis/profile decision, call tool_runs(action='control_finalize').",
          }, { status: "rejected" });
        }
        const result = await callLabBackend("/api/temp-control/decision", "POST",
                                            { decision, reason, run_id: runId || undefined });
        return text(result, { result });
      }
      if (action === "control_diagnose") {
        return diagnoseController(String(p.reason || "").trim());
      }
      if (action === "control_result") {
        const result: any = await callLabBackend("/api/temp-control/result", "GET");
        if (!result || !result.run_id) return text("No finished controller run is available.");
        const finalized = result.report_finalized === true;
        const chart = finalized ? await fetchChartLastSample(result) : null;
        const body = finalized ? buildTemperatureReport(result, chart) : buildPreFinalNotice(result);
        return text(`${body}\n\n--- RAW RESULT ---\n${JSON.stringify(result)}`, {
          controller: true, run_id: result.run_id, batch_id: result.run_id,
          monitor_batch: result.monitor_batch, report_finalized: finalized,
        });
      }
      if (action === "control_finalize") {
        try {
          const finalized: any = await callLabBackend("/api/temp-control/finalize", "POST", {});
          const result: any = await callLabBackend("/api/temp-control/result", "GET");
          const finalResult = { ...result, report_finalized: true };
          const report = buildTemperatureReport(finalResult, await fetchChartLastSample(finalResult));
          return text({ status: "finalized", run_id: finalized.run_id, report, result: finalResult },
                      { status: "finalized", controller: true, run_id: finalized.run_id });
        } catch (error) {
          const message = String(error);
          return text({
            status: "blocked",
            action_required: /diagnos/i.test(message) ? "diagnosis" : "profile_decision",
            message,
          }, { status: "blocked" });
        }
      }
      throw new Error(`unsupported action ${action}`);
    },
  });
}
