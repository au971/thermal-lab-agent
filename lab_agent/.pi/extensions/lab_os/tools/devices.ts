import type { ExtensionAPI } from "@earendil-works/pi-coding-agent";
import { Type } from "typebox";
import { callLabBackend } from "../utils/api.js";

export function registerDeviceTools(pi: ExtensionAPI) {
  pi.registerTool({
    name: "tool_list_devices",
    label: "List lab devices and capabilities",
    description:
      "List the normalized device registry: device id, kind, adapter, capabilities with units/ranges, constraints, current state and health. Use this to discover what hardware exists and what actions it supports; it does not change any device.",
    promptSnippet: "Discover lab devices and their capabilities",
    promptGuidelines: [
      "Use this before proposing an experiment that needs a device you have not used in this session.",
      "Bind plans to capability names (set_output, read_temperature, set_shutter, ...), not to device model names.",
      "This tool is read-only; actuator commands still go through the dedicated tools and approvals.",
    ],
    parameters: Type.Object({
      kind: Type.Optional(Type.String({ description: "Optional device kind filter, e.g. power_supply, camera, laser" })),
      capability: Type.Optional(Type.String({ description: "Optional capability filter, e.g. set_output, set_shutter" })),
      include_state: Type.Optional(Type.Boolean({ description: "Include current state/health, default true", default: true })),
    }),
    async execute(_id, params) {
      try {
        const result: any = await callLabBackend('/api/devices?include_state=' + (params.include_state === false ? 'false' : 'true'));
        let devices = Array.isArray(result?.devices) ? result.devices : [];
        if (params.kind) devices = devices.filter((d: any) => d.kind === params.kind);
        if (params.capability) {
          devices = devices.filter((d: any) =>
            (d.capabilities || []).some((c: any) => c.name === params.capability));
        }
        return { content: [{ type: "text", text: JSON.stringify({ devices }) }], details: { devices } };
      } catch (e) {
        throw new Error(`Failed to list devices: ${e}`);
      }
    },
  });

  pi.registerTool({
    name: "tool_scan_device_catalog",
    label: "Scan attached instruments (read-only)",
    description:
      "Enumerate attached serial/VISA instruments, including ones with no driver yet. Optionally sends the read-only *IDN? identity query. Unknown instruments stay 'unknown' with their raw identity and suggested roles; this never changes output or configuration.",
    promptSnippet: "Discover attached instruments, including unknown ones",
    promptGuidelines: [
      "Use this when a device is attached but does not appear in the device registry.",
      "Probe=true opens each port and sends only *IDN?; ask the user before probing while another process may own the port.",
      "An unknown entry is evidence for driver work, not permission to control the device.",
    ],
    parameters: Type.Object({
      probe: Type.Optional(Type.Boolean({
        description: "Send the read-only *IDN? query (default false; opens each port)",
        default: false,
      })),
      visa: Type.Optional(Type.Boolean({ description: "Include VISA resources, default true", default: true })),
    }),
    async execute(_id, params) {
      const query = new URLSearchParams();
      query.set("probe", params.probe ? "true" : "false");
      query.set("visa", params.visa === false ? "false" : "true");
      try {
        const catalog: any = await callLabBackend(`/api/devices/catalog?${query}`);
        return {
          content: [{ type: "text", text: JSON.stringify(catalog) }],
          details: { summary: catalog?.summary, entries: catalog?.entries },
        };
      } catch (e) {
        throw new Error(`Failed to scan devices: ${e}`);
      }
    },
  });
}

export function registerProtocolTools(pi: ExtensionAPI) {
  pi.registerTool({
    name: "tool_apply_device_command",
    label: "Apply one approved instrument command",
    description:
      "Apply one declared command on an approved driver/OPC UA/SiLA device. The device must expose execution_allowed=true; the backend enforces the approved value bounds and expected response. This always asks the user for explicit confirmation and never retries or chains commands.",
    promptSnippet: "Apply one approved, bounded instrument command",
    promptGuidelines: [
      "Only use this after tool_list_devices shows execution_allowed=true and the exact write command in write_commands.",
      "Never invent a command or widen a value range; the backend rejects both.",
      "For a safe stop, use tool_stop_device; it sends the declared all-off/stop command.",
      "Do not use this for the PSU, laser or camera; those have dedicated safety tools.",
    ],
    parameters: Type.Object({
      device_id: Type.String({ description: "driver:<profile_id>, profile:<profile_id> (OPC UA/SiLA), etc." }),
      command: Type.String({ description: "Declared command name, e.g. write_setpoint or set_voltage" }),
      value: Type.Optional(Type.Number({ description: "Numeric value for commands with {value}" })),
      note: Type.Optional(Type.String({ description: "Optional operator note recorded in the result" })),
    }),
    async execute(_id, params, signal, _onUpdate, ctx) {
      const summary = [
        `Device: ${params.device_id}`,
        `Command: ${params.command}`,
        params.value === undefined ? null : `Value: ${params.value}`,
        params.note ? `Note: ${params.note}` : null,
      ].filter(Boolean).join("\n");
      const approved = await ctx.ui.confirm(
        "Apply instrument command",
        `${summary}\n\nThis writes to the instrument and requires an explicit confirmation.`,
        { signal },
      );
      if (!approved) {
        return { content: [{ type: "text", text: "Instrument command cancelled; nothing was written." }], details: { cancelled: true } };
      }
      try {
        const result: any = await callLabBackend(
          `/api/devices/${encodeURIComponent(params.device_id)}/apply`, "POST", {
            command: params.command,
            value: params.value,
            confirm: true,
            note: params.note || "",
          });
        return { content: [{ type: "text", text: JSON.stringify(result) }], details: { device_id: params.device_id, command: params.command } };
      } catch (e) {
        throw new Error(`Instrument command failed: ${e}`);
      }
    },
  });

  pi.registerTool({
    name: "tool_stop_device",
    label: "Safe-stop an approved actuator",
    description:
      "Send the approved driver's declared all-off/stop command. Use it when an instrument must be de-energized or returned to its safe state; it does not guess a command.",
    promptSnippet: "Safe-stop an approved instrument",
    promptGuidelines: [
      "Use immediately when an approved instrument is in an unsafe or unknown state.",
      "If the result is error/noop, report it; do not invent an alternate command.",
    ],
    parameters: Type.Object({
      device_id: Type.String({ description: "Approved device id" }),
    }),
    async execute(_id, params) {
      try {
        const result: any = await callLabBackend(
          `/api/devices/${encodeURIComponent(params.device_id)}/stop`, "POST");
        return { content: [{ type: "text", text: JSON.stringify(result) }], details: { device_id: params.device_id } };
      } catch (e) {
        throw new Error(`Device stop failed: ${e}`);
      }
    },
  });


}
