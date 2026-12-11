export const CONTEXT_MESSAGE_TYPE: 'lab_os_context';

export interface TurnContextValue {
  planId?: string;
  planName?: string;
  approvalMode?: 'auto' | 'ask';
}

export function contextText(value?: TurnContextValue): string;

export function setTurnContext(sessionId: string, value?: TurnContextValue): string;

export function takeTurnContext(sessionId: string | undefined): string;

export function turnContextValue(sessionId: string | undefined): Required<TurnContextValue> | null;

export function lastTurnContext(jsonlText: string): Required<TurnContextValue> | null;

export function resetTurnContextDelivery(sessionId: string): void;

export function clearTurnContext(sessionId: string): void;

export interface TurnRequest {
  id: string;
  title: string;
}

export function requestTitle(prompt: string): string;

export function setTurnRequest(sessionId: string, value: { id: string; prompt?: string }): TurnRequest | null;

export function turnRequest(sessionId: string | undefined): TurnRequest | null;
