export const TOOL_TIMING = 'lab-os.tool-timing';

export function registerToolTiming(pi) {
  const starts = new Map();
  pi.on('tool_execution_start', event => {
    starts.set(event.toolCallId, performance.now());
  });
  pi.on('tool_execution_end', event => {
    const start = starts.get(event.toolCallId);
    if (start === undefined) return;
    starts.delete(event.toolCallId);
    pi.appendEntry(TOOL_TIMING, {
      toolCallId: event.toolCallId,
      durationMs: Math.round(performance.now() - start),
    });
  });
  pi.on('agent_end', () => starts.clear());
}
