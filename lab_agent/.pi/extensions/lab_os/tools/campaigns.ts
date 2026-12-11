import type { ExtensionAPI } from "@earendil-works/pi-coding-agent";
import { Type } from "typebox";
import { callLabBackend } from "../utils/api.js";
import { modifiedReply, requestStart } from "../utils/start_decision.js";

/**
 * Campaign = the durable multi-run search layer above one experiment run.
 * A single tool covers design, creation, reading, candidate submission,
 * lifecycle, observation and deletion. The agent defines the problem and picks
 * every candidate; the backend runner owns execution within the approved budget.
 */

function manifestFromParams(params: any) {
  const manifest: any = {
    objective: params.objective,
    variables: params.variables,
    budget: params.budget,
    template: params.template,
  };
  if (params.constraints) manifest.constraints = params.constraints;
  if (params.stopping) manifest.stopping = params.stopping;
  if (params.autonomy) manifest.autonomy = params.autonomy;
  return manifest;
}

function campaignSummary(campaign: any) {
  const manifest = campaign.manifest || {};
  const objective = manifest.objective || {};
  const variables = (manifest.variables || [])
    .map((v: any) => v.type === "categorical"
      ? `${v.name} in [${(v.values || []).join(", ")}]`
      : `${v.name} ${v.lower}..${v.upper}${v.unit ? " " + v.unit : ""}`)
    .join("; ");
  return [
    `${campaign.campaign_id} ${campaign.name} (${campaign.status})`,
    objective.target_value != null
      ? `Objective: ${objective.metric} target ${objective.target_value} (closer is better)`
      : `Objective: ${objective.direction} ${objective.metric}`,
    `Variables: ${variables}`,
    `Budget: ${manifest.budget?.max_runs ?? "?"} runs`,
    `Candidates chosen by: the agent (wait timeout ${manifest.autonomy?.agent_wait_timeout_sec ?? 1800}s)`,
    `Process: ${manifest.template?.kind ?? "thermal_spec"}`,
    `Candidates: ${(campaign.candidates || []).length}`,
  ].join("\n");
}

export function registerCampaignTools(pi: ExtensionAPI) {
  pi.registerTool({
    name: "tool_campaign",
    label: "Design, read or control a multi-run campaign",
    description:
      "The single campaign entry point. action=design derives variable ranges/budget from the objective (optionally creates the draft); action=create creates a draft manifest; action=get lists campaigns or reads one with its ranked report; action=submit adds the next candidate you chose; action=control runs approve|start|pause|resume|stop; action=record attaches a completed run's metrics to a candidate; action=delete removes a draft or finished campaign; action=wait polls a campaign until its status or a candidate changes (cap 600 s, include_report on timeout). Nothing runs until the campaign is approved and started.",
    promptSnippet: "Manage a multi-run search or optimization campaign",
    promptGuidelines: [
      "Use a campaign when the goal is a search/sweep/optimization over several runs; do not run candidates one at a time by hand.",
      "design is for deriving ranges from an objective and constraints; create is for an explicit manifest. design with create=true creates the draft.",
      "The objective metric must be one a completed run reports (final_temp_c, hold_end_temp_c, max_temp_c, hold_max_deviation_c, peak_power_w, ...), or use terms for a weighted score. Use hold_end_temp_c when a cooling phase should not count toward the final temperature.",
      "Supported metrics: final_temp_c, max_temp_c, min_temp_c, hold_max_deviation_c, hold_mean_deviation_c, hold_std_c, hold_stability, max_error_c, mean_power_w, peak_power_w, duration_sec, sample_count.",
      "template.plan_id must be an existing plan; every candidate run is recorded into that plan.",
      "If tool_list_thermal_profiles shows more than one active profile, set template.profile_name explicitly. Otherwise every candidate fails at preflight with a profile-ambiguity error.",
      "action=start approves a draft and starts it with one Start/Modify/Cancel card; action=approve is only for review-only approval (it does not start). Stop is always safe.",
      "You pick every candidate: the runner waits for action=submit, which is validated against variables/constraints and the budget. agent_wait_timeout_sec (default 1800) pauses the campaign if no candidate arrives.",
      "The campaign wakes this conversation with a [Lab campaign] decision prompt after each candidate. Read the evidence first, then submit one candidate or stop; stay inside the approved envelope and do not ask the user for values the manifest already constrains.",
      "If no feasible region exists the campaign pauses with the evidence; stop it or design a replacement. Never widen safety limits.",
      "After creating or designing a campaign, show the summary and ask the user to approve it.",
    ],
    parameters: Type.Object({
      action: Type.Union([
        Type.Literal("design"), Type.Literal("create"), Type.Literal("get"),
        Type.Literal("submit"), Type.Literal("control"),
        Type.Literal("record"), Type.Literal("delete"), Type.Literal("wait"),
      ]),
      campaign_id: Type.Optional(Type.String()),
      name: Type.Optional(Type.String({ description: "Campaign name (design with create, or create)" })),
      description: Type.Optional(Type.String()),
      create: Type.Optional(Type.Boolean({ description: "design: also create the draft, default false" })),
      process_kind: Type.Optional(Type.String({ description: "design: thermal_spec (the only process)" })),
      objective: Type.Optional(Type.Object({
        metric: Type.Optional(Type.String()),
        direction: Type.Optional(Type.Union([Type.Literal("maximize"), Type.Literal("minimize")])),
        terms: Type.Optional(Type.Array(Type.Object({
          metric: Type.String(),
          direction: Type.Optional(Type.Union([Type.Literal("maximize"), Type.Literal("minimize")])),
          weight: Type.Optional(Type.Number()),
        }))),
        target_value: Type.Optional(Type.Number()),
      })),
      variables: Type.Optional(Type.Array(Type.Object({
        name: Type.String(),
        type: Type.Optional(Type.Union([Type.Literal("float"), Type.Literal("int"), Type.Literal("categorical")])),
        lower: Type.Optional(Type.Number()),
        upper: Type.Optional(Type.Number()),
        values: Type.Optional(Type.Array(Type.Any())),
        unit: Type.Optional(Type.String()),
      }))),
      constraints: Type.Optional(Type.Array(Type.Object({
        variable: Type.Optional(Type.String()),
        metric: Type.Optional(Type.String()),
        op: Type.Union([Type.Literal("<="), Type.Literal("<"), Type.Literal(">="), Type.Literal(">"), Type.Literal("=="), Type.Literal("!=")]),
        value: Type.Union([Type.Number(), Type.String()]),
      }))),
      budget: Type.Optional(Type.Object({
        max_runs: Type.Integer({ minimum: 1, maximum: 100000 }),
        max_total_sec: Type.Optional(Type.Number()),
      })),
      stopping: Type.Optional(Type.Object({
        target_value: Type.Optional(Type.Number()),
        max_runs_without_improvement: Type.Optional(Type.Integer({ minimum: 1 })),
      })),
      autonomy: Type.Optional(Type.Object({
        approval: Type.Optional(Type.Literal("campaign")),
        agent_wait_timeout_sec: Type.Optional(Type.Number({
          minimum: 1, maximum: 86400,
          description: "pause after this many seconds without a submitted candidate (default 1800)",
        })),
      })),
      template: Type.Optional(Type.Object({
        kind: Type.Optional(Type.String()),
        cam_id: Type.Optional(Type.String()),
        plan_id: Type.Optional(Type.String()),
        channel: Type.Optional(Type.String()),
        profile_name: Type.Optional(Type.String()),
        environment_note: Type.Optional(Type.String()),
        sample_sec: Type.Optional(Type.Number()),
        baseline_sec: Type.Optional(Type.Number()),
        ramp_sec: Type.Optional(Type.Number()),
        hold_sec: Type.Optional(Type.Number()),
        cool_sec: Type.Optional(Type.Number()),
        criterion: Type.Optional(Type.Union([Type.Literal("steps_completed"), Type.Literal("steady_holds")])),
        max_attempts: Type.Optional(Type.Integer({ minimum: 1, maximum: 20 })),
        max_total_sec: Type.Optional(Type.Number()),
        required_capabilities: Type.Optional(Type.Array(Type.String())),
        safety: Type.Optional(Type.Object({
          max_power_w: Type.Optional(Type.Number()),
          max_temp_c: Type.Optional(Type.Number()),
          max_voltage_v: Type.Optional(Type.Number()),
          max_current_a: Type.Optional(Type.Number()),
        })),
        steps: Type.Optional(Type.Array(Type.Any())),
      }, { additionalProperties: true })),
      limits: Type.Optional(Type.Object({
        max_power_w: Type.Optional(Type.Number()),
        max_temp_c: Type.Optional(Type.Number()),
      })),
      status: Type.Optional(Type.Union([
        Type.Literal("draft"), Type.Literal("approved"), Type.Literal("running"),
        Type.Literal("paused"), Type.Literal("completed"), Type.Literal("stopped"), Type.Literal("failed"),
      ])),
      limit: Type.Optional(Type.Integer({ minimum: 1, maximum: 200 })),
      include_report: Type.Optional(Type.Boolean()),
      max_wait_sec: Type.Optional(Type.Number({ description: "wait: maximum wait (default 120, cap 600)" })),
      control_action: Type.Optional(Type.Union([
        Type.Literal("approve"), Type.Literal("start"), Type.Literal("pause"),
        Type.Literal("resume"), Type.Literal("stop"),
      ], { description: "action=control: lifecycle action" })),
      candidate_id: Type.Optional(Type.String()),
      parameters: Type.Optional(Type.Record(Type.String(), Type.Any(), {
        description: "submit: parameter set for one candidate, validated against the manifest variables",
      })),
      note: Type.Optional(Type.String()),
      metrics: Type.Optional(Type.Record(Type.String(), Type.Number())),
      valid: Type.Optional(Type.Boolean()),
      run_id: Type.Optional(Type.String()),
      failure_class: Type.Optional(Type.String()),
    }),
    async execute(_id, params, signal, _onUpdate, ctx) {
      const action = params.action;
      const requireCampaign = () => {
        if (!params.campaign_id) throw new Error(`action=${action} requires campaign_id`);
        return `/api/campaigns/${encodeURIComponent(params.campaign_id)}`;
      };
      try {
        if (action === "design") {
          const design: any = await callLabBackend("/api/campaigns/design", "POST", {
            process_kind: params.process_kind,
            objective: params.objective,
            constraints: params.constraints,
            template: params.template,
            budget: params.budget,
            limits: params.limits,
          });
          if (!params.create) {
            return {
              content: [{ type: "text", text: JSON.stringify(design) }],
              details: { manifest: design.manifest, rationale: design.rationale },
            };
          }
          const campaign: any = await callLabBackend("/api/campaigns", "POST", {
            name: params.name,
            description: params.description,
            manifest: design.manifest,
            session_id: ctx.sessionManager?.getSessionId?.() || undefined,
          });
          return {
            content: [{ type: "text", text: campaignSummary(campaign) + "\n\nDesign rationale:\n- " + (design.rationale || []).join("\n- ") }],
            details: { campaign_id: campaign.campaign_id, status: campaign.status, warnings: design.warnings },
          };
        }

        if (action === "create") {
          if (!params.name || !params.objective || !params.variables || !params.budget || !params.template) {
            throw new Error("action=create requires name, objective, variables, budget and template");
          }
          const campaign: any = await callLabBackend("/api/campaigns", "POST", {
            name: params.name,
            description: params.description,
            manifest: manifestFromParams(params),
            session_id: ctx.sessionManager?.getSessionId?.() || undefined,
          });
          return {
            content: [{ type: "text", text: campaignSummary(campaign) }],
            details: { campaign_id: campaign.campaign_id, status: campaign.status },
          };
        }

        if (action === "get") {
          if (!params.campaign_id) {
            const query = new URLSearchParams();
            if (params.status) query.set("status", params.status);
            if (params.limit) query.set("limit", String(params.limit));
            const result: any = await callLabBackend(`/api/campaigns${query.size ? "?" + query : ""}`);
            return { content: [{ type: "text", text: JSON.stringify(result) }], details: {} };
          }
          const campaign: any = await callLabBackend(requireCampaign());
          const report = params.include_report
            ? await callLabBackend(`${requireCampaign()}/report`)
            : undefined;
          return {
            content: [{ type: "text", text: JSON.stringify(report ? { campaign, report } : campaign) }],
            details: { campaign_id: params.campaign_id, status: campaign.status },
          };
        }

        if (action === "wait") {
          const path = requireCampaign();
          const maxMs = Math.min(600, Math.max(1, Number(params.max_wait_sec ?? 120))) * 1000;
          const started = Date.now();
          const terminal = new Set(["completed", "stopped", "failed"]);
          let previous: string | null = null;
          let latest: any = null;
          while (Date.now() - started < maxMs) {
            if (signal?.aborted) {
              return { content: [{ type: "text", text: "Wait aborted (the campaign is still active)." }], details: {} };
            }
            latest = await callLabBackend(path);
            const signature = JSON.stringify({
              status: latest.status,
              candidates: (latest.candidates || []).map((c: any) => ({ id: c.candidate_id, status: c.status, run_id: c.run_id })),
            });
            if (terminal.has(latest.status) || (previous !== null && signature !== previous)) {
              return {
                content: [{ type: "text", text: JSON.stringify({ changed: previous !== null, campaign: latest }) }],
                details: { changed: previous !== null, status: latest.status },
              };
            }
            previous = signature;
            await new Promise((resolve) => setTimeout(resolve, 2000));
          }
          const report = params.include_report ? await callLabBackend(`${path}/report`) : undefined;
          return {
            content: [{ type: "text", text: JSON.stringify({ changed: false, timed_out: true, campaign: latest, report }) }],
            details: { changed: false, timed_out: true, status: latest?.status },
          };
        }

        if (action === "submit") {
          const path = requireCampaign();
          if (!params.parameters) throw new Error("action=submit requires parameters");
          const result: any = await callLabBackend(`${path}/candidates`, "POST", {
            parameters: params.parameters,
            note: params.note || "",
          });
          return {
            content: [{ type: "text", text: JSON.stringify(result) }],
            details: { candidate_id: result.candidate?.candidate_id, status: result.campaign?.status },
          };
        }

        if (action === "control") {
          const controlAction = params.control_action;
          if (!controlAction) throw new Error("action=control requires control_action");
          const path = requireCampaign();
          const current: any = await callLabBackend(path);
          if (controlAction === "approve") {
            if (current.status !== "draft") {
              return { content: [{ type: "text", text: `Campaign is ${current.status}, not draft.` }], details: { status: current.status } };
            }
            const ok = await ctx.ui.confirm("Approve campaign", campaignSummary(current), { signal });
            if (!ok) {
              return { content: [{ type: "text", text: "Campaign approval was cancelled; it remains a draft." }], details: { status: current.status } };
            }
            const approved: any = await callLabBackend(`${path}/approve`, "POST");
            return { content: [{ type: "text", text: campaignSummary(approved) }], details: { status: approved.status } };
          }
          if (controlAction === "start") {
            if (!["draft", "approved"].includes(current.status)) {
              return { content: [{ type: "text", text: `Campaign is ${current.status}; only a draft or approved campaign can start.` }], details: { status: current.status } };
            }
            const title = current.status === "draft"
              ? "Start campaign (approves the draft)"
              : "Start campaign";
            const decision = await requestStart(
              ctx, title, campaignSummary(current), signal,
              "e.g. change variables, budget, template safety or the agent wait timeout",
            );
            if (decision.action === "cancel") {
              return { content: [{ type: "text", text: "Campaign start was cancelled." }], details: { status: current.status } };
            }
            if (decision.action === "modify") {
              return { content: [{ type: "text", text: modifiedReply(decision.changes, `The campaign is still ${current.status}. Adjust the manifest and create a new draft (or ask the user to edit it); do not start it.`) }], details: { status: current.status } };
            }
            if (current.status === "draft") {
              await callLabBackend(`${path}/approve`, "POST");
            }
            const started: any = await callLabBackend(`${path}/start`, "POST");
            return { content: [{ type: "text", text: campaignSummary(started) }], details: { status: started.status } };
          }
          const result: any = await callLabBackend(`${path}/${controlAction}`, "POST");
          return { content: [{ type: "text", text: campaignSummary(result) }], details: { status: result.status } };
        }

        if (action === "record") {
          const path = requireCampaign();
          if (!params.candidate_id || !params.metrics) throw new Error("action=record requires candidate_id and metrics");
          const result: any = await callLabBackend(
            `${path}/candidates/${encodeURIComponent(params.candidate_id)}/observe`, "POST", {
              metrics: params.metrics,
              valid: params.valid !== false,
              run_id: params.run_id,
              failure_class: params.failure_class,
            });
          return {
            content: [{ type: "text", text: JSON.stringify({ candidate: result.candidate, best: result.campaign.best }) }],
            details: { candidate_id: params.candidate_id, best: result.campaign.best },
          };
        }

        const path = requireCampaign();
        const current: any = await callLabBackend(path);
        if (!["draft", "completed", "stopped", "failed"].includes(current.status)) {
          return { content: [{ type: "text", text: `Campaign is ${current.status}; stop it before deleting.` }], details: { status: current.status } };
        }
        const ok = await ctx.ui.confirm(
          "Delete campaign",
          `${params.campaign_id} (${current.status}) and its candidates/report will be permanently deleted.`,
          { signal },
        );
        if (!ok) {
          return { content: [{ type: "text", text: "Campaign deletion was cancelled." }], details: { status: current.status } };
        }
        const result: any = await callLabBackend(path, "DELETE");
        return { content: [{ type: "text", text: JSON.stringify(result) }], details: result };
      } catch (e) {
        throw new Error(`Campaign ${action} failed: ${e}`);
      }
    },
  });
}
