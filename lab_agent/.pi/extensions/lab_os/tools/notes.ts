import type { ExtensionAPI } from "@earendil-works/pi-coding-agent";
import { Type } from "typebox";
import { callLabBackend } from "../utils/api.js";

/**
 * The lab notebook: hypotheses, expectations, observations, conclusions and
 * failure reasons, linked to runs and campaigns (backend /api/notes).
 */
export function registerNoteTools(pi: ExtensionAPI) {
  pi.registerTool({
    name: "tool_notes",
    label: "Search, add or read lab notebook entries",
    description:
      "Lab notebook. action=search finds notes (newest first) by q (words in any text field), tags (all must match), since/until (ISO date or date-time), run_id, campaign_id; action=add records hypothesis, expected, observed, conclusion, failure_reason, confidence (0-1), tags, linked run_id/campaign_id; action=get reads one note by note_id. Protocol runs that call lab.science()/lab.decide() are saved as notes automatically when they end.",
    promptSnippet: "Search, add or read lab notebook entries",
    promptGuidelines: [
      "Before designing an experiment, search the notebook for earlier attempts on the same sample, target or question.",
      "After a run teaches something (a failure cause, a limit, a calibration), add a note linked to its run_id.",
    ],
    parameters: Type.Object({
      action: Type.Union([Type.Literal("search"), Type.Literal("add"), Type.Literal("get")]),
      q: Type.Optional(Type.String({ description: "search: words to match" })),
      tags: Type.Optional(Type.Array(Type.String(), { description: "search: required tags; add: tags" })),
      since: Type.Optional(Type.String({ description: "search: ISO date/time lower bound" })),
      until: Type.Optional(Type.String({ description: "search: ISO date/time upper bound" })),
      limit: Type.Optional(Type.Number({ description: "search: max notes (default 20)" })),
      note_id: Type.Optional(Type.Number({ description: "get: note id" })),
      title: Type.Optional(Type.String()),
      hypothesis: Type.Optional(Type.String()),
      expected: Type.Optional(Type.String()),
      observed: Type.Optional(Type.String()),
      conclusion: Type.Optional(Type.String()),
      failure_reason: Type.Optional(Type.String()),
      confidence: Type.Optional(Type.Number({ description: "add: 0-1" })),
      run_id: Type.Optional(Type.String({ description: "search filter or add link" })),
      campaign_id: Type.Optional(Type.String({ description: "search filter or add link" })),
    }),
    async execute(_toolCallId, params, _signal, _onUpdate, ctx) {
      const action = params.action;
      if (action === "search") {
        const query = new URLSearchParams();
        for (const key of ["q", "since", "until", "run_id", "campaign_id"] as const) {
          if (params[key]) query.set(key, String(params[key]));
        }
        for (const tag of params.tags || []) query.append("tags", tag);
        if (params.limit) query.set("limit", String(params.limit));
        const result: any = await callLabBackend(`/api/notes?${query}`);
        const notes = result?.notes || [];
        return {
          content: [{ type: "text", text: notes.length ? JSON.stringify(notes) : "No matching lab notes." }],
          details: { count: notes.length, ids: notes.map((note: any) => note.id) },
        };
      }
      if (action === "get") {
        if (!params.note_id) throw new Error("action=get requires note_id");
        const note: any = await callLabBackend(`/api/notes/${encodeURIComponent(String(params.note_id))}`);
        return { content: [{ type: "text", text: JSON.stringify(note) }], details: { id: note?.id } };
      }
      if (action === "add") {
        const body: Record<string, unknown> = { source: "agent" };
        for (const key of ["title", "hypothesis", "expected", "observed", "conclusion",
          "failure_reason", "confidence", "tags", "run_id", "campaign_id"] as const) {
          if (params[key] !== undefined) body[key] = params[key];
        }
        const sessionId = (ctx as any)?.sessionManager?.getSessionId?.();
        if (sessionId) body.session_id = String(sessionId);
        const note: any = await callLabBackend("/api/notes", "POST", body);
        return {
          content: [{ type: "text", text: `Lab note ${note.id} saved.` }],
          details: { id: note.id },
        };
      }
      throw new Error(`unsupported action ${action}`);
    },
  });
}
