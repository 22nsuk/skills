// Local source/layout checks. The emitted ZIP is checked separately by tools/package.py.
// Neither substitutes for the installed Claude Code engine's native validator.
import { readdir, readFile, stat } from 'node:fs/promises'
import { fileURLToPath } from 'node:url'
import { join, dirname } from 'node:path'
import { spawnSync } from 'node:child_process'
import assert from 'node:assert/strict'
const root = dirname(dirname(fileURLToPath(import.meta.url)))
const manifest = JSON.parse(await readFile(join(root, '.claude-plugin/plugin.json'), 'utf8'))
const pkg = JSON.parse(await readFile(join(root, 'package.json'), 'utf8'))
const hooks = JSON.parse(await readFile(join(root, 'hooks/hooks.json'), 'utf8'))
assert.equal(manifest.name, 'manual-handoff')
assert.equal(pkg.name, manifest.name)
assert.equal(pkg.version, manifest.version)
assert.ok(manifest.description && manifest.description.length <= 500)
assert.equal(manifest.displayName, 'Manual Handoff')
assert.deepEqual(hooks.modules, ['./register.js'])
assert.deepEqual(Object.keys(manifest.userConfig), ['archiveDir'])
// hooks/hooks.json is auto-discovered. Do not also declare it in plugin.json.
assert.equal(manifest.hooks, undefined, 'Do not load the same hooks file twice')
for (const field of ['skills', 'commands', 'mcpServers', 'lspServers']) assert.equal(manifest[field], undefined)
assert.ok(!(await readdir(root)).includes('SKILL.md'), 'This is a mod, not a second skill with /handoff ownership')
assert.ok(!(await readdir(join(root, '.claude-plugin'))).includes('marketplace.json'), 'This release is one plugin, not a marketplace')
// Installed engines may add .claude-plugin/types; those are not release payload.
let n = 0
for (const filename of await readdir(join(root, 'hooks'))) {
  if (!filename.endsWith('.js')) continue
  const path = join(root, 'hooks', filename)
  const source = await readFile(path, 'utf8')
  const syntax = spawnSync(process.execPath, ['--check', path], { encoding: 'utf8' })
  assert.equal(syntax.status, 0, syntax.stderr)
  assert.doesNotMatch(source, /\$\.(process|http|prompt|config|clock)\s*\./)
  assert.doesNotMatch(source, /\$\.session\.(compact|append|send)\s*\(/)
  assert.doesNotMatch(source, /\$\.model\.complete\s*\(/)
  assert.doesNotMatch(source, /\b(?:require|eval)\s*\(|\bimport\s*\(/)
  for (const imported of source.matchAll(/from\s+['"]([^'"]+)['"]/g)) {
    assert.ok(imported[1].startsWith('./'), 'Only shipped relative imports are allowed')
    assert.ok((await stat(join(root, 'hooks', imported[1]))).isFile())
  }
  n++
}
console.log(`PASS: one root plugin manifest, matching versions, ${n} modules, local imports, syntax and capability exclusions`)

// Native engine checks. The mock host in tests/host.mjs cannot see the engine's
// static rules (0.1.1 shipped a module the engine refused to load because it
// stored `$`), so run the engine's own validator and test runner when present.
const engine = process.env.CLAUDE_CODE_EXECPATH || 'claude'
const notRun = []
for (const [label, args] of [['claude plugin validate', ['plugin', 'validate', root]], ['claude plugin test', ['plugin', 'test', root]]]) {
  const result = spawnSync(engine, args, { encoding: 'utf8', timeout: 300000, maxBuffer: 64 * 1024 * 1024 })
  if (result.error) { notRun.push(`${label} (${result.error.code || result.error.message})`); continue }
  assert.equal(result.status, 0, `${label} failed:\n${result.stdout}\n${result.stderr}`)
  console.log(`PASS: native ${label}`)
}
console.log('NOT RUN: ' + [...notRun, 'real Windows/Desktop session', 'live model/cache'].join(', ') + '.')
