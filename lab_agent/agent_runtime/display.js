/**
 * Runtime-independent tool display helpers shared by the harness UI stream
 * and the runtime adapters' transcript rendering.
 */

// Tool results can describe an observed run. Only interpret fields that the
// named tool uses for the outcome of its own operation.
export function toolDisplayStatus(name, details, error) {
  if (error) return 'error';
  if (details?.cancelled === true) return 'cancelled';
  if (name === 'tool_propose_plan') {
    if (details?.modified === true) return 'modified';
    if (details?.approved === false) return 'cancelled';
    if (details?.approved === true) return 'approved';
  }
  if (name === 'tool_ask_experiment_question') {
    if (details?.status === 'cancelled') return 'cancelled';
    if (details?.status === 'answered') return 'success';
  }
  if (name === 'tool_run_script' || name === 'tool_validate_instrument_hil') {
    if (details?.ran === false) return 'cancelled';
    const passed = name === 'tool_run_script' ? details?.ok : details?.passed;
    if (typeof passed === 'boolean') return passed ? 'success' : 'error';
  }
  if (error === false && ['bash', 'read', 'write', 'edit'].includes(name)) return 'success';
  return 'ok';
}

export function toolCommand(argumentsValue) {
  if (argumentsValue === undefined || argumentsValue === null) return '';
  let raw = argumentsValue;
  if (typeof raw !== 'string') {
    raw = raw.command ?? raw.code ?? raw.query ?? raw.path ?? raw.file_path ?? raw.file ?? raw;
    if (typeof raw !== 'string') {
      try { raw = JSON.stringify(raw); } catch { raw = String(raw); }
    }
  }
  const command = String(raw || '').replace(/[\r\n]+/g, ' ').trim();
  return command.length > 4000 ? command.slice(0, 4000) + '…' : command;
}
