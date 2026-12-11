/**
 * One decision card for anything that starts hardware: Start / Modify / Cancel.
 * "Modify" never starts anything; it returns the user's requested change so the
 * agent can re-propose the run with different parameters.
 */
export type StartDecision =
  | { action: "start" }
  | { action: "modify"; changes: string }
  | { action: "cancel" };

/**
 * Structured choices travel with the card. The auto-mode policy approves only
 * the choice whose value is 'approve'; it never reads the label wording.
 */
export const START_CHOICES = [
  { label: "Start", value: "approve" },
  { label: "Modify", value: "modify" },
  { label: "Cancel", value: "cancel" },
];

export async function requestStart(
  ctx: any,
  title: string,
  summary: string,
  signal?: any,
  modifyPlaceholder = "e.g. use cam2, lower the target, shorten the hold",
): Promise<StartDecision> {
  if (typeof ctx.ui.select !== "function") {
    // Older or minimal UIs only expose confirm(); it is the whole decision.
    const ok = await ctx.ui.confirm(title, summary, { signal });
    return ok ? { action: "start" } : { action: "cancel" };
  }
  const choice = await ctx.ui.select(
    `${title}\n\n${summary}`,
    START_CHOICES.map((choice) => choice.label),
    { signal, choices: START_CHOICES },
  );
  if (choice === "Start") return { action: "start" };
  if (choice === "Modify") {
    const changes = await ctx.ui.input("What should change?", modifyPlaceholder, { signal });
    return { action: "modify", changes: String(changes || "").trim() };
  }
  return { action: "cancel" };
}

export function modifiedReply(changes: string, toolHint: string): string {
  const detail = changes
    ? `The user wants to MODIFY before starting: "${changes}".`
    : "The user chose to modify but gave no details; ask what should change.";
  return `${detail} Do not start or change any hardware. ${toolHint}`;
}
