#!/usr/bin/env node
/**
 * Regenerate or check contracts/openapi.json from the FastAPI app.
 *
 *   node tools/contracts/contracts.mjs          # check (fails if stale)
 *   node tools/contracts/contracts.mjs --write  # regenerate
 *
 * The JSON Schemas in contracts/ are hand-maintained; shared/tests/contracts.test.mjs
 * validates fixtures against them.
 */
import { spawnSync } from 'node:child_process';
import fs from 'node:fs';
import path from 'node:path';
import { fileURLToPath } from 'node:url';

const root = path.resolve(path.dirname(fileURLToPath(import.meta.url)), '..', '..');
const labOs = path.join(root, 'lab_os');
const isWin = process.platform === 'win32';
const venv = path.join(labOs, '.venv', isWin ? 'Scripts/python.exe' : 'bin/python');
const python = fs.existsSync(venv)
  ? venv
  : (isWin ? 'python' : 'python3');

const args = ['tools/generate_contracts.py'];
if (!process.argv.includes('--write')) args.push('--check');
const result = spawnSync(python, args, { cwd: labOs, encoding: 'utf-8' });
if (result.stdout) process.stdout.write(result.stdout);
if (result.stderr) process.stderr.write(result.stderr);
process.exit(result.status ?? 1);
