import type { ExtensionAPI } from "@earendil-works/pi-coding-agent";
import { Type } from "typebox";
import { callLabBackend, notifyFrontendUI, notifyStateChanged } from "../utils/api.js";

export function registerPowerTools(pi: ExtensionAPI) {
  pi.registerTool({
    name: "tool_read_power_status",
    label: "Read power supply status",
    description: "Get the current actual output voltage (V), current (A), and on/off readback value for the specified channel (e.g. 'CH1', 'CH2') of the programmable power supply.",
    promptSnippet: "Read voltage/current/on-off status of a power supply channel",
    promptGuidelines: [
      "Use tool_read_power_status when the user asks about the power supply's current voltage/current/on-off status, or asks to read the power supply readback values.",
    ],
    parameters: Type.Object({
      channel: Type.String({ description: "Power supply channel; 'CH1' or 'CH2' for SPD3303C. Ignored by MP711057 (single channel)." }),
    }),
    async execute(toolCallId, params, signal, onUpdate, ctx) {
      try {
        const result = await callLabBackend(`/api/power/status/${params.channel}`);

        await notifyStateChanged("power", { channel: params.channel });

        ctx.ui.notify(`Channel ${params.channel} status: ${result.voltage}V, ${result.current}A, on/off: ${result.is_on ? 'ON' : 'OFF'}`, "info");
        return { content: [{ type: "text", text: JSON.stringify(result) }], details: {} };
      } catch (e) {
        throw new Error(`Failed to read power supply status: ${e}`);
      }
    },
  });

  pi.registerTool({
    name: "tool_write_power_params",
    label: "Set power supply parameters and on/off",
    description: "Modify and write the voltage (V), current (A), and output on/off state (is_on) for the specified channel of the programmable power supply.",
    promptSnippet: "Set voltage/current of a power supply channel and toggle output",
    promptGuidelines: [
      "Use tool_write_power_params when the user asks to set power supply voltage/current, or turn the power supply output on or off.",
    ],
    parameters: Type.Object({
      channel: Type.String({ description: "Power supply channel; 'CH1' or 'CH2' for SPD3303C. Ignored by MP711057 (single channel)." }),
      voltage: Type.Number({ description: "Target voltage (V)" }),
      current: Type.Number({ description: "Target current (A)" }),
      is_on: Type.Boolean({ description: "Whether to enable output (true = on, false = off)" }),
    }),
    async execute(toolCallId, params, signal, onUpdate, ctx) {
      try {
        const result = await callLabBackend('/api/power/write', 'POST', params);

        await notifyStateChanged("power", { channel: params.channel });

        await notifyFrontendUI("show_system_toast", {
          type: "success",
          message: `Agent has set ${params.channel} to ${params.voltage}V / ${params.current}A (${params.is_on ? 'ON' : 'OFF'})`
        });

        ctx.ui.notify(`Power supply command issued: ${params.channel} -> ${params.voltage}V, ${params.current}A`, "info");
        return { content: [{ type: "text", text: JSON.stringify(result) }], details: {} };
      } catch (e) {
        throw new Error(`Failed to write power supply command: ${e}`);
      }
    },
  });

  pi.registerTool({
    name: "tool_select_power_device",
    label: "Select DC power device",
    description: "Select the active DC power supply from the bound devices returned by tool_dc_binding(action=list).",
    promptSnippet: "Select the active DC power supply",
    promptGuidelines: [
      "Use tool_select_power_device when the user asks to switch the active DC supply.",
      "Use the device id returned by tool_dc_binding(action=list); never invent a device id.",
      "Before switching, check output state with tool_dc_binding(action=list) or tool_read_power_status; if the old device is ON, turn it off first unless the user says otherwise.",
    ],
    parameters: Type.Object({
      device_id: Type.String({ description: "Bound DC device id from tool_dc_binding(action=list)" }),
    }),
    async execute(toolCallId, params, signal, onUpdate, ctx) {
      try {
        const result = await callLabBackend('/api/power/device', 'POST', { device_id: params.device_id });
        await notifyStateChanged("power", { channel: "CH1" });
        return { content: [{ type: "text", text: JSON.stringify(result) }], details: {} };
      } catch (e) {
        throw new Error(`Failed to select DC device: ${e}`);
      }
    },
  });

  pi.registerTool({
    name: "tool_read_power_info",
    label: "Read DC device info",
    description: "Read the active DC supply identification, firmware, SCPI version and error word.",
    promptSnippet: "Read DC device identification and error word",
    promptGuidelines: [
      "Use tool_read_power_info when the user asks for the DC supply model, serial number, firmware or error status.",
    ],
    parameters: Type.Object({}),
    async execute(toolCallId, params, signal, onUpdate, ctx) {
      try {
        const result = await callLabBackend('/api/power/info');
        return { content: [{ type: "text", text: JSON.stringify(result) }], details: {} };
      } catch (e) {
        throw new Error(`Failed to read DC device info: ${e}`);
      }
    },
  });

  pi.registerTool({
    name: "tool_dc_binding",
    label: "List, add or remove a DC device binding",
    description:
      "The single DC binding entry point. action=list shows configured bindings and addable candidates; action=add (candidate_id) asks for confirmation and binds a ready candidate; action=remove (binding_id) asks for confirmation and removes a binding. A driver candidate is only ready after its armed HIL passed and approval was recorded, and the binding is then control-eligible like a built-in supply.",
    promptSnippet: "Manage the DC device binding list",
    promptGuidelines: [
      "Call action=list first and show the candidate/binding nameplate, channels and control eligibility.",
      "Only add candidates with ready=true. Never force an unverified profile into the DC list.",
      "Do not remove the active device; ask the user to select another supply first.",
      "UI confirmation is the human gate; do not claim success if it is cancelled.",
    ],
    parameters: Type.Object({
      action: Type.Union([Type.Literal("list"), Type.Literal("add"), Type.Literal("remove")]),
      candidate_id: Type.Optional(Type.String()),
      binding_id: Type.Optional(Type.String()),
    }),
    async execute(_id, params, signal, _onUpdate, ctx) {
      try {
        const data: any = await callLabBackend('/api/power/bindings');
        if (params.action === 'list') {
          return { content: [{ type: 'text', text: JSON.stringify(data) }], details: {} };
        }
        if (params.action === 'add') {
          if (!params.candidate_id) throw new Error('add requires candidate_id');
          const candidate = (data.available || []).find(
            (item: any) => item.candidate_id === params.candidate_id,
          );
          if (!candidate) throw new Error(`Unknown candidate: ${params.candidate_id}`);
          if (!candidate.ready || !candidate.suggested_binding) {
            throw new Error(candidate.reason || 'Candidate is not ready to add');
          }
          const binding = candidate.suggested_binding;
          const summary = [
            `Device: ${candidate.display_name || binding.display_name}`,
            `Nameplate: ${binding.nameplate?.text || '—'}`,
            `Channels: ${(binding.channels || []).map((channel: any) => `${channel.id} ${channel.max_voltage_v}V/${channel.max_current_a}A`).join(', ')}`,
            `Runtime: ${binding.runtime?.type}${binding.runtime?.adapter ? ' · ' + binding.runtime.adapter : ''}`,
            `Control loop: ${binding.control_eligible ? 'eligible' : 'not eligible'}`,
          ].join('\n');
          const ok = await ctx.ui.confirm('Add DC device', summary, { signal });
          if (!ok) {
            return { content: [{ type: 'text', text: 'Add cancelled; the DC device list is unchanged.' }], details: {} };
          }
          const result: any = await callLabBackend('/api/power/bindings', 'POST', binding);
          await notifyStateChanged('power', { channel: binding.channels?.[0]?.id || 'CH1' });
          return { content: [{ type: 'text', text: JSON.stringify(result) }], details: { binding: result.binding } };
        }
        if (!params.binding_id) throw new Error('remove requires binding_id');
        const binding = (data.bindings || []).find(
          (item: any) => item.binding_id === params.binding_id,
        );
        if (!binding) throw new Error(`Unknown binding: ${params.binding_id}`);
        const ok = await ctx.ui.confirm(
          'Remove DC device',
          `Remove ${binding.name} (${binding.nameplate?.text || '—'}) from the DC device list?\n`
            + 'The instrument profile and driver state are kept.',
          { signal },
        );
        if (!ok) {
          return { content: [{ type: 'text', text: 'Remove cancelled; the DC device list is unchanged.' }], details: {} };
        }
        const result = await callLabBackend(
          `/api/power/bindings/${encodeURIComponent(params.binding_id)}`, 'DELETE');
        await notifyStateChanged('power', { channel: 'CH1' });
        return { content: [{ type: 'text', text: JSON.stringify(result) }], details: {} };
      } catch (e) {
        throw new Error(`DC binding ${params.action} failed: ${e}`);
      }
    },
  });

}
