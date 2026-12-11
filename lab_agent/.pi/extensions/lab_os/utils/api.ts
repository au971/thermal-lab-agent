import fs from "fs";
import { resolveEndpoints } from "../../../../../shared/endpoints.mjs";
import { AUTH_TOKEN_PATH } from "../../../../agent_runtime/paths.js";

// Single endpoint source: shared/endpoints.json, config.local.json, LAB_BACKEND_URL.
export const LAB_BACKEND_URL = resolveEndpoints().backend_url;

function readAuthToken(): string {
  try {
    return JSON.parse(fs.readFileSync(AUTH_TOKEN_PATH, "utf-8")).token || "";
  } catch (e) {
    return "";
  }
}
export const AUTH_TOKEN = readAuthToken();

export async function notifyFrontendUI(action: string, payload: Record<string, any>) {
  try {
    await fetch(`${LAB_BACKEND_URL}/api/ui/broadcast`, {
      method: 'POST',
      headers: { 'Content-Type': 'application/json', 'X-Auth-Token': AUTH_TOKEN, 'X-Lab-Client': 'agent' },
      body: JSON.stringify({ action, payload }),
      signal: AbortSignal.timeout(1000)
    });
  } catch (e) {
    console.error(`[UI Bridge] Broadcast failed: ${e}`);
  }
}

export async function notifyStateChanged(domain: string, extra: Record<string, any> = {}) {
  await notifyFrontendUI("state_changed", { domain, ...extra });
}

function backendError(data: any, status: number): string {
  const detail = data?.detail;
  if (typeof detail === 'string' && detail) return detail;
  if (detail && Array.isArray(detail.errors)) return detail.errors.join('; ');
  if (Array.isArray(detail)) {
    return detail.map((item: any) =>
      item?.msg ? `${(item.loc || []).join('.')}: ${item.msg}` : JSON.stringify(item)).join('; ');
  }
  if (detail && typeof detail === 'object') {
    try { return JSON.stringify(detail); } catch { /* fall through */ }
  }
  return `HTTP error status code: ${status}`;
}

export async function callLabBackend(endpoint: string, method: string = 'GET', body?: Record<string, any>) {
  const options: RequestInit = {
    method,
    headers: { 'Content-Type': 'application/json', 'X-Auth-Token': AUTH_TOKEN, 'X-Lab-Client': 'agent' },
  };
  if (body) options.body = JSON.stringify(body);

  const response = await fetch(`${LAB_BACKEND_URL}${endpoint}`, options);
  const data = await response.json();

  if (!response.ok) {
    throw new Error(backendError(data, response.status));
  }

  return data;
}
