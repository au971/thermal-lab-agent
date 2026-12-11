import type { ExtensionAPI } from "@earendil-works/pi-coding-agent";
import { Type } from "typebox";
import { callLabBackend } from "../utils/api.js";

/**
 * Email delivery is owned by the Lab OS backend. The tool only passes the
 * recipient, message and allowed attachment paths; config/secrets never enter
 * the agent process or the chat prompt.
 */
export function registerEmailTools(pi: ExtensionAPI) {
  pi.registerTool({
    name: "tool_send_email",
    label: "Send email",
    description: "Send data (CSV/image/zip attachments or a plain-text summary) to the specified email address. Recipients use a name or email address; by default, the recipients selected in Lab OS Email Settings are used.",
    promptSnippet: "Send email",
    promptGuidelines: [
      "Use this tool when the user asks to send experiment data/charts/summaries to an email address.",
      "Recipients can just use a name (e.g. 'send to Zhang San'); Lab OS resolves the name from Email Settings.",
      "For multiple CSVs, write a short Python script under agent_workspace/scripts and run it with tool_run_script to create a ZIP under agent_workspace/exports, then pass its local_path to attachments. Attachments must be under agent_workspace/exports/ or collected_data/.",
      "If the result says the webhook provider does not support attachments, resend without attachments and put the key numbers in the body; do not retry the same call.",
      "When the user does not specify recipients, do not pass the to parameter (use the selected/default recipients in Email Settings).",
      "Write the email subject and body in English, regardless of the chat language.",
    ],
    parameters: Type.Object({
      to: Type.Optional(Type.String({ description: "Recipient name or email (comma-separated for multiple); by default use selectedRecipients in Lab OS Email Settings" })),
      subject: Type.String({ description: "Email subject (write in English)" }),
      body: Type.String({ description: "Email body (plain text, written in English)" }),
      attachments: Type.Optional(Type.Array(Type.String(), { description: "Attachment paths under agent_workspace/exports/ or collected_data/" })),
    }),
    async execute(_toolCallId, params, signal, _onUpdate, ctx) {
      const summary = [
        `To: ${params.to || "selected recipients"}`,
        `Subject: ${params.subject}`,
        params.attachments?.length ? `Attachments: ${params.attachments.join(", ")}` : null,
      ].filter(Boolean).join(String.fromCharCode(10));
      const approved = await ctx.ui.confirm(
        "Send email",
        `${summary}${String.fromCharCode(10, 10)}Send this email now?`,
        { signal },
      );
      if (!approved) {
        return {
          content: [{ type: "text", text: "Email cancelled; nothing was sent." }],
          details: { cancelled: true },
        };
      }
      try {
        const result: any = await callLabBackend("/api/email/send", "POST", {
          to: params.to || null,
          subject: params.subject,
          body: params.body,
          attachments: params.attachments || [],
        });
        return {
          content: [{
            type: "text",
            text: `Email sent to ${(result.to || []).join(", ")} via ${result.provider || "Lab OS"}.`,
          }],
          details: { to: result.to, provider: result.provider },
        };
      } catch (e: any) {
        throw new Error(`Failed to send email: ${e?.message || e}`);
      }
    },
  });
}
