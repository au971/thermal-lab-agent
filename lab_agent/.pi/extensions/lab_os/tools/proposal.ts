import fs from "node:fs";
import path from "node:path";
import type { ExtensionAPI } from "@earendil-works/pi-coding-agent";
import { Type } from "typebox";

const PLAN_CHOICES = [
  { label: "Approve and run", value: "approve" },
  { label: "Modify the plan", value: "modify" },
  { label: "Cancel", value: "cancel" },
];

/**
 * Planning layer: the agent proposes a structured, step-by-step experiment plan
 * before touching hardware. Read-only plans may be recorded without approval; new
 * specimens / new objectives / unusual parameters are surfaced to the user as a
 * confirmation card (the same ctx.ui.confirm dialog the rest of the UI uses).
 *
 * The plan is persisted under agent_workspace/plans/ for audit.
 */
export function registerProposalTools(pi: ExtensionAPI) {
  pi.registerTool({
    name: "tool_propose_plan",
    label: "Propose a general plan (not a thermal run)",
    description:
      "Present a structured step-by-step plan and, when needed, ask the user to approve it. This is the review card for any plan, including thermal plans; it never submits a hardware experiment. Execute it afterwards with tool_run.",
    promptSnippet: "Propose a general step-by-step plan (advisory only)",
    promptGuidelines: [
      "Use this to present a thermal or non-thermal plan for review. The execution step names tool_run with the concrete recipe (target/ramp/hold/cool or steps); do not claim it has run.",
      "This tool is advisory: approving it does not start hardware. After approval, execute with tool_run.",
      "Use needs_confirmation=false only for read-only planning or analysis.",
      "needs_confirmation=true when the specimen is new/unidentified, the objective or method is new, the target is near a limit, or any parameter is outside the usual range.",
      "Keep each step short and concrete; include est_sec and the real risks (over-temperature, sensor reliability, laser safety).",
      "Call this as the ONLY way you present a plan: never restate the plan text in your chat reply — the card already shows it. After calling, reply with at most one short line (e.g. 'Plan is ready for your approval.').",
      "Keep `goal` to one sentence and each step title short; put the specifics in `detail`. A long prose paragraph in `goal` renders as a wall of text.",
      "If the user cancels or asks to modify, do NOT start any hardware action. Ask what to change (if unclear) and call this again with a revised plan.",
      "The approval card offers Approve / Modify / Cancel; when the user picks Modify they can type the change (for example a different camera), so always pass the full plan through this tool.",
    ],
    parameters: Type.Object({
      goal: Type.String({ description: "One sentence: what the user wants to achieve" }),
      steps: Type.Array(
        Type.Object({
          title: Type.String({ description: "Short imperative step, e.g. 'Probe cold resistance'" }),
          detail: Type.Optional(Type.String({ description: "Optional one-line detail" })),
          est_sec: Type.Optional(Type.Number({ description: "Estimated duration in seconds" })),
        }),
        { description: "Ordered plan steps" }
      ),
      risks: Type.Optional(Type.Array(Type.String({ description: "Risk or safety note" }))),
      needs_confirmation: Type.Optional(Type.Boolean({ description: "Ask the user before proceeding (default true)" })),
    }),
    async execute(toolCallId, params, signal, onUpdate, ctx) {
      const goal = String(params.goal || "").trim();
      const steps = Array.isArray(params.steps) ? params.steps : [];
      const risks = Array.isArray(params.risks) ? params.risks : [];
      const needsConfirm = params.needs_confirmation !== false;

      const totalSec = steps.reduce((sum, s) => sum + (Number(s.est_sec) || 0), 0);
      const fmtDur = (sec: number) => {
        const s = Math.round(Number(sec) || 0);
        if (s < 90) return `${s} s`;
        const m = Math.floor(s / 60);
        const r = s % 60;
        return r ? `${m} min ${r} s` : `${m} min`;
      };
      const stepLines = steps.map((s, i) => {
        const dur = s.est_sec ? ` (~${fmtDur(Number(s.est_sec))})` : "";
        const detail = s.detail ? `\n   ${s.detail}` : "";
        return `${i + 1}. ${s.title}${dur}${detail}`;
      });

      const planText = [
        `Goal: ${goal}`,
        "",
        ...stepLines,
        ...(totalSec > 0 ? ["", `Estimated total: ~${fmtDur(totalSec)}`] : []),
        ...(risks.length ? ["", "Risks:", ...risks.map((r) => `- ${r}`)] : []),
      ].join("\n");

      // Persist for audit (agent_workspace is gitignored).
      const planRecord = {
        ts: new Date().toISOString(),
        goal,
        steps,
        risks,
        estimated_total_sec: totalSec,
        needs_confirmation: needsConfirm,
        approved: null as boolean | null,
      };
      let planPath = "";
      try {
        const dir = path.join(ctx.cwd, "agent_workspace", "plans");
        fs.mkdirSync(dir, { recursive: true });
        planPath = path.join(dir, `${new Date().toISOString().replace(/[:.]/g, "-")}.json`);
        fs.writeFileSync(planPath, JSON.stringify(planRecord, null, 2), "utf-8");
      } catch (e) {
        // Persistence is best-effort; the plan itself still works.
      }

      if (!needsConfirm) {
        planRecord.approved = true;
        try {
          if (planPath) fs.writeFileSync(planPath, JSON.stringify(planRecord, null, 2), "utf-8");
        } catch (e) {}
        return {
          content: [{
            type: "text",
            text: `Plan recorded (routine, auto-approved). Proceed step by step and report progress.\n\n${planText}`,
          }],
          details: { approved: true, executed: false, plan: planRecord },
        };
      }

      const options = PLAN_CHOICES.map((choice) => choice.label);
      // Native pi pattern: long text goes into the selector's title (the
      // built-in confirm() is literally select(`${title}\n${message}`)).
      // Keeping it this way means the same tool works unchanged in the
      // terminal TUI and in the web UI.
      // `choices` lets the Auto-mode policy approve structurally.
      const choice = await ctx.ui.select(`Experiment plan\n\n${planText}`, options, { signal, choices: PLAN_CHOICES } as any);

      if (choice === "Modify the plan") {
        const changes = await ctx.ui.input(
          "What should change?",
          "e.g. use cam2 instead of cam1; keep the target at 60 °C; shorten the hold",
          { signal },
        );
        planRecord.approved = false;
        try {
          if (planPath) fs.writeFileSync(planPath, JSON.stringify(planRecord, null, 2), "utf-8");
        } catch (e) {}
        return {
          content: [{
            type: "text",
            text: changes
              ? `The user wants to MODIFY the plan before approving. Requested changes: "${changes}". Do not touch hardware. Call tool_propose_plan again with the revised steps, then ask for approval again.`
              : "The user chose to modify the plan but gave no details. Ask what should change, then propose a revised plan. Do not touch hardware.",
          }],
          details: { approved: false, modified: true, changes: changes || null, plan: planRecord },
        };
      }

      const approved = choice === "Approve and run";
      planRecord.approved = approved;
      try {
        if (planPath) fs.writeFileSync(planPath, JSON.stringify(planRecord, null, 2), "utf-8");
      } catch (e) {}

      if (!approved) {
        return {
          content: [{
            type: "text",
            text: "The user DID NOT approve this plan. Do not start any hardware action. Ask what to change and propose a revised plan with tool_propose_plan.",
          }],
          details: { approved: false, plan: planRecord },
        };
      }

      return {
        content: [{
          type: "text",
          text: `Plan approved by the user. Execute it step by step; if measured behaviour deviates from the plan, stop and report before changing strategy.\n\n${planText}`,
        }],
        details: { approved: true, plan: planRecord },
      };
    },
  });
}
