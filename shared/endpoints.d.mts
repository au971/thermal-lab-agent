export interface LabEndpoints {
  backend_url: string;
  agent_url: string;
  frontend_url: string;
}
export function resolveEndpoints(options?: { env?: Record<string, string | undefined>; rootDir?: string }): LabEndpoints;
export function bindAddress(url: string, env?: Record<string, string | undefined>): { host: string; port: number };
export function corsOrigins(endpoints: LabEndpoints, env?: Record<string, string | undefined>): string[] | '*';
export const ENDPOINTS: LabEndpoints;
