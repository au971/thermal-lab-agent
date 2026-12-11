/**
 * AgentRuntime contract.
 *
 * The harness (server.js) talks to the agent runtime ONLY through this
 * interface. `agent_runtime/pi.js` is the first implementation; a second
 * runtime (OpenHands, LangGraph, ...) becomes an additional implementation
 * of the same contract, and the harness code does not change.
 *
 * createAgentRuntime() returns:
 *
 *   {
 *     name: string,                    // 'pi'
 *     version: string,                 // runtime package version
 *     webSessionDir(projectRoot): string,
 *     listSessions(projectRoot): Promise<[{ id, source: 'web'|'terminal',
 *                                          path, name, firstMessage, modified }]>,
 *     transcript(sessionPath): Array<{ role: 'user'|'ai', content, thinking?,
 *                                      modelLabel?, experimentRunId?,
 *                                      images?, tools? }>,
 *     renameSession(sessionPath, name): void,
 *     createModelRuntime({ modelsPath }): Promise<{ getModel(provider, modelId) }>,
 *     createLoader({ cwd, systemPromptOverride?, noExtensions?, noSkills? }):
 *       Promise<loader>,               // loader is runtime-internal
 *     createSession({
 *       cwd, sessionId, existingPath?, dir?, modelRuntime, model?,
 *       excludeTools?, noTools?, resourceLoader, uiContext?, mode?,
 *       ephemeral?,
 *     }): Promise<sessionHandle>,
 *   }
 *
 * sessionHandle:
 *
 *   {
 *     prompt(prompt, options?): Promise,
 *     subscribe(handler): unsubscribe,   // see event vocabulary below
 *     dispose(),
 *     abort(),                            // cancel an in-flight turn
 *     getLastAssistantText(): string,     // reviewer path
 *     sessionFile(): string | undefined,  // path of the persisted transcript
 *     getContextUsage(): { tokens, contextWindow, percent } | undefined,
 *     compact(customInstructions?): Promise,   // manual context compaction
 *     rewindLastUserMessage(): Promise<{ text, rewound } | null>,
 *     setSessionName(name): void,
 *   }
 *
 * Normalized event vocabulary delivered to subscribe() handlers
 * (runtime-independent; the adapter translates the runtime's native events):
 *
 *   { type: 'model', model }
 *   { type: 'thinking_start' }
 *   { type: 'thinking_delta', delta }
 *   { type: 'thinking_end' }                       // also emitted when text or a
 *                                                  // tool call starts while thinking
 *   { type: 'text_delta', delta }
 *   { type: 'tool_call', id, name, args }
 *   { type: 'tool_result', id, name, result, error?, durationMs? }
 *   { type: 'compaction_start', reason }            // manual | threshold | overflow
 *   { type: 'compaction_end', reason, aborted, errorMessage? }
 *   { type: 'turn_end', messages }                 // terminal; raw messages carry
 *                                                  // role/content/stopReason for
 *                                                  // length-truncation checks
 *
 * Known intentional leaks (documented, not abstractions yet):
 *   - `getModel(provider, modelId)` returns a runtime-native model handle.
 *   - The provider model catalog file (pi models JSON) is written by the
 *     harness in the runtime's native format.
 *   - `transcript()` output format is the harness display format, shared
 *     across runtimes by construction (both must render to it).
 */
export {};
