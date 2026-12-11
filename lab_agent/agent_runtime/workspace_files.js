/**
 * Which chat session created which agent-workspace file.
 *
 * Shared with the backend (lab_os/services/workspace_files.py): one JSON object
 * per line in agent_workspace/logs/session_files.jsonl,
 * {session_id, path, source, ts}, path relative to the workspace (POSIX).
 *
 * - recordCreatedFile: the write tool created a new file (not an edit, not an
 *   overwrite of an existing file).
 * - deleteSessionFiles: deleting a chat session deletes the files it created.
 *
 * Only paths under scripts/, exports/ and drafts/ are recorded or deleted;
 * plans/, skills/, imports/ and logs/ are never touched.
 */
import fs from 'fs';
import path from 'path';

export const MANIFEST_NAME = path.join('logs', 'session_files.jsonl');
export const TRACKED_DIRS = ['scripts', 'exports', 'drafts'];

function realOrResolved(value) {
  try { return fs.realpathSync(value); } catch { return path.resolve(value); }
}

/** Workspace-relative POSIX path, or null when outside the tracked folders. */
export function trackedPath(workspace, candidate) {
  const root = realOrResolved(workspace);
  const target = realOrResolved(path.resolve(root, String(candidate || '')));
  const rel = path.relative(root, target);
  if (!rel || rel.startsWith('..') || path.isAbsolute(rel)) return null;
  const parts = rel.split(path.sep);
  if (parts.length < 2 || !TRACKED_DIRS.includes(parts[0]) || parts.includes('..')) return null;
  return parts.join('/');
}

function readEntries(workspace) {
  let raw;
  try { raw = fs.readFileSync(path.join(workspace, MANIFEST_NAME), 'utf-8'); } catch { return []; }
  const entries = [];
  for (const line of raw.split(/\r?\n/)) {
    if (!line.trim()) continue;
    try {
      const entry = JSON.parse(line);
      if (entry && entry.session_id && entry.path) entries.push(entry);
    } catch { /* skip a torn line */ }
  }
  return entries;
}

/**
 * Record that `sessionId` is creating `filePath`. Call before the write runs:
 * an existing file is not recorded, so an overwrite never transfers ownership.
 */
export function recordCreatedFile(workspace, sessionId, filePath, source = 'write') {
  const session = String(sessionId || '').trim();
  if (!session) return null;
  const absolute = path.resolve(workspace, String(filePath || ''));
  if (fs.existsSync(absolute)) return null;
  const rel = trackedPath(workspace, absolute);
  if (!rel) return null;
  const line = JSON.stringify({ session_id: session, path: rel, source, ts: new Date().toISOString() });
  const manifest = path.join(workspace, MANIFEST_NAME);
  fs.mkdirSync(path.dirname(manifest), { recursive: true });
  fs.appendFileSync(manifest, line + '\n', 'utf-8');
  return rel;
}

/** Workspace-relative paths a session created (in recording order, unique). */
export function sessionFiles(workspace, sessionId) {
  const session = String(sessionId || '');
  return [...new Set(readEntries(workspace).filter(e => e.session_id === session).map(e => e.path))];
}

/**
 * Delete the files `sessionId` created and drop its manifest lines. A path
 * another session also recorded is kept. Returns the deleted paths.
 */
export function deleteSessionFiles(workspace, sessionId) {
  const session = String(sessionId || '');
  if (!session) return [];
  const entries = readEntries(workspace);
  const mine = new Set(entries.filter(e => e.session_id === session).map(e => e.path));
  if (!mine.size) return [];
  const shared = new Set(entries.filter(e => e.session_id !== session).map(e => e.path));
  const deleted = [];
  for (const rel of mine) {
    if (shared.has(rel) || !trackedPath(workspace, rel)) continue;
    const absolute = path.join(workspace, ...rel.split('/'));
    try {
      const stat = fs.lstatSync(absolute);
      if (!stat.isFile()) continue;
      fs.unlinkSync(absolute);
      deleted.push(rel);
    } catch (error) {
      if (error.code !== 'ENOENT') console.warn(`[Workspace] could not delete ${rel}: ${error.message}`);
    }
  }
  const keep = entries.filter(e => e.session_id !== session);
  fs.writeFileSync(path.join(workspace, MANIFEST_NAME),
    keep.map(e => JSON.stringify(e) + '\n').join(''), 'utf-8');
  return deleted;
}
