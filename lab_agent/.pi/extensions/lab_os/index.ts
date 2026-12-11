import type { ExtensionAPI } from "@earendil-works/pi-coding-agent";
import { registerPowerTools } from "./tools/power.js";
import { registerToolTiming } from "./utils/tool_timing.js";
import { registerLaserTools } from "./tools/laser.js";
import { registerCameraTools } from "./tools/camera.js";
import { registerPlanTools } from "./tools/plan.js";
import { registerVlmTools } from "./tools/vlm.js";
import { registerUiTools } from "./tools/tool_control_ui.js";
import { registerEmailTools } from "./tools/email.js";
import { registerTemperatureControlTools } from "./tools/temperature_control.js";
import { registerProposalTools } from "./tools/proposal.js";
import { registerRunTools } from "./tools/run.js";
import { registerRunsTools } from "./tools/runs.js";
import { registerSkillTools } from "./tools/skills.js";
import { registerNoteTools } from "./tools/notes.js";
import { registerExperimentQuestionTool } from "./tools/experiment_question.js";
import { registerDeviceTools, registerProtocolTools } from "./tools/devices.js";
import { registerCampaignTools } from "./tools/campaigns.js";
import { registerObservationTools } from "./tools/observation.js";
import { registerInstrumentTools } from "./tools/instruments.js";
import { registerPermissions } from "./permissions.js";
import { CONTEXT_MESSAGE_TYPE, takeTurnContext, turnContextValue } from "../../../agent_runtime/turn_context.js";

export default function (pi: ExtensionAPI) {
  registerToolTiming(pi);
  registerPermissions(pi);
  // Per-turn Lab OS state (selected plan, approval mode) as one hidden context
  // message, only when it changed. The system prompt itself stays static.
  pi.on("before_agent_start", async (_event, ctx) => {
    const sessionId = (ctx as any).sessionManager?.getSessionId?.();
    const text = takeTurnContext(sessionId);
    if (!text) return undefined;
    // details lets a restarted service restore the plan and approval mode.
    const details = turnContextValue(sessionId) || undefined;
    return { message: { customType: CONTEXT_MESSAGE_TYPE, content: text, display: false, details } };
  });

  pi.on("session_start", async (_event, ctx) => {
    ctx.ui.notify("Lab OS modular agent control extension loaded successfully!", "info");
  });

  registerPowerTools(pi);

  registerLaserTools(pi);

  registerCameraTools(pi);

  registerPlanTools(pi);

  registerVlmTools(pi);

  registerUiTools(pi);


  registerEmailTools(pi);


  registerTemperatureControlTools(pi);

  registerProposalTools(pi);

  registerRunTools(pi);
  registerRunsTools(pi);
  registerSkillTools(pi);
  registerNoteTools(pi);
  registerExperimentQuestionTool(pi);
  registerDeviceTools(pi);
  registerProtocolTools(pi);
  registerCampaignTools(pi);
  registerObservationTools(pi);
  registerInstrumentTools(pi);
}
