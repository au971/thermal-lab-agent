import type { ExtensionAPI } from "@earendil-works/pi-coding-agent";
import { Type } from "typebox";
import { callLabBackend } from "../utils/api.js";

/**
 * Instrument research, profiles and driver commissioning.
 *
 * A profile is the single record for a device. Verification makes its knowledge
 * trustworthy but never actuates; the driver block must then pass an armed
 * hardware-in-the-loop validation and human approval. Generated code is never
 * executed as a driver.
 */

const SourceSchema = Type.Object({
  type: Type.Union([
    Type.Literal("idn"), Type.Literal("datasheet"), Type.Literal("manual"),
    Type.Literal("vendor_doc"), Type.Literal("web"), Type.Literal("user"),
    Type.Literal("catalog"), Type.Literal("agent_inference"),
  ], { description: "Source type; user_note is not valid, use user" }),
  value: Type.String({ description: "URL, IDN reply, catalog evidence or user note" }),
  retrieved_at: Type.Optional(Type.String()),
  note: Type.Optional(Type.String()),
}, { additionalProperties: false });

const CommandSchema = Type.Object({
  name: Type.String(),
  request: Type.String({ description: "One command; use {value} for a setpoint" }),
  read_only: Type.Boolean(),
  capability: Type.Optional(Type.String()),
  expected_response: Type.Optional(Type.String({ description: "Regex, or omit for write-only commands" })),
  value_bounds: Type.Optional(Type.Object({
    min: Type.Number(),
    max: Type.Number(),
    limit_key: Type.Optional(Type.String()),
    unit: Type.Optional(Type.String()),
  }, { additionalProperties: true })),
  optional: Type.Optional(Type.Boolean()),
  notes: Type.Optional(Type.String()),
}, { additionalProperties: false });

const ProfileSchema = Type.Object({
  profile_id: Type.Optional(Type.String()),
  vendor: Type.String(),
  model: Type.String(),
  kind: Type.String({ description: "e.g. power_supply, camera, laser, oven" }),
  display_name: Type.Optional(Type.String()),
  transport: Type.Optional(Type.Any()),
  protocol: Type.Optional(Type.Any()),
  commands: Type.Optional(Type.Array(CommandSchema)),
  capabilities: Type.Optional(Type.Array(Type.Any())),
  limits: Type.Optional(Type.Any()),
  safety: Type.Optional(Type.Any()),
  sources: Type.Array(SourceSchema, { minItems: 1, description: "at least one IDN reply, document URL or user note" }),
  confidence: Type.Optional(Type.Union([Type.Literal("low"), Type.Literal("medium"), Type.Literal("high")])),
  unknowns: Type.Optional(Type.Array(Type.String())),
  driver: Type.Optional(Type.Any()),
}, { additionalProperties: false });

function profileSummary(profile: any) {
  const transport = profile.transport || {};
  return [
    `${profile.profile_id} ${profile.vendor} ${profile.model} (${profile.kind})`,
    `Status: ${profile.status} · confidence ${profile.confidence} · actuation_allowed=${profile.actuation_allowed}`,
    `Transport: ${transport.type || "unknown"} ${transport.address_hint || ""}`.trim(),
    `Commands: ${(profile.commands || []).length}; capabilities: ${(profile.capabilities || []).map((c: any) => c.name).join(", ") || "none"}`,
    `Driver: ${profile.driver?.status || "not prepared"}; execution_allowed=${profile.driver?.execution_allowed === true}`,
    `Sources: ${(profile.sources || []).map((s: any) => s.type).join(", ")}`,
  ].join("\n");
}

export function registerInstrumentTools(pi: ExtensionAPI) {
  pi.registerTool({
    name: "tool_instrument_research",
    label: "Research an instrument (read-only)",
    description:
      "Research an unknown instrument without touching it. With url, fetch a public datasheet/manual as text (HTTP/HTTPS only, public hosts, size/time limited). Without url, search the web if LAB_OS_WEB_RESEARCH=1. Use the returned evidence to propose an InstrumentProfile; snippets are leads, not verified commands.",
    promptSnippet: "Research an unknown instrument from a datasheet or web search",
    promptGuidelines: [
      "Never guess a command set from a model name; fetch the vendor document or ask the user for it.",
      "Web search may be disabled; if so, ask the user for a datasheet URL or paste the relevant text.",
      "Research proves nothing about actuation. Record limits and unknowns honestly and set confidence low unless a strong source exists.",
    ],
    parameters: Type.Object({
      query: Type.Optional(Type.String({ description: "Search query, e.g. 'Acme PSU-100 SCPI manual'" })),
      url: Type.Optional(Type.String({ description: "Public datasheet/manual URL to fetch as text" })),
      limit: Type.Optional(Type.Integer({ minimum: 1, maximum: 8 })),
    }),
    async execute(_id, params) {
      if (!params.query && !params.url) throw new Error("Provide either query or url");
      try {
        if (params.url) {
          return {
            content: [{ type: "text", text: JSON.stringify(await callLabBackend("/api/instruments/research/fetch", "POST", { url: params.url }, 30000)) }],
            details: { url: params.url },
          };
        }
        const result: any = await callLabBackend("/api/instruments/research/search", "POST", {
          query: params.query, limit: params.limit ?? 5,
        }, 30000);
        return { content: [{ type: "text", text: JSON.stringify(result) }], details: { results: result.results } };
      } catch (e) {
        throw new Error(`Instrument research failed: ${e}`);
      }
    },
  });

  pi.registerTool({
    name: "tool_instrument_profile",
    label: "Read or write an instrument profile",
    description:
      "The single profile entry point. action=list (optionally by status), action=get (profile_id), or action=upsert (profile: transport, commands, capabilities, limits, safety, sources). A profile is knowledge until HIL passes; a passing armed HIL auto-approves and enables bounded control.",
    promptSnippet: "List, read or upsert the canonical instrument profile",
    promptGuidelines: [
      "Use source types honestly: idn, datasheet, manual, vendor_doc, web, user, catalog, agent_inference.",
      "Record what is unknown instead of filling gaps with plausible commands.",
      "Mark write commands read_only:false and give each one value_bounds; set safety.all_off_command. Actuators also need read_output/read_output_state.",
      "Probe setpoint commands end-to-end before writing the profile: write, then read the setpoint/measurement back. Do not trust a silent write or OUTP?=ON alone.",
      "Write-only SCPI commands usually have no reply; omit expected_response for them. Do not invent an 'OK' pattern.",
      "After upsert, run tool_validate_instrument_hil directly; inspect trial vs measured evidence.",
    ],
    parameters: Type.Object({
      action: Type.Union([Type.Literal("list"), Type.Literal("get"), Type.Literal("upsert")]),
      profile_id: Type.Optional(Type.String()),
      status: Type.Optional(Type.String()),
      profile: Type.Optional(ProfileSchema),
    }),
    async execute(_id, params) {
      try {
        if (params.action === "upsert") {
          if (!params.profile) throw new Error("upsert requires profile");
          const profile: any = await callLabBackend("/api/instruments/profiles", "POST", { profile: params.profile });
          return { content: [{ type: "text", text: profileSummary(profile) }], details: { profile_id: profile.profile_id, status: profile.status } };
        }
        if (params.action === "get") {
          if (!params.profile_id) throw new Error("get requires profile_id");
          const data: any = await callLabBackend(`/api/instruments/profiles/${encodeURIComponent(params.profile_id)}`);
          return { content: [{ type: "text", text: JSON.stringify(data) }], details: { profile_id: params.profile_id } };
        }
        const data: any = await callLabBackend(`/api/instruments/profiles${params.status ? "?status=" + encodeURIComponent(params.status) : ""}`);
        return { content: [{ type: "text", text: JSON.stringify(data) }], details: { count: data.count } };
      } catch (e) {
        throw new Error(`Instrument profile ${params.action} failed: ${e}`);
      }
    },
  });

  pi.registerTool({
    name: "tool_run_script",
    label: "Run an agent Python script (sandboxed)",
    description:
      "Run one Python script from agent_workspace/scripts with the project venv (pandas/matplotlib/pyvisa/pyserial available). Use it for instrument protocol probes, data analysis and plots, or file packaging. The script runs with a Python audit hook that blocks writes outside agent_workspace, network access and subprocesses. The operator must confirm every run.",
    promptSnippet: "Run an agent-authored Python script (probes, analysis, plots, packaging)",
    promptGuidelines: [
      "Write the script first under agent_workspace/scripts/ using the write tool; keep it standalone and print a small JSON/transcript.",
      "Probe scripts: use pyserial/pyvisa directly. Do not import the project's source modules or read config/auth-token files. If a probe enables an output, send the device's off command in a finally block.",
      "Analysis/plot scripts run with cwd=agent_workspace/scripts, so pass absolute CSV/PNG paths; write outputs under agent_workspace/exports.",
      "Show the script path and intended commands to the user before asking for the run confirmation.",
      "Instrument probe results are evidence, not approval: record the working commands and then propose a declarative driver.",
    ],
    parameters: Type.Object({
      path: Type.String({ description: "Path relative to agent_workspace/scripts, e.g. mp711057_probe.py" }),
      args: Type.Optional(Type.Array(Type.String(), { maxItems: 20 })),
      timeout_sec: Type.Optional(Type.Integer({ minimum: 1, maximum: 300 })),
      note: Type.Optional(Type.String()),
      devices: Type.Optional(Type.Array(Type.String(), {
        maxItems: 10,
        description: "Lab OS devices the script drives, leased for the run so nothing else controls them, e.g. [\"dc:CH1\"], [\"laser:808\"], [\"cam2\"]. Omit for analysis scripts.",
      })),
    }),
    async execute(_id, params, signal, _onUpdate, ctx) {
      const summary = [
        `Run agent script: ${params.path}`,
        params.args?.length ? `Arguments: ${params.args.join(" ")}` : "No arguments",
        params.devices?.length ? `Leased devices: ${params.devices.join(", ")}` : "No device lease",
        `Timeout: ${params.timeout_sec ?? 60}s`,
        "Writes outside agent_workspace and credential-file reads are blocked; network access and subprocesses are allowed.",
      ].join("\n");
      const ok = await ctx.ui.confirm("Run agent script", summary, { signal });
      if (!ok) {
        return { content: [{ type: "text", text: "Script run was cancelled." }], details: { ran: false } };
      }
      try {
        const result: any = await callLabBackend("/api/instruments/scripts/run", "POST", {
          path: params.path,
          args: params.args ?? [],
          timeout_sec: params.timeout_sec ?? 60,
          confirm: true,
          operator: "agent-ui",
          note: params.note ?? "",
          devices: params.devices ?? [],
          // Files the run creates are deleted with this chat session.
          session_id: ctx.sessionManager?.getSessionId?.() || "",
        }, ((params.timeout_sec ?? 60) + 20) * 1000);
        return { content: [{ type: "text", text: JSON.stringify(result) }], details: { run_id: result.run_id, ok: result.ok } };
      } catch (e) {
        throw new Error(`Script failed: ${e}`);
      }
    },
  });

  pi.registerTool({
    name: "tool_validate_instrument_hil",
    label: "Validate an instrument driver on real hardware (human-armed)",
    description:
      "Commission the profile's driver commands against the real instrument: read-only commands, setpoint writes with output OFF, a brief output-on cycle at a small safe value for power supplies, then all-off. Requires the operator to arm the run. The all-off command is sent even when a phase fails. A pass auto-approves the driver and enables bounded manual control.",
    promptSnippet: "Run the armed hardware validation for a verified instrument profile",
    promptGuidelines: [
      "Show the profile, transport, trial voltage/current, output-on step and all-off command before asking for confirmation.",
      "Never claim a driver works until the HIL result has passed=true and the expected output cycle is validated.",
      "Compare trial with measured voltage/current. If measured does not match, the setpoint command did not take effect; fix the command and rerun.",
      "If HIL fails, use diagnosis/failures/checks to correct the profile commands and rerun HIL.",
      "Do not bypass HIL; a passing armed validation is the only path to enabling control.",
    ],
    parameters: Type.Object({
      profile_id: Type.String(),
      voltage: Type.Optional(Type.Number({ description: "Optional trial voltage; must be inside the profile bounds" })),
      current: Type.Optional(Type.Number({ description: "Optional trial current; must be inside the profile bounds" })),
      note: Type.Optional(Type.String()),
    }),
    async execute(_id, params, signal, _onUpdate, ctx) {
      try {
        const plan: any = await callLabBackend(
          `/api/instruments/profiles/${encodeURIComponent(params.profile_id)}/hil/plan`,
        );
        const trial = plan.trial || {};
        const lines = [
          `Hardware validation for ${params.profile_id}`,
          `Transport: ${plan.transport?.type || ""} ${plan.transport?.address_hint || ""}`.trim(),
          plan.requires_writes
            ? `Trial setpoints: ${trial.voltage ?? "—"} V / ${trial.current ?? "—"} A`
            : "Read-only commands only; no write is armed.",
          plan.requires_output_cycle
            ? "The output will be enabled briefly at the trial setpoints, then all-off."
            : "Writes, if any, are sent with the output expected OFF.",
          `All-off: ${plan.all_off_command || "none"}`,
          "All-off is sent again even if a phase fails.",
        ];
        const ok = await ctx.ui.confirm("Validate instrument on hardware", lines.join("\n"), { signal });
        if (!ok) {
          return { content: [{ type: "text", text: "Hardware validation was cancelled." }], details: { ran: false } };
        }
        const result: any = await callLabBackend(
          `/api/instruments/profiles/${encodeURIComponent(params.profile_id)}/hil`, "POST",
          {
            confirm: true,
            allow_writes: plan.requires_writes === true,
            allow_output_on: plan.requires_output_cycle === true,
            voltage: params.voltage ?? null,
            current: params.current ?? null,
            operator: "agent-ui",
            note: params.note ?? "",
          }, 60000,
        );
        const driver = result.driver || {};
        const hil = driver.hil || {};
        return {
          content: [{ type: "text", text: JSON.stringify({
            profile_id: result.profile_id,
            driver_status: driver.status,
            passed: hil.passed,
            failures: hil.failures,
            diagnosis: hil.diagnosis,
            trial: hil.trial,
            measured: hil.measured,
            checks: hil.checks,
            output_cycle_validated: hil.output_cycle_validated,
            off_state_verified: hil.off_state_verified,
            hardware_contacts: hil.hardware_contacts,
          }) }],
          details: { profile_id: result.profile_id, passed: hil.passed },
        };
      } catch (e) {
        throw new Error(`Hardware validation failed: ${e}`);
      }
    },
  });


}
