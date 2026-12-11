/**
 * The agent-settable UI state, injected by Vite from shared/ui_state.json
 * (the single definition also read by tool_control_ui and the MCP server).
 */

export interface UiStateKey {
  key: string
  type: 'boolean' | 'string' | 'array'
  values?: string[]
  items?: string[]
  description: string
}

declare const __LAB_UI_STATE__: { description: string; keys: UiStateKey[] }

export const UI_STATE_KEYS: UiStateKey[] = __LAB_UI_STATE__.keys
export const UI_STATE_KEY_NAMES = UI_STATE_KEYS.map(entry => entry.key)

/** The registry root a key writes into: 'powerForm.channel' -> 'powerForm'. */
export const uiRegistryRoot = (key: string) => key.split('.')[0]
