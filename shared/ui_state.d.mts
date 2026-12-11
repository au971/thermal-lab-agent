export interface UiStateKey {
  key: string;
  type: 'boolean' | 'string' | 'array';
  values?: string[];
  items?: string[];
  description: string;
}
export const UI_STATE: { description: string; keys: UiStateKey[] };
export const UI_STATE_KEYS: string[];
export function describeUiKeys(): string;
export function checkUiValue(key: string, value: unknown): string;
