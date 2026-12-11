
import type { ExtensionAPI } from "@earendil-works/pi-coding-agent";
import { Type } from "typebox";
import { AUTH_TOKEN, LAB_BACKEND_URL } from "../utils/api.js";
// The single UI-state definition (also read by the MCP server and the frontend).
import { UI_STATE_KEYS, checkUiValue, describeUiKeys } from "../../../../../shared/ui_state.mjs";

interface UiToolDetails {
  action: string;
  key: string;
  value: any;
  success: boolean;
  timestamp: number;
  error?: string;
}

export function registerUiTools(pi: ExtensionAPI) {
  pi.registerTool({
    name: "tool_control_ui",
    label: "UI state control",
    description: `Used to autonomously control the frontend UI's **pure interface state** (e.g. collapsing/expanding the video window, switching tabs, switching form options). Call this when the user requests a pure frontend UI change that does not require executing underlying physical hardware logic.`,
    promptSnippet: "Directly change the frontend pure interface state (collapse video window / switch tab / switch plan / form options)",
    promptGuidelines: [
      "Use tool_control_ui when the user asks for pure interface actions (collapse/expand video window, switch tabs, switch plan dropdown, change the laser device selection in the UI, etc.)",
      "Hardware/experiment actions (turn on camera, set power supply, turn on laser, start/stop experiment) must not use tool_control_ui; use the corresponding hardware tool instead.",
    ],
    parameters: Type.Object({
      key: Type.Union(UI_STATE_KEYS.map(key => Type.Literal(key)), {
        description: `Frontend UI variable: ${describeUiKeys()}`,
      }),
      value: Type.Any({
        description: "The target value to modify; can be boolean, string, number, array (e.g. selectedCamera uses an array ['cam1']), etc.",
      }),
    }),

    async execute(toolCallId, params, signal, onUpdate, ctx) {
      const { key, value } = params as { key: string; value: any };
      const invalid = checkUiValue(key, value);
      if (invalid) throw new Error(`[UI control refused] ${invalid}`);
      try {
        const response = await fetch(`${LAB_BACKEND_URL}/api/ui/broadcast`, {
          method: "POST",
          headers: { "Content-Type": "application/json", "X-Auth-Token": AUTH_TOKEN },
          body: JSON.stringify({
            action: "update_ui_state",
            payload: { key, value },
          }),
        });

        if (!response.ok) {
          throw new Error(`HTTP error status code: ${response.status}`);
        }

        const details: UiToolDetails = {
          action: "update_ui_state",
          key,
          value,
          success: true,
          timestamp: Date.now(),
        };

        return {
          content: [
            {
              type: "text",
              text: `[UI command acknowledged] Frontend interface state '${key}' updated to: ${JSON.stringify(value)}`,
            },
          ],
          details,
        };
      } catch (error: any) {
        throw new Error(`[UI control failed] Could not reach the backend broadcast endpoint: ${error.message}`);
      }
    },
  });
}
