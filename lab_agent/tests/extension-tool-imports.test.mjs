import assert from 'node:assert/strict'
import { readdir, readFile } from 'node:fs/promises'
import path from 'node:path'
import { test } from 'node:test'
import { fileURLToPath } from 'node:url'

const TOOLS_DIR = path.resolve(
  path.dirname(fileURLToPath(import.meta.url)),
  '../.pi/extensions/lab_os/tools',
)

// Regression guard: a tool that calls requestStart/modifiedReply without the
// shared import only fails at runtime, when the start card is already needed.
test('start-decision helpers are imported wherever the tools use them', async () => {
  const files = (await readdir(TOOLS_DIR)).filter(name => name.endsWith('.ts'))
  for (const file of files) {
    const source = await readFile(path.join(TOOLS_DIR, file), 'utf8')
    for (const helper of ['requestStart', 'modifiedReply']) {
      if (!new RegExp(`\\b${helper}\\s*\\(`).test(source)) continue
      const imported = new RegExp(
        `import\\s*\\{[^}]*\\b${helper}\\b[^}]*\\}\\s*from\\s*["']\\.\\./utils/start_decision\\.js["']`,
      ).test(source)
      assert.ok(imported, `${file} uses ${helper} without importing it`)
    }
  }
})
