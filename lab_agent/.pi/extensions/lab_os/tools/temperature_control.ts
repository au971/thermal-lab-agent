import type { ExtensionAPI } from "@earendil-works/pi-coding-agent";
import { Type } from "typebox";
import { callLabBackend } from "../utils/api.js";

/** Thermal profile registry: list, promote/replace/discard, delete. */
export function registerTemperatureControlTools(pi: ExtensionAPI) {
  pi.registerTool({
    name: "tool_list_thermal_profiles",
    label: "List active thermal profiles",
    description: "List the active, valid thermal profiles (C, k, tau, R², cold resistance, trusted flag, source run, max achievable temperature). Invalid and superseded profiles are not listed.",
    promptSnippet: "List active thermal profiles for comparison",
    promptGuidelines: [
      "Use this before starting a temperature run and after a run before deciding whether to promote/replace a profile.",
      "Compare valid profiles by cold-resistance match, target feasibility k*(target-ambient) <= max_power_w, R², recent run outcomes, C/k consistency, and trusted flag. Do not choose only by newest or by a single metric.",
      "If no profile is clearly better, omit profile_name and let the fallback choose; do not invent a profile name.",
    ],
    parameters: Type.Object({}),
    async execute(toolCallId, params, signal, onUpdate, ctx) {
      try {
        const result = await callLabBackend('/api/temp-control/profiles', 'GET');
        return { content: [{ type: "text", text: JSON.stringify(result) }], details: {} };
      } catch (e) {
        throw new Error(`Failed to list thermal profiles: ${e}`);
      }
    },
  });

  pi.registerTool({
    name: "tool_update_thermal_profile",
    label: "Promote, replace, or discard a run profile",
    description:
      "Turn a completed run's profile_candidate into the active profile registry. The agent decides whether the candidate is better, replace an existing same-setup profile, keep a genuinely distinct variant, or discard it. The backend validates the fit and resistance; it does not impose a target tolerance.",
    promptSnippet: "Promote/replace/discard a thermal profile from a run",
    promptGuidelines: [
      "Call after a run when profile_candidate.fit_valid=true and you have compared it with tool_list_thermal_profiles and the run chart.",
      "Use replace when the candidate is a better fit for the same physical setup; it updates/replaces that active profile and deletes the old active entry.",
      "Use keep_variant only when the candidate describes a genuinely different setup/variant; provide a new descriptive name and reason.",
      "Use discard when the candidate is worse, inconsistent, or not worth keeping. Do not create a new candidate just because a run completed.",
      "A profile_candidate is inactive until this tool succeeds. Never report a profile as saved before the call returns successfully.",
    ],
    parameters: Type.Object({
      run_id: Type.String({ description: "Temperature-control run id from tool_runs (action='control_result')." }),
      action: Type.Union([Type.Literal("replace"), Type.Literal("keep_variant"), Type.Literal("discard")], { description: "replace an existing same-setup profile, keep a distinct variant, or discard." }),
      target_profile: Type.Optional(Type.String({ description: "Existing active profile to replace (required for replace)." })),
      new_name: Type.Optional(Type.String({ description: "New active profile name (required for keep_variant)." })),
      reason: Type.Optional(Type.String({ description: "Why this profile is better/worse and what evidence you used." })),
    }),
    async execute(toolCallId, params, signal, onUpdate, ctx) {
      try {
        const result = await callLabBackend('/api/temp-control/profiles/promote', 'POST', {
          run_id: params.run_id,
          action: params.action,
          target_profile: params.target_profile || undefined,
          new_name: params.new_name || undefined,
          reason: params.reason || undefined,
        });
        ctx.ui.notify(`Thermal profile ${params.action} completed`, "info");
        // Short answer with the next step; the full registry is in
        // tool_list_thermal_profiles. (A full dump each time let the agent
        // lose track and repeat the decision.)
        const reply = {
          status: result?.status,
          action: result?.action,
          run_id: params.run_id,
          profile: result?.profile?.name ?? null,
          active_profiles: Object.keys(result?.profiles || {}),
          next: `The profile decision for run ${params.run_id} is recorded; do not repeat it. Next: tool_runs(action='control_finalize', run_id='${params.run_id}').`,
        };
        return { content: [{ type: "text", text: JSON.stringify(reply) }], details: { result } };
      } catch (e) {
        throw new Error(`Failed to update thermal profile: ${e}`);
      }
    },
  });

  pi.registerTool({
    name: "tool_delete_thermal_profile",
    label: "Delete an active thermal profile",
    description:
      "Delete an active thermal profile that the agent has judged no longer valuable. Run history/summary retains the evidence; invalid profiles are pruned automatically and are not listed.",
    promptSnippet: "Delete a stale thermal profile",
    promptGuidelines: [
      "Use only after comparing active profiles and concluding the named profile has no ongoing value.",
      "Prefer replace when a new better profile exists; use delete for a stale duplicate or an unusable active profile.",
      "Do not delete a profile merely to make the list shorter; keep a genuinely useful alternative.",
    ],
    parameters: Type.Object({
      profile_name: Type.String({ description: "Exact active profile name from tool_list_thermal_profiles." }),
      reason: Type.Optional(Type.String({ description: "Why the profile is no longer valuable." })),
    }),
    async execute(toolCallId, params, signal, onUpdate, ctx) {
      try {
        const suffix = params.reason ? `?reason=${encodeURIComponent(params.reason)}` : "";
        const result = await callLabBackend(
          `/api/temp-control/profiles/${encodeURIComponent(params.profile_name)}${suffix}`,
          'DELETE'
        );
        ctx.ui.notify(`Thermal profile deleted: ${params.profile_name}`, "info");
        return { content: [{ type: "text", text: JSON.stringify(result) }], details: { result } };
      } catch (e) {
        throw new Error(`Failed to delete thermal profile: ${e}`);
      }
    },
  });

}
