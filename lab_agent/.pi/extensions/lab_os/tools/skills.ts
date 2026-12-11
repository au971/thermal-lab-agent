import type { ExtensionAPI } from "@earendil-works/pi-coding-agent";
import { Type } from "typebox";
import { callLabBackend } from "../utils/api.js";

/**
 * Reusable protocol skills: one JSON record per skill under agent_workspace/
 * skills, validated with the same protocol validator as tool_run.
 */
export function registerSkillTools(pi: ExtensionAPI) {
  pi.registerTool({
    name: "tool_skill",
    label: "Save, list, read or delete a reusable protocol skill",
    description:
      "Reusable protocol skills. action=save validates and stores a protocol source under agent_workspace/skills; action=list searches skills; action=get reads one; action=delete removes one. Run a skill with tool_run(skill=..., variables=...). Skills are plain protocol code (lab.*) plus metadata, not a framework.",
    promptSnippet: "Save, list, read or delete a reusable protocol skill",
    promptGuidelines: [
      "After a protocol succeeds and is likely to repeat, save it with tool_skill(action='save'); include description, tags and variable defaults.",
      "Run a skill with tool_run(skill=..., variables=...) instead of retyping the source.",
      "Skills are validated by the same protocol rules as tool_run(source=...).",
    ],
    parameters: Type.Object({
      action: Type.Union([
        Type.Literal("save"), Type.Literal("list"), Type.Literal("get"),
        Type.Literal("delete"),
      ]),
      name: Type.Optional(Type.String({ description: "save: skill name" })),
      description: Type.Optional(Type.String()),
      source: Type.Optional(Type.String({ description: "save: protocol source" })),
      tags: Type.Optional(Type.Array(Type.String())),
      variables: Type.Optional(Type.Object({}, { additionalProperties: true })),
      skill: Type.Optional(Type.String({ description: "get/delete: skill name or slug" })),
      query: Type.Optional(Type.String({ description: "list: search text" })),
    }),
    async execute(_toolCallId, params) {
      const action = params.action;
      if (action === "list") {
        const query = params.query ? `?q=${encodeURIComponent(params.query)}` : "";
        const result: any = await callLabBackend(`/api/skills${query}`);
        return {
          content: [{ type: "text", text: JSON.stringify(result) }],
          details: { skills: result?.skills || [] },
        };
      }
      if (action === "get") {
        const skill = String(params.skill || params.name || "").trim();
        if (!skill) throw new Error("action=get requires skill");
        const result: any = await callLabBackend(`/api/skills/${encodeURIComponent(skill)}`);
        return { content: [{ type: "text", text: JSON.stringify(result) }], details: {} };
      }
      if (action === "save") {
        if (!params.name || !params.source) throw new Error("action=save requires name and source");
        const result: any = await callLabBackend("/api/skills", "POST", {
          name: params.name,
          description: params.description || "",
          source: params.source,
          tags: params.tags || [],
          variables: params.variables || {},
        });
        return {
          content: [{ type: "text", text: `Skill saved: ${result.slug} (v${result.version})` }],
          details: { skill: result.slug, version: result.version },
        };
      }
      if (action === "delete") {
        const skill = String(params.skill || params.name || "").trim();
        if (!skill) throw new Error("action=delete requires skill");
        const result: any = await callLabBackend(`/api/skills/${encodeURIComponent(skill)}`, "DELETE");
        return { content: [{ type: "text", text: JSON.stringify(result) }], details: {} };
      }

      throw new Error(`unsupported action ${action}`);
    },
  });
}
