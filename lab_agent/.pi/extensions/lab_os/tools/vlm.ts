import type { ExtensionAPI } from "@earendil-works/pi-coding-agent";
import { Type } from "typebox";
import { callLabBackend, notifyFrontendUI } from "../utils/api.js";

/** Lab OS VLM temperature-readout settings. */
export function registerVlmTools(pi: ExtensionAPI) {

  pi.registerTool({
    name: "tool_update_vlm_settings",
    label: "Configure VLM sampling parameters",
    description: "Update the sampling interval for VLM visual temperature measurement. Lab OS selects the temperature OCR model independently in VLM Model.",
    promptSnippet: "Configure VLM sampling interval",
    promptGuidelines: [
      "Use tool_update_vlm_settings when the user asks to change the VLM sampling interval.",
    ],
    parameters: Type.Object({
      sample_interval: Type.Optional(Type.Number({ description: "Data sampling interval in seconds (default 60 seconds)", default: 60 })),
    }),
    async execute(toolCallId, params, signal, onUpdate, ctx) {
      try {
        const payload = {
          sample_interval: params.sample_interval || 60,
        };

        const result = await callLabBackend('/api/experiment/settings/vlm', 'POST', payload);

        await notifyFrontendUI("show_system_toast", {
          type: "info",
          message: `VLM sampling parameters synced`
        });

        ctx.ui.notify(`VLM sampling interval updated successfully`, "info");
        return { content: [{ type: "text", text: JSON.stringify(result) }], details: {} };
      } catch (e) {
        throw new Error(`Failed to update VLM config: ${e}`);
      }
    },
  });
}
