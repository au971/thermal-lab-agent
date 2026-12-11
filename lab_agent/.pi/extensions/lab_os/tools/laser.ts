import type { ExtensionAPI } from "@earendil-works/pi-coding-agent";
import { Type } from "typebox";
import { callLabBackend, notifyFrontendUI, notifyStateChanged } from "../utils/api.js";

export function registerLaserTools(pi: ExtensionAPI) {

  pi.registerTool({
    name: "tool_read_laser_status",
    label: "Read laser status",
    description: "Read the status of both laser devices: the 808 nm small laser (connected, on/off) and the Fluence Jasper X0 (state, emission, shutter, power, repetition rate, AMOD, temperature, errors). Jasper emission on/off is controlled in the Fluence GUI.",
    promptSnippet: "Read 808 nm and Jasper X0 laser status",
    promptGuidelines: [
      "Use tool_read_laser_status when the user asks about either laser's status, power, repetition rate, shutter, or connection.",
      "Jasper emission on/off cannot be changed by the Lab Agent; tell the user to use the Fluence GUI.",
    ],
    parameters: Type.Object({}),
    async execute(toolCallId, params, signal, onUpdate, ctx) {
      try {
        const result = await callLabBackend('/api/lasers', 'GET');
        await notifyStateChanged("laser");

        const m = result.module || {};
        const j = result.jasper || {};
        ctx.ui.notify(
          `808 nm: ${m.connected ? 'connected' : 'not connected'}, ${m.is_on ? 'ON' : 'OFF'} | ` +
          `Jasper: ${j.state || 'UNKNOWN'}, emission ${j.emission_enabled ? 'ON' : 'OFF'}, ` +
          `shutter ${j.shutter || 'UNKNOWN'}, power ${j.power_output_w ?? '—'} W, ` +
          `rep ${j.rep_rate_hz ?? '—'} Hz, errors ${j.has_errors ? 'yes' : 'none'}`,
          "info"
        );
        return { content: [{ type: "text", text: JSON.stringify(result) }], details: {} };
      } catch (e) {
        throw new Error(`Failed to get laser status: ${e}`);
      }
    },
  });

  pi.registerTool({
    name: "tool_toggle_laser",
    label: "Toggle 808 nm laser on/off",
    description: "Turn the 808 nm small laser on or off. This tool does NOT control the Jasper X0; Jasper emission is controlled in the Fluence GUI.",
    promptSnippet: "Turn the 808 nm small laser on or off",
    promptGuidelines: [
      "Use tool_toggle_laser only when the user asks to turn the 808 nm small laser on or off.",
      "Never use this tool for the Jasper X0. Jasper emission on/off must be done in the Fluence GUI.",
    ],
    parameters: Type.Object({
      state: Type.Boolean({ description: "true turns the 808 nm laser on, false turns it off" }),
    }),
    async execute(toolCallId, params, signal, onUpdate, ctx) {
      try {
        const result = await callLabBackend(`/api/laser/toggle?state=${params.state}`, 'POST');
        await notifyStateChanged("laser");

        const actionText = params.state ? "on" : "off";
        await notifyFrontendUI("show_system_toast", {
          type: "success",
          message: `Agent has turned the 808 nm laser ${actionText}`
        });

        ctx.ui.notify(`808 nm laser has been turned ${actionText}`, "info");
        return { content: [{ type: "text", text: JSON.stringify(result) }], details: {} };
      } catch (e) {
        throw new Error(`808 nm laser toggle operation failed: ${e}`);
      }
    },
  });

  pi.registerTool({
    name: "tool_set_laser_shutter",
    label: "Open/close Jasper X0 shutter",
    description: "Open or close the Fluence Jasper X0 shutter. Opening emits 1030 nm laser if emission is enabled in the GUI, and requires confirm=true after the user confirms the beam path is safe. Closing is always safe.",
    promptSnippet: "Open or close the Jasper X0 shutter",
    promptGuidelines: [
      "Use tool_set_laser_shutter only for the Jasper X0 shutter.",
      "Before opening, explicitly ask the user to confirm the beam path is safe; only then call with confirm=true.",
      "Closing the shutter is a safety action and does not require confirmation.",
    ],
    parameters: Type.Object({
      state: Type.Union(
        [Type.Literal('open'), Type.Literal('close')],
        { description: "open or close the Jasper shutter" }
      ),
      confirm: Type.Optional(Type.Boolean({
        description: "Must be true for state=open after the user confirms the beam path is safe"
      })),
    }),
    async execute(toolCallId, params, signal, onUpdate, ctx) {
      if (params.state === 'open' && !params.confirm) {
        throw new Error("Opening the Jasper shutter requires confirm=true after the user confirms the beam path is safe.");
      }
      try {
        const result = await callLabBackend(
          `/api/lasers/jasper/shutter?state=${params.state}&confirm=${!!params.confirm}`,
          'POST'
        );
        await notifyStateChanged("laser");
        await notifyFrontendUI("show_system_toast", {
          type: params.state === 'open' ? "warning" : "info",
          message: `Agent ${params.state === 'open' ? 'opened' : 'closed'} the Jasper shutter`
        });
        ctx.ui.notify(`Jasper shutter ${params.state}`, "info");
        return { content: [{ type: "text", text: JSON.stringify(result) }], details: {} };
      } catch (e) {
        throw new Error(`Jasper shutter operation failed: ${e}`);
      }
    },
  });

  pi.registerTool({
    name: "tool_set_laser_power",
    label: "Set Jasper power setpoint",
    description: "Set the Jasper X0 1030 nm amplifier power setpoint (0-30 W). The shutter must be closed. The GUI's displayed output power may differ from this setpoint.",
    promptSnippet: "Set the Jasper X0 power setpoint in watts",
    promptGuidelines: [
      "Use tool_set_laser_power only when the user explicitly asks to set the Jasper laser power.",
      "The Jasper shutter must be closed before changing power; close it first if needed.",
      "Never exceed the configured maximum power (30 W).",
    ],
    parameters: Type.Object({
      power_w: Type.Number({ description: "Power setpoint in W, range 0-30" }),
    }),
    async execute(toolCallId, params, signal, onUpdate, ctx) {
      try {
        const result = await callLabBackend('/api/lasers/jasper/power', 'POST', {
          power_w: params.power_w
        });
        await notifyStateChanged("laser");
        await notifyFrontendUI("show_system_toast", {
          type: "success",
          message: `Agent set the Jasper power setpoint to ${params.power_w} W`
        });
        ctx.ui.notify(`Jasper power setpoint: ${params.power_w} W`, "info");
        return { content: [{ type: "text", text: JSON.stringify(result) }], details: {} };
      } catch (e) {
        throw new Error(`Jasper power setpoint change failed: ${e}`);
      }
    },
  });
}
