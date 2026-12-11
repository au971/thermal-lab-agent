import type { ExtensionAPI } from "@earendil-works/pi-coding-agent";
import { Type } from "typebox";
import { callLabBackend, notifyStateChanged, AUTH_TOKEN, LAB_BACKEND_URL } from "../utils/api.js";

export function registerCameraTools(pi: ExtensionAPI) {

  pi.registerTool({
    name: "tool_toggle_camera",
    label: "Toggle camera matrix channel",
    description: "Turn the specified video stream channel (cam1~cam6) on or off.",
    promptSnippet: "Turn a camera video stream on or off",
    promptGuidelines: [
      "Use tool_toggle_camera when the user asks to turn cameras on/off or control video stream channels.",
    ],
    parameters: Type.Object({
      cam_id: Type.String({ description: "Camera ID; must be one of 'cam1'~'cam6'" }),
      run: Type.Boolean({ description: "true starts the camera and pulls the stream, false turns the stream off" }),
    }),
    async execute(toolCallId, params, signal, onUpdate, ctx) {
      try {
        const result = await callLabBackend(`/api/video/toggle?cam_id=${params.cam_id}&run=${params.run}`, 'GET');

        await notifyStateChanged("video");

        const actionText = params.run ? "on" : "off";
        ctx.ui.notify(`Instructed backend to turn ${actionText} video channel: ${params.cam_id}`, "info");

        return { content: [{ type: "text", text: JSON.stringify(result) }], details: {} };
      } catch (e) {
        throw new Error(`Camera operation failed: ${e}`);
      }
    },
  });

  pi.registerTool({
    name: "tool_capture_snapshot",
    label: "Capture a live lab snapshot",
    description: "Capture the live frame of the specified camera (or the 'all' panoramic matrix) and return the image to the large model for visual recognition and state diagnosis (e.g. analyzing thermal-imaging frames or device operating status).",
    promptSnippet: "Capture a live camera frame for visual analysis",
    promptGuidelines: [
      "Use tool_capture_snapshot when the user asks to view live frames, read thermal-imaging readings, or diagnose device status.",
    ],
    parameters: Type.Object({
      cam_id: Type.String({
        description: "Camera ID to capture (e.g. 'cam1') or 'all' for the full stitched matrix",
        default: "all"
      }),
      cols: Type.Optional(Type.Number({ description: "When cam_id is 'all', the number of columns for the matrix; defaults to 4" }))
    }),
    async execute(toolCallId, params, signal, onUpdate, ctx) {
      try {
        const cid = params.cam_id || "all";
        const cols = params.cols || 4;
        const url = `${LAB_BACKEND_URL}/api/video/frame?cam_id=${cid}&cols=${cols}`;

        const response = await fetch(url, { signal, headers: { 'X-Auth-Token': AUTH_TOKEN } });
        if (!response.ok) {
          throw new Error(`HTTP status error: ${response.status} - the target camera may be off or offline`);
        }

        const arrayBuffer = await response.arrayBuffer();
        const buffer = Buffer.from(arrayBuffer);
        const base64Image = buffer.toString('base64');

        ctx.ui.notify(`Live snapshot captured: ${cid}, sent to the visual analysis module`, "info");

        return {
          content: [
            { type: "text", text: `Successfully captured the live frame of target ${cid}. Please visually confirm and analyze based on the attached image data.` },
            { type: "image", mimeType: "image/jpeg", data: base64Image }
          ],
          details: {}
        };
      } catch (e) {
        throw new Error(`Snapshot capture failed: ${e}`);
      }
    },
  });

  pi.registerTool({
    name: "tool_probe_cameras",
    label: "Probe camera connection status",
    description: "Probe the physical connection status of the 6 cameras. Cameras that are already streaming are reported without opening them again; inactive cameras are opened, checked and released. Returns which cameras are connected.",
    promptSnippet: "Probe which cameras are physically connected",
    promptGuidelines: [
      "Use tool_probe_cameras when the user asks which cameras are online/connected.",
    ],
    parameters: Type.Object({}),
    async execute(toolCallId, params, signal, onUpdate, ctx) {
      try {
        const result = await callLabBackend('/api/video/probe', 'GET');
        const connected = result.connected || {};
        const online = Object.entries(connected).filter(([, v]) => v).map(([k]) => k);
        ctx.ui.notify(`Camera connection probed: ${online.length}/6 online`, "info");
        return { content: [{ type: "text", text: JSON.stringify({ connected, online }) }], details: {} };
      } catch (e) {
        throw new Error(`Camera probe failed: ${e}`);
      }
    },
  });
}
