export type ApprovalMode = 'auto' | 'ask';

export const APPROVAL_MODES: Set<ApprovalMode>;

export function normalizeApprovalMode(value: unknown, fallback?: ApprovalMode): ApprovalMode;

export function setApprovalMode(sessionId: string, value: unknown): ApprovalMode;

export function getApprovalMode(sessionId: string | undefined, fallback?: ApprovalMode): ApprovalMode;

export function clearApprovalMode(sessionId: string): void;
