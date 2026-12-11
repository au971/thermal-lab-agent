import type { ExtensionAPI } from "@earendil-works/pi-coding-agent";
import { Type } from "typebox";
import {
  callLabBackend, notifyFrontendUI, notifyStateChanged,
} from "../utils/api.js";
import { modifiedReply, requestStart } from "../utils/start_decision.js";
import { turnRequest } from "../../../../agent_runtime/turn_context.js";

/**
 * The one entry point that starts an experiment. Every shape — a target, a
 * declarative spec, a multi-round loop, a timed round, the steady-state or
 * calibration preset, agent-written code or a saved skill — is submitted to
 * /api/protocols/run and recorded as one protocol run.
 */

function newSubmissionId(): string {
  const cryptoObj = (globalThis as any).crypto;
  if (cryptoObj?.randomUUID) return cryptoObj.randomUUID();
  return `${Date.now()}-${Math.random().toString(16).slice(2)}`;
}

// Code that can energize hardware gets a decision card; read-only code does not.
const ACTUATING = /\blab\.(controlled_heat|calibrate|run_loop|run_spec|run_steady_state|expose_laser|set_output|laser|jasper_shutter|jasper_power)\b/;

const LOOP_FIELDS = [
  "heat_sec", "cool_sec", "heat_to", "cool_to", "heat_max_sec", "cool_max_sec",
  "anomaly_below", "stop_sec", "stop_below", "stop_above",
  "start_below", "start_above", "start_stable", "rest_sec", "start_at",
  "num_rounds", "sample_interval_sec", "probe_interval_sec",
  "channel", "voltage", "current", "end_at",
];

export function loopPlan(params: any): any {
  const rounds = Array.isArray(params.rounds) ? params.rounds.map((r: any) => ({ ...r })) : [];
  if (!rounds.length) throw new Error("rounds must contain at least one round");
  const plan: any = { plan_id: params.plan_id, hardware: params.hardware || "vlm_only", rounds };
  for (const field of LOOP_FIELDS) {
    if (params[field] != null) plan[field] = params[field];
  }
  if (params.cam_id != null) plan.cam_id = params.cam_id;
  return plan;
}

type Submission = {
  shape: string;
  title: string;
  name: string;
  summary: string;
  body: Record<string, any>;
  confirm: boolean;
};

/** Which shape the call describes; exactly one is allowed. */
export function shapeOf(p: any): string {
  const shapes: string[] = [];
  if (String(p.source || "").trim()) shapes.push("code");
  if (String(p.skill || "").trim()) shapes.push("skill");
  if (p.preset === "steady_state") shapes.push("steady");
  if (p.preset === "calibrate") shapes.push("calibrate");
  if (p.preset === "cool") shapes.push("cool");
  if (Array.isArray(p.steps) && p.steps.length) shapes.push("spec");
  if (Array.isArray(p.rounds) && p.rounds.length) shapes.push("loop");
  if (p.target_c != null) shapes.push("target");
  if (p.heat_duration_sec != null || p.cool_duration_sec != null) shapes.push("timed");
  if (shapes.length !== 1) {
    throw new Error(
      "Provide exactly one experiment shape: source (code), skill, preset ('steady_state' | 'calibrate' | 'cool'), " +
      `steps, rounds, target_c, or heat_duration_sec/cool_duration_sec (got ${shapes.join(", ") || "none"})`,
    );
  }
  return shapes[0];
}

async function describe(p: any, shape: string): Promise<Submission> {
  if (shape === "code") {
    const source = String(p.source).trim();
    const preview = source.length > 1200 ? source.slice(0, 1200) + "\n…" : source;
    return {
      shape, title: "Run agent protocol", name: p.name || "Protocol",
      summary: `${p.name || "Protocol"}\n\n${preview}`,
      body: { source, devices: p.devices || [], variables: p.variables || {} },
      confirm: ACTUATING.test(source),
    };
  }
  if (shape === "skill") {
    const skill: any = await callLabBackend(`/api/skills/${encodeURIComponent(String(p.skill).trim())}`);
    const variables = { ...(skill.variables || {}), ...(p.variables || {}) };
    return {
      shape, title: "Run skill", name: skill.name,
      summary: `${skill.name} (v${skill.version})\nVariables: ${JSON.stringify(variables)}`,
      body: { source: skill.source, skill: skill.slug, variables, devices: p.devices || [] },
      confirm: true,
    };
  }
  if (shape === "steady") {
    const cam = p.cam_id || "cam2";
    return {
      shape, title: "Confirm experiment", name: p.name || "Steady-state recipe",
      summary: `Steady-state recipe: 40 °C, 6 W cap, cam ${cam}, profile ${p.profile_name || "auto"}.`,
      body: { recipe: { shape: "steady", params: { cam_id: cam, profile_name: p.profile_name } } },
      confirm: true,
    };
  }
  if (shape === "calibrate") {
    if (!p.cam_id) throw new Error("preset='calibrate' requires cam_id");
    const params = {
      cam_id: p.cam_id, power_w: p.power_w ?? 5, duration_sec: p.duration_sec ?? 120,
      max_power_w: p.max_power_w ?? 6, channel: p.channel, profile_name: p.profile_name,
    };
    return {
      shape, title: "Start heater calibration", name: p.name || `Calibrate ${p.cam_id}`,
      summary: `Fixed ${params.power_w} W for ${params.duration_sec} s on ${p.cam_id} ` +
        `(cap ${params.max_power_w} W, stops at 65 °C, output off at the end). ` +
        `Produces a profile candidate${p.profile_name ? ` named ${p.profile_name}` : ""}.`,
      body: { recipe: { shape: "calibrate", params } },
      confirm: true,
    };
  }
  if (shape === "cool") {
    if (!p.cam_id || p.below_c == null) throw new Error("preset='cool' requires cam_id and below_c");
    const params = {
      cam_id: p.cam_id, below_c: p.below_c, max_sec: p.max_wait_sec ?? 900,
      sample_sec: p.sample_sec ?? 15,
    };
    return {
      shape, title: "Wait for cooling", name: p.name || `Cool ${p.cam_id} to ${p.below_c} °C`,
      summary: `Every output off, then read ${p.cam_id} every ${params.sample_sec} s until it is at or below ` +
        `${p.below_c} °C (at most ${params.max_sec} s).`,
      body: { recipe: { shape: "cool", params } },
      // Passive: it only switches outputs off and reads the camera.
      confirm: false,
    };
  }
  if (shape === "spec") {
    return {
      shape, title: "Confirm experiment", name: p.name || "Declarative spec",
      summary: [
        p.name || "Declarative spec",
        ...p.steps.map((step: any, index: number) =>
          `${index + 1}. ${step.title || step.type} ${step.target_c ?? step.power_w ?? step.duration_sec ?? ""}`),
        `Safety ${JSON.stringify(p.safety || {})}; criterion ${p.criterion || "steps_completed"}.`,
      ].join("\n"),
      body: { recipe: { shape: "spec", params: {
        name: p.name, cam_id: p.cam_id, steps: p.steps, safety: p.safety,
        criterion: p.criterion, max_attempts: p.max_attempts,
        max_total_sec: p.max_total_sec, plan_id: p.plan_id,
        channel: p.channel, profile_name: p.profile_name, sample_sec: p.sample_sec,
        environment_note: p.environment_note,
      } } },
      confirm: true,
    };
  }
  if (shape === "loop") {
    if (!p.plan_id) throw new Error("rounds recipes require plan_id");
    const plan = loopPlan(p);
    const label = (r: any, to: string, sec: string, none: string) => {
      if (r[to] != null) return `temp ${r[to]}`;
      if (r[sec] != null) return `time ${r[sec]}s`;
      if (p[to] != null) return `temp ${p[to]}`;
      if (p[sec] != null) return `time ${p[sec]}s`;
      return none;
    };
    return {
      shape, title: "Start loop experiment", name: p.name || `Loop ${plan.rounds.length} rounds`,
      summary: [
        `Loop: ${plan.rounds.length} round(s), hardware ${plan.hardware}, plan ${plan.plan_id}`,
        ...plan.rounds.map((r: any, i: number) =>
          `${i + 1}. ${r.cam || p.cam_id || "cam"} | heat ${label(r, "heat_to", "heat_sec", "no heat")} | ` +
          `cool ${label(r, "cool_to", "cool_sec", "no cool")}`),
        plan.sample_interval_sec != null ? `Sample ${plan.sample_interval_sec} s` : "Sample: plan default",
      ].join("\n"),
      body: { recipe: { shape: "loop", params: plan } },
      confirm: true,
    };
  }
  if (shape === "target") {
    if (p.cam_id == null || p.max_power_w == null) {
      throw new Error("target control requires cam_id and max_power_w");
    }
    const safety: Record<string, any> = { ...(p.safety || {}), max_power_w: p.max_power_w };
    if (p.max_temp_c != null && safety.max_temp_c == null) safety.max_temp_c = p.max_temp_c;
    return {
      shape, title: "Start target control?", name: p.name || `Target ${Number(p.target_c)} °C`,
      summary: `${p.cam_id}, target ${Number(p.target_c)} °C, cap ${p.max_power_w} W, ramp/hold/cool ` +
        `${p.ramp_sec ?? 300}/${p.hold_sec ?? 0}/${p.cool_sec ?? 0} s, profile ${p.profile_name || "auto"}. ` +
        `Safety ${JSON.stringify(safety)}. Runs as a protocol through the controller.`,
      body: {
        recipe: { shape: "target", params: {
          target_c: p.target_c, max_power_w: p.max_power_w,
          ramp_sec: p.ramp_sec, hold_sec: p.hold_sec, cool_sec: p.cool_sec,
          sample_sec: p.sample_sec, cam_id: p.cam_id,
          channel: p.channel, profile_name: p.profile_name,
        } },
        safety,
      },
      confirm: true,
    };
  }
  // timed: one round of a loop, durations default from the plan
  const planId = p.plan_id || "plan_1";
  let defaults: any = {};
  try {
    defaults = await callLabBackend(`/api/plans/${encodeURIComponent(planId)}/defaults`, "GET");
  } catch { /* plan defaults are optional */ }
  const heatSec = Number(p.heat_duration_sec ?? defaults.heat_duration_sec ?? 0) || 0;
  const coolSec = Number(p.cool_duration_sec ?? defaults.cool_duration_sec ?? 0) || 0;
  if (heatSec <= 0 && coolSec <= 0) {
    throw new Error("timed recipes need a positive heat_duration_sec or cool_duration_sec; " +
      "for an observation-only round use rounds with stop_sec, or target_c for closed-loop heating");
  }
  const startMode = p.start_mode ?? defaults.start_mode ?? "Start with Both";
  const sampleSec = p.sample_interval_sec ?? defaults.sample_interval_sec ?? 60;
  return {
    shape, title: "Start timed experiment", name: p.name || `Timed round ${heatSec}/${coolSec}s`,
    summary: [
      `Timed round on plan ${planId}`,
      `Heat ${heatSec}s, cool ${coolSec}s, sample ${sampleSec}s`,
      `Mode ${startMode}, camera ${p.cam_id || "all"}, channel ${p.channel || "CH1"}` +
        (p.voltage != null ? `, supply ${p.voltage} V / ${p.current ?? "?"} A` : ""),
    ].join("\n"),
    body: {
      plan_id: planId,
      recipe: { shape: "timed", params: {
        heat_sec: heatSec, cool_sec: coolSec, start_mode: startMode,
        sample_interval_sec: sampleSec, channel: p.channel || "CH1",
        cam_id: p.cam_id, plan_id: planId, voltage: p.voltage, current: p.current,
      } },
      defaults: { heat_duration_sec: heatSec, cool_duration_sec: coolSec,
                  sample_interval_sec: sampleSec, start_mode: startMode },
    },
    confirm: true,
  };
}

export function registerRunTools(pi: ExtensionAPI) {
  pi.registerTool({
    name: "tool_run",
    label: "Run an experiment",
    description:
      "Start one experiment. Every shape runs as one recorded protocol: target_c (adaptive closed-loop ramp/hold/cool), steps (declarative spec), rounds (multi-round heat/cool loop), heat_duration_sec/cool_duration_sec (one timed round), preset='steady_state' (tested 40 °C recipe), preset='calibrate' (fixed low-power step that learns the specimen's thermal model), skill (a saved protocol) or source (your own Python protocol). " +
      "Protocol code uses the lab object: reads lab.read('temperature', cam_id=...) / lab.read('power_output', channel=...) / lab.read('laser') / lab.read('jasper') / lab.read(<device id>), lab.devices(); actions lab.controlled_heat(...), lab.calibrate(cam_id, power_w, duration_sec), lab.run_loop(...), lab.run_spec(...), lab.run_steady_state(...), lab.set_output(channel, voltage, current, on=True), lab.all_off(), lab.laser(on), lab.jasper_shutter('open'|'close'), lab.jasper_power(w), lab.expose_laser(device_id, power_w, duration_sec), lab.capture(cam_id); helpers lab.ensure, lab.wait, lab.wait_until, lab.record, lab.checkpoint, lab.variable, lab.science, lab.decide, lab.evidence; notebook lab.notes.search(q=..., tags=...) / lab.notes.add(...) (science/decide results are saved as a lab note when the run ends). " +
      "Code may define functions, use while/try and import math, statistics, random, json, time, datetime and numpy; file, OS, network and dunder access are refused. Whatever the protocol energized is switched off when it ends.",
    promptSnippet: "Run an experiment (target, steps, rounds, timed, preset, skill or code) as one protocol",
    promptGuidelines: [
      "Shape routing: target_c + max_power_w -> adaptive controller; steps -> declarative spec; rounds -> multi-round loop; heat/cool_duration_sec -> one timed round; preset='steady_state' -> tested recipe; preset='calibrate' -> thermal model; preset='cool' -> wait with outputs off until cam_id reads <= below_c; skill -> saved protocol; source -> your own protocol for conditional retries, sweeps or anything the shapes cannot express.",
      "To let the specimen cool between runs use preset='cool' (it measures and reports how long it took), not bash sleep; its result says the real elapsed time.",
      "A DC loop or timed round that heats needs voltage and current; otherwise the run is refused (the loop default 5 V / 1 A is only ~0.9 W on a 27 ohm heater).",
      "Choose the parameters yourself from active thermal profiles, recent history and the goal; state assumptions in one confirmation list instead of asking for every value.",
      "target: cam_id and max_power_w are required. spec: steps use hold_power/ramp_temp/hold_temp/cool/wait; safety.max_power_w is required. loop: rounds carry cam and heat/cool triggers; hardware is dc|laser|both|vlm_only; plan_id is required. calibrate: keep 3-6 W for 90-120 s; it returns a profile candidate.",
      "In code, read observations before deciding to retry or stop; use lab.evidence(values, target=..., tolerance=..., min_repeats=...) and lab.science(...) for claims; lab.variable(name, default) values can be changed live with tool_runs(action='modify'). Jasper emission itself stays in the vendor GUI.",
      "After starting, use tool_runs(action='wait') or let the run wake this conversation; stop with tool_runs(action='stop').",
      "Built-in shapes record measured facts (science.observed: reached_at_sec, peak/final/hold temperatures, overshoot, power) and no verdict; judge them against the user's actual goal and state the conclusion yourself.",
      "Never start a second experiment while one is active. auto_approve=false records the run for the operator to approve in the Experiments panel.",
      "Runs started for one user request are grouped under that request in Activity automatically; pass task_id only to join this run to an earlier request's group.",
    ],
    parameters: Type.Object({
      name: Type.Optional(Type.String({ description: "Short run name; temperatures as °C (e.g. 'Heat to 45 °C, 60 s ramp')" })),
      preset: Type.Optional(Type.Union([Type.Literal("steady_state"), Type.Literal("calibrate"), Type.Literal("cool")])),
      source: Type.Optional(Type.String({ description: "Your Python protocol using the lab object" })),
      skill: Type.Optional(Type.String({ description: "Saved skill name or slug (tool_skill)" })),
      variables: Type.Optional(Type.Object({}, { additionalProperties: true, description: "code/skill: values read with lab.variable" })),
      devices: Type.Optional(Type.Array(Type.String(), { description: "code/skill: device resources the protocol may hold" })),
      auto_approve: Type.Optional(Type.Boolean({ description: "Ask in chat and start (default true). false records the run for the operator to approve in the Experiments panel." })),
      notify_session: Type.Optional(Type.Boolean({ description: "Wake this conversation when the run finishes (default true)." })),
      max_duration_sec: Type.Optional(Type.Integer({ minimum: 1, maximum: 86400, description: "code/skill: wall-clock budget (default 7200)" })),

      // target / calibrate
      target_c: Type.Optional(Type.Number({ description: "Closed-loop target temperature" })),
      ramp_sec: Type.Optional(Type.Number()),
      hold_sec: Type.Optional(Type.Number()),
      cool_sec: Type.Optional(Type.Number()),
      power_w: Type.Optional(Type.Number({ description: "calibrate: fixed step power (default 5 W)" })),
      duration_sec: Type.Optional(Type.Number({ description: "calibrate: step duration (default 120 s, max 300)" })),
      max_power_w: Type.Optional(Type.Number({ description: "Power budget (target, calibrate)" })),
      max_temp_c: Type.Optional(Type.Number({ description: "Temperature safety cap" })),

      // spec
      steps: Type.Optional(Type.Array(Type.Object({
        type: Type.String({ description: "hold_power | ramp_temp | hold_temp | cool | wait" }),
        title: Type.Optional(Type.String()),
        power_w: Type.Optional(Type.Number()),
        target_c: Type.Optional(Type.Number()),
        duration_sec: Type.Optional(Type.Number()),
        until: Type.Optional(Type.Object({
          max_sec: Type.Optional(Type.Number()),
          temp_below: Type.Optional(Type.Number()),
          temp_at_least: Type.Optional(Type.Number()),
          temp_stable: Type.Optional(Type.Boolean()),
        })),
      }), { description: "Ordered experiment steps" })),
      safety: Type.Optional(Type.Object({
        max_power_w: Type.Optional(Type.Number()),
        max_temp_c: Type.Optional(Type.Number()),
        max_current_a: Type.Optional(Type.Number()),
        max_voltage_v: Type.Optional(Type.Number()),
        max_laser_power_w: Type.Optional(Type.Number()),
        allow_open_loop: Type.Optional(Type.Boolean()),
      })),
      criterion: Type.Optional(Type.Union([Type.Literal("steps_completed"), Type.Literal("steady_holds")])),
      max_attempts: Type.Optional(Type.Integer({ minimum: 1, maximum: 20 })),
      max_total_sec: Type.Optional(Type.Integer({ minimum: 1, maximum: 86400, description: "spec: total time budget; default = sum of the step time limits x max_attempts. Spec checks run before the run starts." })),

      // loop
      rounds: Type.Optional(Type.Array(Type.Object({
        cam: Type.Optional(Type.String()),
        heat_to: Type.Optional(Type.Number()),
        heat_max_sec: Type.Optional(Type.Number()),
        heat_sec: Type.Optional(Type.Number()),
        cool_to: Type.Optional(Type.Number()),
        cool_max_sec: Type.Optional(Type.Number()),
        cool_sec: Type.Optional(Type.Number()),
        start_below: Type.Optional(Type.Number()),
        start_above: Type.Optional(Type.Number()),
        start_stable: Type.Optional(Type.Boolean()),
        start_at: Type.Optional(Type.String()),
        rest_sec: Type.Optional(Type.Number()),
        stop_sec: Type.Optional(Type.Number()),
        stop_below: Type.Optional(Type.Number()),
        stop_above: Type.Optional(Type.Number()),
        anomaly_below: Type.Optional(Type.Number()),
      }), { description: "One object per round" })),
      hardware: Type.Optional(Type.String({ description: "dc | laser | both | vlm_only" })),
      num_rounds: Type.Optional(Type.Integer({ minimum: 1, maximum: 1000 })),
      sample_interval_sec: Type.Optional(Type.Number()),
      probe_interval_sec: Type.Optional(Type.Number()),
      end_at: Type.Optional(Type.String()),

      // loop / timed DC supply setting
      voltage: Type.Optional(Type.Number({ description: "loop/timed with DC heating: supply voltage (V); required with current" })),
      current: Type.Optional(Type.Number({ description: "loop/timed with DC heating: supply current limit (A)" })),

      // cool preset
      below_c: Type.Optional(Type.Number({ description: "preset='cool': wait until cam_id reads at or below this (°C)" })),
      max_wait_sec: Type.Optional(Type.Number({ description: "preset='cool': give up after this long (default 900 s)" })),

      // timed round
      heat_duration_sec: Type.Optional(Type.Number()),
      cool_duration_sec: Type.Optional(Type.Number()),
      start_mode: Type.Optional(Type.String({ description: "Start with DC | Start with Laser | Start with Both | Start VLM Only" })),

      // shared
      cam_id: Type.Optional(Type.String()),
      channel: Type.Optional(Type.String()),
      sample_sec: Type.Optional(Type.Number()),
      plan_id: Type.Optional(Type.String()),
      profile_name: Type.Optional(Type.String()),
      environment_note: Type.Optional(Type.String()),
      task_id: Type.Optional(Type.String({
        description: "Optional. Runs of one user request are grouped automatically; pass an earlier group's id only to join it.",
      })),
    }),
    async execute(_toolCallId, params, signal, _onUpdate, ctx) {
      const p: any = params;
      const shape = shapeOf(p);
      const sub = await describe(p, shape);
      const autoApprove = p.auto_approve !== false;

      if (autoApprove && sub.confirm) {
        const decision = await requestStart(ctx, sub.title, sub.summary, signal);
        if (decision.action === "cancel") {
          return { content: [{ type: "text", text: "The experiment was not started." }], details: { mode: "protocol", shape, status: "cancelled" } };
        }
        if (decision.action === "modify") {
          return { content: [{ type: "text", text: modifiedReply(decision.changes, "Call tool_run again with the revised parameters and ask for approval.") }], details: { mode: "protocol", shape, status: "modified" } };
        }
      } else if (autoApprove) {
        ctx.ui.notify(`${sub.name}: read-only protocol started (no hardware output).`, "info");
      }

      const { defaults, ...body } = sub.body;
      if (defaults) {
        try {
          await callLabBackend(`/api/plans/${encodeURIComponent(body.plan_id)}/defaults`, "POST", defaults);
        } catch { /* defaults persistence is best effort */ }
      }
      const request = turnRequest(ctx.sessionManager?.getSessionId?.());
      const result: any = await callLabBackend("/api/protocols/run", "POST", {
        name: sub.name,
        safety: p.safety || {},
        plan_id: p.plan_id || undefined,
        session_id: ctx.sessionManager?.getSessionId?.() || undefined,
        max_duration_sec: p.max_duration_sec ?? 7200,
        auto_approve: autoApprove,
        notify_session: p.notify_session !== false,
        // Group under the user request this turn serves (see turn_context.js).
        task_id: p.task_id || request?.id,
        task_title: request?.title || undefined,
        submission_id: newSubmissionId(),
        ...body,
      });
      await notifyStateChanged("experiment_run", { run_id: result.run_id });
      if (!autoApprove) {
        return {
          content: [{ type: "text", text: `Run ${result.run_id} is awaiting operator approval in the Experiments panel.` }],
          details: { mode: "protocol", shape, status: "awaiting_approval", run_id: result.run_id },
        };
      }
      await notifyFrontendUI("show_system_toast", { type: "success", message: `${sub.name} started` });
      return {
        content: [{
          type: "text",
          text: `${sub.name} started as protocol ${result.run_id}. ` +
            `Wait with tool_runs(action="wait", run_id="${result.run_id}") or stop with tool_runs(action="stop", run_id="${result.run_id}").`,
        }],
        details: { mode: "protocol", shape, status: "running", run_id: result.run_id, skill: body.skill },
      };
    },
  });
}
