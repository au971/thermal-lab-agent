import type { ExtensionAPI } from "@earendil-works/pi-coding-agent";
import { Type } from "typebox";
import { callLabBackend } from "../utils/api.js";

/**
 * Observation-plane health: camera frame age, VLM readout/provider state,
 * monitor session, and chart continuity. Read-only; no hardware commands.
 */
export function registerObservationTools(pi: ExtensionAPI) {
  pi.registerTool({
    name: "tool_get_observation_health",
    label: "Read observation/measurement health",
    description:
      "Read the unified observation health for a camera or run: camera stream/frameage, VLM provider/readout/error, monitor session and chart sample continuity. Use before starting a run or when a temperature reading looks wrong.",
    promptSnippet: "Check whether camera, VLM and chart are healthy",
    promptGuidelines: [
      "Call this before a run when the user is unsure the camera or VLM readout is available.",
      "overall=blocked means the harness must not start a temperature run; degraded means it may run but the observation is not ideal.",
      "This tool is read-only and never starts a monitor, camera stream or experiment.",
    ],
    parameters: Type.Object({
      cam_id: Type.Optional(Type.String({ description: "Camera to inspect, default cam2" })),
      run_id: Type.Optional(Type.String({ description: "Optional run/batch to inspect chart continuity" })),
    }),
    async execute(_id, params) {
      const query = new URLSearchParams();
      if (params.cam_id) query.set("cam_id", params.cam_id);
      if (params.run_id) query.set("run_id", params.run_id);
      try {
        const health: any = await callLabBackend(`/api/observation/health?${query}`);
        return {
          content: [{ type: "text", text: JSON.stringify(health) }],
          details: { overall: health.overall, reasons: health.reasons },
        };
      } catch (e) {
        throw new Error(`Failed to read observation health: ${e}`);
      }
    },
  });
}
