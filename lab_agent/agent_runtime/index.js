/**
 * AgentRuntime entry point. The harness imports only this module; the concrete
 * runtime is chosen here (env-overridable for experiments, default Pi).
 *
 *   LAB_AGENT_RUNTIME=pi          (default) Pi Coding Agent
 *   LAB_AGENT_RUNTIME=<future>    a second implementation of contract.js
 */
import { createPiRuntime } from './pi.js';

export function createAgentRuntime() {
  const requested = (process.env.LAB_AGENT_RUNTIME || 'pi').trim().toLowerCase();
  if (requested === 'pi') return createPiRuntime();
  throw new Error(`Unknown agent runtime: ${requested}`);
}
