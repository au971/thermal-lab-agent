/**
 * Where the agent service finds its own files and the Lab OS data it works on.
 *
 * The agent code lives in lab_agent/; its Pi resources (extensions, skills,
 * model config) in lab_agent/.pi/. The agent works inside lab_os/ (LAB_OS_DIR):
 * collected_data/, agent_workspace/ and the auth token the backend writes there.
 * Pi sessions therefore use lab_os/ as their cwd.
 */
import path from 'path';
import { fileURLToPath } from 'url';

export const AGENT_DIR = path.resolve(path.dirname(fileURLToPath(import.meta.url)), '..');
export const PI_DIR = path.join(AGENT_DIR, '.pi');
export const PI_EXTENSION_DIR = path.join(PI_DIR, 'extensions', 'lab_os');
export const PI_SKILLS_DIR = path.join(PI_DIR, 'skills');
export const LAB_OS_DIR = process.env.LAB_OS_DIR
  ? path.resolve(process.env.LAB_OS_DIR)
  : path.resolve(AGENT_DIR, '..', 'lab_os');
export const AUTH_TOKEN_PATH = path.join(LAB_OS_DIR, 'auth-token.json');
