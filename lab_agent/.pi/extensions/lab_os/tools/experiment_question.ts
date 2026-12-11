import type { ExtensionAPI, ExtensionUIDialogOptions } from "@earendil-works/pi-coding-agent";
import { Type } from "typebox";
import { MAX_OTHER_ANSWER_LENGTH, OTHER_ANSWER_PREFIX } from "../utils/experiment_question.js";

export function registerExperimentQuestionTool(pi: ExtensionAPI) {
  pi.registerTool({
    name: "tool_ask_experiment_question",
    label: "Ask a question about the experiment",
    description:
      "Present a single choice when multiple plausible experiment methods or settings would materially change the result, duration, or conditions. Include the main tradeoff of each choice. The user can also submit their own answer. This gathers a preference and does not authorize a run. For camera choices, call tool_probe_cameras first and include only the online cameras; Other is added automatically.",
    parameters: Type.Object({
      question: Type.String({ minLength: 1, maxLength: 180, description: "One concise question in the user's language" }),
      options: Type.Array(Type.Object({
        label: Type.String({ minLength: 1, maxLength: 100 }),
        description: Type.String({ minLength: 1, maxLength: 180, description: "What the user gets or gives up with this option" }),
      }), { minItems: 2, maxItems: 4 }),
    }),
    async execute(_toolCallId, params, signal, _onUpdate, ctx) {
      const question = params.question.trim().replace(/\s+/g, " ");
      const options = params.options.map(({ label, description }) => ({
        label: label.trim().replace(/\s+/g, " "),
        description: description.trim().replace(/\s+/g, " "),
      }));
      const chinese = /\p{Script=Han}/u.test(question);
      const otherLabel = chinese ? "其他" : "Other";
      const otherPlaceholder = chinese ? "输入你的要求" : "Type your own answer";
      const labels = options.map(({ label }) => label);
      const distinctLabels = new Set(labels.map(label => label.toLowerCase()));
      if (!question || options.some(({ label, description }) => !label || !description || label.includes(OTHER_ANSWER_PREFIX))
          || distinctLabels.size !== options.length || distinctLabels.has(otherLabel.toLowerCase())) {
        throw new Error("Use one nonempty question and distinct, nonempty choices with descriptions. Other is added automatically.");
      }

      const dialogOptions: ExtensionUIDialogOptions & { labOsQuestion: object; kind: string } = {
        signal,
        // A question asks for information, not permission: even in Auto mode
        // the approval policy never answers it for the user.
        kind: "question",
        labOsQuestion: {
          question_options: options,
          other_label: otherLabel,
          other_placeholder: otherPlaceholder,
          submit_label: chinese ? "提交" : "Submit",
        },
      };
      // The built-in TUI/RPC interfaces accept only strings for options. Keep
      // descriptions in the title for native clients and prompt on Other.
      const title = [question, ...options.map(({ label, description }) => `${label} · ${description}`)].join("\n");
      const choice = await ctx.ui.select(title, [...labels, otherLabel], dialogOptions);
      const custom = choice === otherLabel || choice?.startsWith(OTHER_ANSWER_PREFIX);
      let value = choice;
      if (choice === otherLabel) {
        value = await ctx.ui.input(otherLabel, otherPlaceholder, { signal, kind: "question" } as any);
      } else if (custom) {
        value = choice?.slice(OTHER_ANSWER_PREFIX.length);
      }
      value = value?.trim();
      if (!value || signal?.aborted || (!custom && !labels.includes(value))) {
        return {
          content: [{ type: "text", text: "No experiment preference was submitted. Do not assume a choice or start hardware." }],
          details: { status: "cancelled" },
        };
      }
      if (value.length > MAX_OTHER_ANSWER_LENGTH) {
        throw new Error(`Keep the answer within ${MAX_OTHER_ANSWER_LENGTH} characters.`);
      }
      return {
        content: [{ type: "text", text: `The user ${custom ? "entered" : "selected"} ${JSON.stringify(value)}. Use this answer to prepare the plan. Obtain approval before running the experiment.` }],
        details: { status: "answered", kind: custom ? "other" : "choice", value },
      };
    },
  });
}
