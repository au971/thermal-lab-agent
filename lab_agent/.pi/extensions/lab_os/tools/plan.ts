import type { ExtensionAPI } from "@earendil-works/pi-coding-agent";
import { Type } from "typebox";
import { callLabBackend, notifyFrontendUI, notifyStateChanged } from "../utils/api.js";

function compressDataForLLM(data: any): any {
  if (!data || typeof data !== "object") return data;

  if (Array.isArray(data)) {

    if (data.length > 10 && typeof data[0] === "number") {
      const head = data.slice(0, 3);
      const tail = data.slice(-3);
      return [...head, `... (omitting ${data.length - 6} data points in the middle) ...`, ...tail];
    }

    if (data.length > 10 && typeof data[0] === "string" && data[0].includes(":")) {
      return [data[0], data[1], `... (${data.length} sample points in total) ...`, data[data.length - 1]];
    }
    return data.map(compressDataForLLM);
  }

  const result: Record<string, any> = {};
  for (const key of Object.keys(data)) {
    result[key] = compressDataForLLM(data[key]);
  }
  return result;
}

/**
 * One entry point for experiment-plan metadata. Plan files themselves are
 * ordinary data on disk (readable with the file tools); this tool only wraps
 * the backend-owned plan registry so ids, folders and defaults stay aligned.
 */
export function registerPlanTools(pi: ExtensionAPI) {
  pi.registerTool({
    name: "tool_plan",
    label: "Read or change an experiment plan",
    description:
      "The single experiment-plan entry point. action=list lists plans; resolve matches a plan by name/id and never creates one; defaults returns the remembered heat/cool/sample values; data returns a plan's recorded batches and chart configuration; create/rename/delete change the plan registry (create only when the user explicitly asks).",
    promptSnippet: "List, resolve, read, create, rename or delete an experiment plan",
    promptGuidelines: [
      "Use action=resolve to locate an existing plan before saying it does not exist; only call action=create when the user explicitly asks for a new plan.",
      "Before starting an autonomous loop, read action=defaults for the current plan when the user did not specify heat/cool/sample values.",
      "Use action=data to inspect recorded batches and chart configuration. For raw CSV analysis, read the batch files from collected_data/ with the file tools.",
      "action=rename and action=delete affect the plan and its folder; confirm with the user before delete.",
    ],
    parameters: Type.Object({
      action: Type.Union([
        Type.Literal("list"), Type.Literal("resolve"), Type.Literal("defaults"),
        Type.Literal("data"), Type.Literal("create"), Type.Literal("rename"),
        Type.Literal("delete"),
      ], { description: "Plan operation to perform" }),
      plan: Type.Optional(Type.String({ description: "Plan id, name or fuzzy keyword (resolve/defaults/data/rename/delete)" })),
      name: Type.Optional(Type.String({ description: "New plan name (create) or the new name (rename)" })),
      created_by: Type.Optional(Type.String({ description: "Creator signature for create, defaults to 'Agent'" })),
      tags: Type.Optional(Type.Array(Type.String(), { description: "Initial tags for create" })),
      summary_only: Type.Optional(Type.Boolean({
        description: "data: return the structured summary only (default true); false includes sampled point data",
      })),
    }),
    async execute(toolCallId, params, signal, onUpdate, ctx) {
      const action = params.action;
      const planRef = String(params.plan || "").trim();
      const requirePlan = () => {
        if (!planRef) throw new Error(`action=${action} requires the plan id or name`);
        return planRef;
      };
      try {
        if (action === "list") {
          const result: any = await callLabBackend('/api/plans', 'GET');
          ctx.ui.notify(`Successfully retrieved ${result.plans?.length || 0} experiment plans`, "info");
          return { content: [{ type: "text", text: JSON.stringify(result) }], details: {} };
        }

        if (action === "resolve") {
          const plan = requirePlan();
          const result: any = await callLabBackend(`/api/plans/resolve/${encodeURIComponent(plan)}`, 'GET');
          ctx.ui.notify(`Successfully located plan: ${result.name} (${result.plan_id})`, "info");
          return {
            content: [{
              type: "text",
              text: `Location result: existing experiment plan "${result.name}" (plan_id: ${result.plan_id}). This plan already exists; no need to create it.`,
            }],
            details: {},
          };
        }

        if (action === "defaults") {
          const plan = requirePlan();
          const d: any = await callLabBackend(`/api/plans/${encodeURIComponent(plan)}/defaults`, 'GET');
          return {
            content: [{
              type: "text",
              text: `Plan defaults — heat: ${d.heat_duration_sec}s, cool: ${d.cool_duration_sec}s, sample interval: ${d.sample_interval_sec}s, start mode: ${d.start_mode}`,
            }],
            details: {},
          };
        }

        if (action === "data") {
          const plan = requirePlan();
          const summaryMode = params.summary_only ?? true;
          const rawResult: any = await callLabBackend(
            `/api/plans/${encodeURIComponent(plan)}/data?summary_only=${summaryMode}`, 'GET');
          const safe = compressDataForLLM(rawResult);
          ctx.ui.notify(`Read succeeded! Contains ${rawResult.runs ? rawResult.runs.length : 0} historical run batches`, "info");
          return { content: [{ type: "text", text: JSON.stringify(safe) }], details: {} };
        }

        if (action === "create") {
          const name = String(params.name || "").trim();
          if (!name) throw new Error("action=create requires name");
          const result: any = await callLabBackend('/api/plans/create', 'POST', {
            name,
            created_by: params.created_by || "Agent",
            tags: params.tags || [],
          });
          await notifyStateChanged("plans");
          await notifyFrontendUI("show_system_toast", {
            type: "success",
            message: `Agent successfully created a new experiment plan: ${result.name}`,
          });
          ctx.ui.notify(`Experiment plan created: ${result.name}`, "info");
          return { content: [{ type: "text", text: JSON.stringify(result) }], details: {} };
        }

        if (action === "rename") {
          const plan = requirePlan();
          const newName = String(params.name || "").trim();
          if (!newName) throw new Error("action=rename requires name");
          const result: any = await callLabBackend(
            `/api/plans/${encodeURIComponent(plan)}/rename?new_name=${encodeURIComponent(newName)}`, 'POST');
          await notifyStateChanged("plans");
          await notifyFrontendUI("show_system_toast", {
            type: "info",
            message: `Agent has renamed the plan to: ${result.new_name}`,
          });
          ctx.ui.notify(`Experiment plan renamed to: ${result.new_name}`, "info");
          return { content: [{ type: "text", text: JSON.stringify(result) }], details: {} };
        }

        const plan = requirePlan();
        const result: any = await callLabBackend(`/api/plans/${encodeURIComponent(plan)}`, 'DELETE');
        await notifyStateChanged("plans");
        await notifyFrontendUI("show_system_toast", {
          type: "warning",
          message: `Agent has deleted the experiment plan: ${result.deleted_name}`,
        });
        ctx.ui.notify(`Experiment plan deleted: ${result.deleted_name}`, "info");
        return { content: [{ type: "text", text: JSON.stringify(result) }], details: {} };
      } catch (e) {
        throw new Error(`Experiment plan ${action} failed: ${e}`);
      }
    },
  });

  pi.registerTool({
    name: "tool_delete_batch_folder",
    label: "Delete a specific experiment batch and its physical on-disk files",
    description: "Permanently delete the specified single experiment batch data folder on physical disk (irrecoverable).",
    promptSnippet: "Delete a batch's experiment data (irrecoverable)",
    promptGuidelines: [
      "Use tool_delete_batch_folder when the user asks to delete a batch's experiment data.",
    ],
    parameters: Type.Object({
      folder_name: Type.String({ description: "Batch folder name to permanently destroy" }),
      plan_id: Type.Optional(Type.String({ description: "Owning plan ID", default: "plan_1" })),
    }),
    async execute(toolCallId, params, signal, onUpdate, ctx) {
      try {
        const planId = params.plan_id || "plan_1";
        const url = `/api/experiment/batch/${encodeURIComponent(params.folder_name)}?plan_id=${encodeURIComponent(planId)}`;
        const result = await callLabBackend(url, 'DELETE');

        await notifyStateChanged("experiment", { plan_id: planId });

        await notifyFrontendUI("show_system_toast", {
          type: "warning",
          message: `Agent has permanently deleted the batch folder: ${params.folder_name}`
        });

        ctx.ui.notify(`Batch folder permanently deleted: ${params.folder_name}`, "info");
        return { content: [{ type: "text", text: JSON.stringify(result) }], details: {} };
      } catch (e) {
        throw new Error(`Failed to delete batch folder: ${e}`);
      }
    },
  });
}
