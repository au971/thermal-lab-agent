export const MANIFEST_NAME: string;
export const TRACKED_DIRS: string[];

export function trackedPath(workspace: string, candidate: string): string | null;

export function recordCreatedFile(
  workspace: string, sessionId: string | undefined, filePath: string, source?: string,
): string | null;

export function sessionFiles(workspace: string, sessionId: string): string[];

export function deleteSessionFiles(workspace: string, sessionId: string): string[];
