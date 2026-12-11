/**
 * Lab OS tool permission gate.
 *
 * Accident prevention at the tool boundary, deliberately small. Hardware
 * safety lives below the agent (device leases, safety envelope, watchdog), so
 * this layer only keeps the agent from damaging its own runtime:
 *
 *   - credentials (config.local.json, auth-token, model-config, .env) are not
 *     readable through read or bash;
 *   - write/edit stay under agent_workspace/, and shell commands may not write
 *     into the running backend/agent source;
 *   - Lab OS services are not killed, started or restarted by the agent;
 *   - git push, git reset --hard and git clean are refused.
 *
 * Everything else (network, package installs, subprocesses, data files) is
 * allowed. It is not an OS-level security boundary.
 */
import fs from "fs";
import path from "path";
import type { ExtensionAPI } from "@earendil-works/pi-coding-agent";
import { recordCreatedFile } from "../../../agent_runtime/workspace_files.js";

const WORKSPACE_NAME = "agent_workspace";
const SECRET_NAMES = [
  "auth-token",
  "model-config",
  "config.local.json",
  ".env",
];

// Code the running backend (uvicorn reload) and agent service load. Shell
// writes here would change the system underneath the agent.
const RUNTIME_DIRS = [
  "api", "core", "services", "automation", "devices", "instruments",
  "agent_runtime", ".pi", "shared",
];
const RUNTIME_FILES = [
  "server.js", "main.py", "config.py", "models.py", "database.py", "schemas.py",
];

const BASH_BLOCKERS: Array<{ pattern: RegExp; reason: string }> = [
  { pattern: /\b(taskkill|stop-process|pkill|killall)\b/i, reason: "process control is not allowed" },
  { pattern: /\bkill\s+(?:-\S+\s+)*(?:\d+|%)/i, reason: "process control is not allowed" },
  { pattern: /\b(npm|pnpm|yarn)\s+(start|run\s+dev)\b/i, reason: "starting or restarting Lab OS services is not allowed" },
  { pattern: /\bnode(?:\.exe)?\s+(?:\S+[\\/])?server\.js\b/i, reason: "starting or restarting the agent service is not allowed" },
  { pattern: /\bpython(?:3)?(?:\.exe)?\s+(?:-\S+\s+)*(?:\S+[\\/])?main\.py\b/i, reason: "starting or restarting the backend is not allowed" },
  { pattern: /\buvicorn\b/i, reason: "starting or restarting the backend is not allowed" },
  { pattern: /\bsupervise\.py\b/i, reason: "service control is not allowed" },
  { pattern: /\bgit\s+(?:-\S+\s+)*push\b/i, reason: "git push is not allowed" },
  { pattern: /\bgit\s+(?:-\S+\s+)*reset\b[^;&|\n]*--hard\b/i, reason: "git reset --hard is not allowed" },
  { pattern: /\bgit\s+(?:-\S+\s+)*clean\b/i, reason: "git clean is not allowed" },
];

function escapeRegExp(text: string): string {
  return text.replace(/[.*+?^${}()|[\]\\]/g, "\\$&");
}

const SECRET_PATTERNS = SECRET_NAMES.map((name) => ({
  name,
  pattern: new RegExp(`${escapeRegExp(name)}(?![\\w-])`, "i"),
}));

function secretHit(text: string): string | undefined {
  return SECRET_PATTERNS.find(({ pattern }) => pattern.test(text))?.name;
}

function within(root: string, candidate: string): boolean {
  const rel = path.relative(root, candidate);
  return rel === "" || (!rel.startsWith("..") && !path.isAbsolute(rel));
}

function resolvePath(cwd: string, value: unknown): string {
  const raw = String(value || "");
  if (!raw) return "";
  return path.resolve(cwd, raw);
}

function secretPath(candidate: string): boolean {
  return secretHit(candidate.replace(/\\/g, "/")) !== undefined;
}

/** True when a shell word names runtime source: relative to the agent's cwd (lab_os/),
 * via ../ from there, or under a lab_os/ or lab_agent/ prefix. */
export function isRuntimePath(word: string): boolean {
  const token = word.replace(/^["']+|["']+$/g, "").replace(/\\/g, "/").toLowerCase();
  if (!token) return false;
  const rel = token.replace(/^(?:\.\.?\/)+/, "");
  const tail = /(?:^|\/)(?:lab_os|lab_agent)\/(.*)$/.exec(rel)?.[1];
  for (const candidate of tail !== undefined ? [rel, tail] : [rel]) {
    const top = candidate.split("/")[0];
    if (RUNTIME_DIRS.includes(top) && (candidate === top || candidate.startsWith(`${top}/`))) return true;
    if (RUNTIME_FILES.includes(candidate)) return true;
  }
  return false;
}

// Commands that change or remove every path they name.
const MUTATE_ALL = new Set([
  "mv", "move", "move-item", "rename-item", "ren", "rm", "del", "erase", "remove-item", "rmdir",
  "unlink", "truncate", "touch", "set-content", "add-content", "out-file", "new-item", "clear-content",
  "chmod", "patch",
]);
// Commands whose last argument is the destination.
const COPY_LIKE = new Set(["cp", "copy", "copy-item", "install", "ln", "rsync", "xcopy", "robocopy"]);

function words(segment: string): string[] {
  return segment.match(/"[^"]*"|'[^']*'|\S+/g) || [];
}

/** Return the runtime path a shell command would write, if any. */
export function runtimeWriteTarget(command: string): string | undefined {
  // stderr/stdout null sinks and fd duplication are not file writes.
  const text = command
    .replace(/\d?>>?\s*&\d/g, " ")
    .replace(/\d?>>?\s*\/dev\/null\b/g, " ")
    .replace(/\d?>>?\s*\$null\b/gi, " ")
    .replace(/\d?>>?\s*nul\b/gi, " ");
  for (const match of text.matchAll(/>>?\s*("[^"]*"|'[^']*'|[^\s;&|<>]+)/g)) {
    if (isRuntimePath(match[1])) return match[1];
  }
  for (const raw of text.split(/\|\||&&|[;|\n]/)) {
    const parts = words(raw.trim());
    if (!parts.length) continue;
    const command0 = parts[0].replace(/^.*[\\/]/, "").toLowerCase();
    const args = parts.slice(1).filter((part) => !part.startsWith("-"));
    if (command0 === "tee" || MUTATE_ALL.has(command0)) {
      const hit = args.find(isRuntimePath);
      if (hit) return hit;
    } else if (COPY_LIKE.has(command0)) {
      const dest = args[args.length - 1];
      if (dest && isRuntimePath(dest)) return dest;
    } else if (command0 === "sed" && parts.some((part) => /^-[a-z]*i/i.test(part) || part === "--in-place")) {
      const hit = args.find(isRuntimePath);
      if (hit) return hit;
    } else if (command0 === "git" && ["checkout", "restore", "rm", "mv", "apply"].includes(String(args[0] || "").toLowerCase())) {
      const hit = args.slice(1).find(isRuntimePath);
      if (hit) return hit;
    }
  }
  return undefined;
}

function audit(cwd: string, decision: string, tool: string, detail: string) {
  try {
    const dir = path.join(cwd, WORKSPACE_NAME, "logs");
    fs.mkdirSync(dir, { recursive: true });
    fs.appendFileSync(
      path.join(dir, "permissions.log"),
      `${new Date().toISOString()}\t${decision}\t${tool}\t${detail}\n`,
      "utf-8",
    );
  } catch {
    /* audit is best effort */
  }
}

export function registerPermissions(pi: ExtensionAPI) {
  pi.on("tool_call", async (event, ctx) => {
    const tool = String(event.toolName || "");
    const input = (event.input || {}) as Record<string, unknown>;
    const cwd = String((ctx as any).cwd || process.cwd());
    const workspace = path.join(cwd, WORKSPACE_NAME);

    if (tool === "read") {
      const candidate = resolvePath(cwd, input.path);
      if (candidate && secretPath(candidate)) {
        audit(cwd, "block", tool, candidate);
        return { block: true, reason: "Reading credentials/config files is not allowed" };
      }
      return undefined;
    }

    if (tool === "write" || tool === "edit") {
      const candidate = resolvePath(cwd, input.path);
      if (!candidate || !within(workspace, candidate)) {
        audit(cwd, "block", tool, candidate || "(no path)");
        return {
          block: true,
          reason: "Lab OS only allows write/edit under agent_workspace/; propose source changes as a diff",
        };
      }
      audit(cwd, "allow", tool, candidate);
      if (tool === "write") {
        // A file this session creates is deleted with the session; an
        // existing file (overwrite) keeps its owner.
        try {
          recordCreatedFile(workspace, (ctx as any).sessionManager?.getSessionId?.(), candidate);
        } catch {
          /* ownership is housekeeping; never block the write */
        }
      }
      return undefined;
    }

    if (tool === "bash") {
      const command = String(input.command || "");
      const secret = secretHit(command.replace(/\\/g, "/"));
      if (secret) {
        audit(cwd, "block", tool, command);
        // Name the marker so the agent can adjust instead of guessing.
        return { block: true, reason: `Commands touching credential file '${secret}' are not allowed` };
      }
      for (const rule of BASH_BLOCKERS) {
        if (rule.pattern.test(command)) {
          audit(cwd, "block", tool, command);
          return { block: true, reason: rule.reason };
        }
      }
      const target = runtimeWriteTarget(command);
      if (target) {
        audit(cwd, "block", tool, command);
        return {
          block: true,
          reason: `Shell writes into Lab OS runtime source ('${target}') are not allowed; propose the change as a diff`,
        };
      }
      audit(cwd, "allow", tool, command);
      return undefined;
    }

    return undefined;
  });
}
