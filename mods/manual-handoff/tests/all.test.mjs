import test from 'node:test'
import assert from 'node:assert/strict'
import { mkdtemp, mkdir, access, readFile, writeFile, rm } from 'node:fs/promises'
import { tmpdir } from 'node:os'
import { dirname, join } from 'node:path'
import { createController, load, generate, copy } from '../hooks/controller.js'
import { register, findConflict } from '../hooks/register.js'
import { FORMAT, bytes, digest, inspectMessages, sourceParts, cleanAnswer, parseArgs, textSegments, startText } from '../hooks/content.js'
import { archiveRoot, writeNew, restore } from '../hooks/storage.js'
import { makeHost, USER, ASSISTANT, REPLY, ANSWER, deferred } from './host.mjs'

const ctl = options => createController(options)
const sourceRows = h => [...h.files].filter(([p]) => /source-messages(?:-\d+)?\.jsonl$/.test(p)).flatMap(([, value]) => value.trimEnd().split('\n').map(JSON.parse))
const currentRecord = async h => { const c = ctl(); await generate(h.$, c); assert.equal(c.get().phase, 'ready', c.get().note); return c.get().record }

function reconstructed(rows) {
  const result = new Map()
  for (const row of rows.filter(row => row.type === 'user-role-text')) {
    const value = result.get(row.index) || []
    value[row.segment] = row.text; result.set(row.index, value)
  }
  return [...result].map(([index, value]) => ({ index, text: value.join('') }))
}

test('one request: save sources first, fork once, verify body and manifest, remember a pointer', async () => {
  const h = makeHost(), c = ctl()
  h.$.model.fork = async request => {
    assert.ok([...h.files.keys()].some(p => p.endsWith('source-messages.jsonl')))
    assert.equal(h.store.size, 0)
    h.log.forks.push(request); return REPLY
  }
  await generate(h.$, c, 'Windows 검증부터')
  const r = c.get().record
  assert.equal(c.get().phase, 'ready', c.get().note)
  assert.equal(r.verified, true)
  assert.equal(h.files.size, 3)
  assert.equal(h.log.forks.length, 1)
  assert.deepEqual(Object.keys(h.log.forks[0]), ['prompt'])
  assert.match(r.body, /Windows/)
  assert.match(r.directory, /^C:\/Users\/사용자 이름\/\.claude\/handoffs\/manual-handoff\/session-one\//)
  assert.equal(h.store.size, 1)
  const manifest = JSON.parse(h.files.get(r.manifestPath))
  assert.equal(manifest.status, 'saved-verified')
  assert.equal(manifest.handoff.sha256, await digest(r.body))
  assert.equal(manifest.body, undefined)
  assert.ok(h.log.reads.includes(r.handoffPath))
})

test('long Korean text, CRLF, blank lines and emoji reconstruct exactly, including beyond 4 MiB', async () => {
  const original = '  시작\r\n\r\n' + '긴 지시 끝까지 보존🙂\\"\t'.repeat(150000) + '\n최종 제약\n\n'
  assert.ok(bytes(original) > 4 * 1024 * 1024)
  const h = makeHost({ messages: [USER(original), ASSISTANT('아직 테스트하지 않았습니다.')] })
  const c = ctl(); await generate(h.$, c)
  assert.equal(c.get().phase, 'ready', c.get().note)
  const result = reconstructed(sourceRows(h))
  assert.equal(result[0].text, original)
  assert.ok(c.get().record.sources.length > 1)
  for (const [path, text] of h.files) assert.ok(bytes(text) <= 4 * 1024 * 1024, path)
})

test('mixed tool-result/user rows and markup are preserved as data, not silently dropped', () => {
  const text = '  <system-reminder>literal</system-reminder>\n## 7. quoted\r\n'
  const snapshot = inspectMessages([{ ...USER(text), toolResults: [{ text: 'external result' }] }])
  assert.equal(snapshot.users[0].text, text)
  assert.equal(snapshot.coverage.mixedUserToolRows, 1)
  assert.equal(snapshot.coverage.toolResultBlocksNotArchived, 1)
})

test('the exported scope warns at the host 4096-entry limit rather than claiming all history', () => {
  const snapshot = inspectMessages(Array.from({ length: 4096 }, (_, i) => USER('line ' + i)))
  assert.equal(snapshot.coverage.atHostMessageLimit, true)
  assert.match(snapshot.coverage.scope, /압축/)
  assert.equal(snapshot.users.length, 4096)
})

test('empty user-role text is accounted for but image bytes are not invented', () => {
  const s = inspectMessages([USER(''), USER('a')])
  assert.equal(s.coverage.emptyUserRoleRows, 1)
  const rows = sourceParts({ coverage: s.coverage }, s.users).flatMap(p => p.text.trimEnd().split('\n').map(JSON.parse))
  assert.deepEqual(reconstructed(rows), [{ index: 0, text: '' }, { index: 1, text: 'a' }])
})

test('file and skill facts come from structured tools, including drive paths outside the home', () => {
  const s = inspectMessages([{ ...ASSISTANT(''), toolUses: [
    { tool: 'Read', input: { file_path: 'D:\\repo\\src\\한글.ts' } },
    { tool: 'Edit', input: { file_path: 'D:\\repo\\src\\한글.ts' } },
    { tool: 'Skill', input: { skill: 'review-code' } },
    { tool: 'Bash', input: { command: 'echo /tmp/guess' } },
  ] }])
  assert.deepEqual(s.facts.files, [{ path: 'D:\\repo\\src\\한글.ts', operations: ['Read', 'Edit'] }])
  assert.deepEqual(s.facts.skills, ['review-code'])
})

test('the latest assistant answer is supplied to a fork that may not have seen its own final reply', async () => {
  const final = '새로 발견한 제한: 아직 PR은 올리지 않았습니다. ' + '끝 '.repeat(5000)
  const h = makeHost({ messages: [USER('진행'), ASSISTANT(final)] }), c = ctl()
  await generate(h.$, c)
  assert.ok(h.log.forks[0].prompt.includes(JSON.stringify(final)))
  assert.ok(h.log.forks[0].prompt.includes('unverified prior statement'))
})

test('JSONL segmentation does not split surrogate pairs, and preserves controls and lone surrogates', () => {
  const text = 'a🙂b\r\n\t\0\ud800'.repeat(10000)
  const segments = textSegments(text, 100)
  assert.equal(segments.join(''), text)
  const rows = sourceParts({}, [{ index: 1, text, toolResultCount: 0 }]).flatMap(p => p.text.trimEnd().split('\n').map(JSON.parse))
  assert.equal(reconstructed(rows)[0].text, text)
})

for (const [name, env, cwd, option, expected] of [
  ['USERPROFILE before HOME', { USERPROFILE: 'C:\\Users\\사람', HOME: '/wrong' }, 'D:/repo', '', 'C:/Users/사람/.claude/handoffs/manual-handoff'],
  ['HOME on Linux', { HOME: '/home/person' }, '/work', '', '/home/person/.claude/handoffs/manual-handoff'],
  ['config directory', { CLAUDE_CONFIG_DIR: 'D:\\Claude Data' }, 'D:/repo', '', 'D:/Claude Data/handoffs/manual-handoff'],
  ['explicit archive', { USERPROFILE: 'C:/Users/a', CLAUDE_CONFIG_DIR: 'C:/other' }, 'D:/repo', 'E:\\개인 자료\\handoffs', 'E:/개인 자료/handoffs'],
  ['tilde backslash', { USERPROFILE: 'C:/Users/a' }, 'D:/repo', '~\\보관', 'C:/Users/a/보관'],
]) test('path resolution: ' + name, async () => {
  const h = makeHost({ env, cwd })
  assert.equal(await archiveRoot(h.$, option, cwd), expected)
})

for (const path of ['C:notes', '\\notes', '/notes', '\\\\server\\share', '\\\\?\\C:\\path', 'C:/x/../y', '%USERPROFILE%/notes', 'C:/secret\nnext', 'C:/bad?name']) test('unsafe/ambiguous Windows path is refused: ' + JSON.stringify(path), async () => {
  const h = makeHost(), c = ctl({ archiveDir: path })
  await generate(h.$, c)
  assert.equal(c.get().phase, 'failed')
  assert.equal(h.log.forks.length, 0)
  assert.equal(h.log.writes.length, 0)
})

test('missing home is not converted into an implicit current-folder archive', async () => {
  const h = makeHost({ env: {} }), c = ctl()
  await generate(h.$, c)
  assert.match(c.get().note, /USERPROFILE/)
  assert.equal(h.log.forks.length, 0)
})

test('source write failure stops before spending a model call', async () => {
  const h = makeHost(), c = ctl()
  h.$.fs.write = async () => { throw new Error('read-only folder') }
  await generate(h.$, c)
  assert.equal(c.get().phase, 'failed')
  assert.match(c.get().note, /read-only/)
  assert.equal(h.log.forks.length, 0)
  assert.equal(h.store.size, 0)
})

test('source read-back mismatch stops before a model call', async () => {
  const h = makeHost(), c = ctl()
  h.$.fs.read = async () => 'wrong'
  await generate(h.$, c)
  assert.equal(c.get().phase, 'failed')
  assert.match(c.get().note, /일치하지/)
  assert.equal(h.log.forks.length, 0)
})

for (const [name, reply] of [
  ['no result', null], ['API error', { isAnswered: false, reason: 'api-error', status: 429 }],
  ['no snapshot', { isAnswered: false, reason: 'nothing-to-fork' }], ['empty response', { isAnswered: true, text: '  ' }],
  ['truncated output', { isAnswered: true, text: ANSWER.replace('<!-- manual-handoff:end -->', '') }],
  ['missing section', { isAnswered: true, text: ANSWER.replace('## 4.', '## X.') }],
]) test('failed generation retains sources but does not publish a completed handoff: ' + name, async () => {
  const h = makeHost(), c = ctl(); let calls = 0
  h.$.model.fork = async () => { calls++; return reply }
  await generate(h.$, c)
  assert.equal(c.get().phase, 'failed', c.get().note)
  assert.equal(calls, 1)
  assert.ok([...h.files.keys()].some(p => p.includes('source-messages')))
  assert.ok(![...h.files.keys()].some(p => p.endsWith('/handoff.md')))
  assert.equal(h.store.size, 0)
})

test('thrown fork leaves recovery sources and does not retry or call compact', async () => {
  const h = makeHost(), c = ctl()
  h.$.model.fork = async () => { throw new Error('network down') }
  await generate(h.$, c)
  assert.equal(c.get().phase, 'failed')
  assert.match(c.get().note, /network down/)
  assert.equal(h.files.size, 1)
})

for (const suffix of ['/handoff.md', '/manifest.json']) test('final write failure keeps generated text copyable without claiming a usable file bundle: ' + suffix, async () => {
  const h = makeHost(), c = ctl(), write = h.$.fs.write
  h.$.fs.write = async (path, text) => { if (path.endsWith(suffix)) throw new Error('disk full'); return write(path, text) }
  await generate(h.$, c)
  assert.equal(c.get().phase, 'unsaved')
  assert.equal(c.get().record.verified, false)
  assert.equal(h.store.size, 0)
  assert.equal(await copy(h.$, c, 'start'), false)
  assert.equal(await copy(h.$, c, 'body'), true)
  assert.match(h.log.copies[0].text, /저장 미확인/)
})

test('pointer storage failure does not misreport verified files as lost', async () => {
  const h = makeHost(), c = ctl(); h.$.store.set = async () => { throw new Error('store full') }
  await generate(h.$, c)
  assert.equal(c.get().phase, 'ready')
  assert.equal(c.get().record.verified, true)
  assert.match(c.get().note, /포인터 저장은 실패/)
})

test('existing output is never deliberately overwritten', async () => {
  const h = makeHost(); h.files.set('C:/already.md', 'old')
  await assert.rejects(writeNew(h.$, 'C:/already.md', 'new'), /덮어쓰지/)
  assert.equal(h.files.get('C:/already.md'), 'old')
})

test('parallel sessions and repeated manual exports get different folders, leaving old files intact', async () => {
  const files = new Map(), one = makeHost({ files, sessionId: 'same-session' }), two = makeHost({ files, sessionId: 'same-session' })
  const a = ctl(), b = ctl()
  await Promise.all([generate(one.$, a), generate(two.$, b)])
  const first = a.get().record.directory, second = b.get().record.directory
  assert.notEqual(first, second)
  await generate(one.$, a)
  assert.notEqual(first, a.get().record.directory)
  assert.equal(files.size, 9)
})

test('simultaneous commands share the in-flight attempt and spend only one fork', async () => {
  const h = makeHost(), c = ctl(), gate = deferred(), entered = deferred(); let count = 0
  h.$.model.fork = async () => { count++; entered.resolve(); return gate.promise }
  const first = generate(h.$, c)
  await entered.promise
  await generate(h.$, c)
  assert.equal(count, 1)
  gate.resolve(REPLY); await first
  assert.equal(c.get().phase, 'ready', c.get().note)
})

test('an already aborted command makes no model request and writes nothing', async () => {
  const h = makeHost(), c = ctl(), controller = new AbortController(); controller.abort()
  await generate(h.$, c, '', controller.signal)
  assert.equal(c.get().phase, 'failed')
  assert.equal(h.files.size, 0)
  assert.equal(h.log.forks.length, 0)
})

test('cancellation during a fork does not publish its late result', async () => {
  const h = makeHost(), c = ctl(), gate = deferred(), entered = deferred(), signal = new AbortController()
  h.$.model.fork = async () => { entered.resolve(); return gate.promise }
  const task = generate(h.$, c, '', signal.signal)
  await entered.promise; signal.abort(); gate.resolve(REPLY); await task
  assert.equal(c.get().phase, 'failed')
  assert.equal(h.files.size, 1)
  assert.equal(h.store.size, 0)
})

test('a UI discard request suppresses the result without pretending to abort the provider', async () => {
  const h = makeHost(), c = ctl(), gate = deferred(), entered = deferred()
  h.$.model.fork = async () => { entered.resolve(); return gate.promise }
  const task = generate(h.$, c); await entered.promise; c.cancel()
  assert.equal(c.isBusy(), true)
  assert.match(c.get().note, /사용량/)
  gate.resolve(REPLY); await task
  assert.equal(h.store.size, 0)
  assert.equal(c.get().phase, 'failed')
})

test('new conversation content during generation invalidates the snapshot', async () => {
  const h = makeHost(), c = ctl()
  h.$.model.fork = async () => { h.setMessages([...h.getMessages(), USER('새 제약')]); return REPLY }
  await generate(h.$, c)
  assert.equal(c.get().phase, 'failed')
  assert.match(c.get().note, /대화가 변경/)
  assert.equal(h.store.size, 0)
})

test('session switch during generation does not show the old job as completed in the new session', async () => {
  const h = makeHost(), c = ctl()
  h.$.model.fork = async () => { h.setSession('new-session'); c.endSession(); return REPLY }
  await generate(h.$, c)
  assert.equal(c.get().phase, 'idle')
  assert.equal(c.get().record, null)
  assert.equal(h.store.size, 0)
})

test('working main session and active or unknown subagent status are refused', async () => {
  const h = makeHost(), c = ctl(); c.turnStarted(); await generate(h.$, c)
  assert.equal(h.log.forks.length, 0)
  c.turnFinished()
  for (const status of ['running', 'queued', 'unrecognized']) {
    h.setAgents([{ id: 'a', status }]); await generate(h.$, c)
    assert.equal(h.log.forks.length, 0)
    assert.match(c.get().note, /서브에이전트/)
  }
})

test('unknown agent availability fails closed; no full-session summarization while status is unknown', async () => {
  const h = makeHost(), c = ctl(); h.$.agent.list = async () => { throw new Error('status unavailable') }
  await generate(h.$, c)
  assert.equal(c.get().phase, 'failed')
  assert.equal(h.log.forks.length, 0)
})

test('new subagent work starting while the fork runs blocks publication', async () => {
  const h = makeHost(), c = ctl(); h.$.model.fork = async () => { h.setAgents([{ id: 'a', status: 'running' }]); return REPLY }
  await generate(h.$, c)
  assert.equal(c.get().phase, 'failed')
  assert.equal(h.store.size, 0)
})

test('a restored result is integrity-checked and labelled historical, without another model call', async () => {
  const h = makeHost(), record = await currentRecord(h)
  const c = ctl(); await load(h.$, c)
  assert.equal(c.get().phase, 'ready')
  assert.equal(c.get().record.restored, true)
  assert.equal(c.get().record.body, record.body)
  assert.equal(h.log.forks.length, 1)
})

for (const which of ['handoff', 'source']) test('reload detects changed saved content: ' + which, async () => {
  const h = makeHost(), r = await currentRecord(h)
  h.files.set(which === 'handoff' ? r.handoffPath : r.directory + '/' + r.sources[0].name, 'tampered')
  const c = ctl(); await load(h.$, c)
  assert.equal(c.get().record, null)
  assert.match(c.get().note, /변경|손상/)
})

test('another session or work folder cannot automatically consume the last pointer', async () => {
  const h = makeHost(); await currentRecord(h)
  h.setSession('session-two'); const c = ctl(); await load(h.$, c); assert.equal(c.get().record, null)
  h.setSession('session-one', 'C:/another'); await load(h.$, c); assert.equal(c.get().record, null)
})

test('an out-of-scope stored pointer is not followed', async () => {
  const h = makeHost(); h.store.set('last:session-one', { cwd: 'C:\\work\\프로젝트', manifestPath: 'C:/private/manifest.json' })
  const c = ctl(); await load(h.$, c)
  assert.equal(h.log.reads.length, 0)
  assert.match(c.get().note, /범위/)
})

test('copy failure is reported and does not launch PowerShell or fill/send the prompt', async () => {
  const h = makeHost(), c = ctl(); await generate(h.$, c)
  h.$.ui.copy = async () => ({ isCopied: false, reason: 'remote surface unsupported' })
  assert.equal(await copy(h.$, c, 'start', 'desktop'), false)
  assert.match(c.get().note, /직접 복사/)
  assert.equal(c.get().record.verified, true)
})

test('copy body does not pretend that raw source files were also put on the clipboard', async () => {
  const h = makeHost(), c = ctl(); await generate(h.$, c)
  await copy(h.$, c, 'body', 'desktop')
  assert.equal(h.log.copies[0].surface, 'desktop')
  assert.match(h.log.copies[0].text, /source-messages/)
  assert.ok(!h.log.copies[0].text.includes('"type":"user-role-text"'))
})

test('generation does not mutate or shorten the live message array', async () => {
  const original = [USER('stay'), ASSISTANT('same')], h = makeHost({ messages: original }), c = ctl()
  const before = JSON.stringify(original)
  await generate(h.$, c)
  assert.equal(JSON.stringify(original), before)
  assert.strictEqual(h.getMessages(), original)
})

test('parser keeps arbitrary focus and provides an escape for reserved words', () => {
  assert.deepEqual(parseArgs('show'), { action: 'show' })
  assert.deepEqual(parseArgs('-- show'), { action: 'generate', focus: 'show' })
  assert.deepEqual(parseArgs('PR 검증부터'), { action: 'generate', focus: 'PR 검증부터' })
})

test('structural validation is separate from content verification', () => {
  assert.equal(cleanAnswer(REPLY).includes('<!-- manual-handoff:end -->'), false)
  assert.equal(cleanAnswer({ ...REPLY, text: '```markdown\n' + ANSWER + '\n```' }).startsWith('## 1.'), true)
  assert.throws(() => cleanAnswer({ ...REPLY, text: ANSWER.replace('3번의 확인된 상태와 제한.', '') }), /비어/)
})

test('hooks register a manual command, not compaction or model-routing hooks; nothing runs on startup', async () => {
  const h = makeHost(); register(h.on, {})
  await h.fire('session.start', {})
  assert.equal(h.log.registrations[0].name, 'handoff')
  assert.equal(h.log.registrations[0].immediate, undefined)
  assert.equal(h.log.forks.length, 0); assert.equal(h.log.writes.length, 0)
  assert.ok(!h.hooks.some(x => /session\.compact|turn\.step|prompt\.submit|config\.set|session\.measure/.test(x.event)))
})

test('an existing /handoff is not overwritten or intercepted, and its owner is named', async () => {
  const other = { name: 'handoff', description: 'compact and hand off', source: 'plugin', plugin: 'handoff-compact' }
  const h = makeHost({ commands: [other] }); register(h.on, {})
  await h.fire('session.start', {}); await h.fire('command.run', { command: 'handoff', args: '' })
  assert.equal(h.log.registrations.length, 0)
  assert.equal(h.log.forks.length, 0)
  assert.match(h.log.notices[0], /handoff-compact/)
})

test('a reload re-registers over its own earlier /handoff instead of yielding to itself', async () => {
  const own = { name: 'handoff', description: 'x', source: 'plugin', plugin: 'manual-handoff' }
  const h = makeHost({ commands: [own] }); register(h.on, {})
  await h.fire('session.start', {})
  assert.equal(h.log.registrations.length, 1)
  await h.fire('command.run', { command: 'handoff', args: 'help' })
  assert.match(h.log.notices.at(-1), /\/handoff show/)
})

test('every other owner of /handoff is yielded to, including a nameless plugin in a session this mod never registered in', () => {
  for (const owner of [{ source: 'plugin', plugin: 'handoff-compact' }, { source: 'plugin' }, { source: 'user' }, { source: 'mcp' }, { source: 'builtin' }]) {
    assert.ok(findConflict([{ name: 'handoff', description: '', ...owner }]), JSON.stringify(owner))
  }
  assert.equal(findConflict([{ name: 'handoff-compact', description: '', source: 'plugin', plugin: 'x' }]), undefined)
  assert.equal(findConflict([]), undefined)
})

test('after this session registered /handoff, only a nameless plugin /handoff counts as its own', () => {
  assert.equal(findConflict([{ name: 'handoff', description: '', source: 'plugin' }], true), undefined)
  for (const owner of [{ source: 'plugin', plugin: 'handoff-compact' }, { source: 'user' }, { source: 'mcp' }, { source: 'builtin' }]) {
    assert.ok(findConflict([{ name: 'handoff', description: '', ...owner }], true), JSON.stringify(owner))
  }
})

// Claude Code 2.1.332 keeps the earlier /handoff across a reload but lists it
// without `plugin`; module variables start over and only `$.state` remains.
test('a reload in the same session takes back its own nameless /handoff', async () => {
  const state = new Map()
  const before = makeHost({ state }); register(before.on, {})
  await before.fire('session.start', {})
  assert.equal(before.log.registrations.length, 1)
  const leftover = before.commands.map(({ name, description }) => ({ name, description, source: 'plugin' }))
  const after = makeHost({ state, commands: leftover }); register(after.on, {})
  await after.fire('session.start', {})
  assert.equal(after.log.registrations.length, 1, after.log.notices.join('\n'))
  await after.fire('command.run', { command: 'handoff', args: 'help' })
  assert.match(after.log.notices.at(-1), /\/handoff show/)
})

test('after yielding once, a later nameless /handoff is still not taken over', async () => {
  const state = new Map()
  const other = { name: 'handoff', description: 'compact and hand off', source: 'plugin', plugin: 'handoff-compact' }
  const first = makeHost({ state, commands: [other] }); register(first.on, {})
  await first.fire('session.start', {})
  assert.equal(first.log.registrations.length, 0)
  const second = makeHost({ state, commands: [{ name: 'handoff', description: 'x', source: 'plugin' }] }); register(second.on, {})
  await second.fire('session.start', {})
  assert.equal(second.log.registrations.length, 0)
  assert.match(second.log.notices[0], /이름 미상/)
})

// The engine refuses a module that keeps `$` for later, so progress redraws
// must come from the `$` of the hook that is running (see controller `change`).
test('generation progress asks for redraws through the running hook, not a stored host', async () => {
  const h = makeHost(); register(h.on, {}); await h.fire('session.start', {})
  await h.fire('command.run', { command: 'handoff', args: '', origin: { kind: 'composer' } })
  assert.ok(h.log.invalidations.length >= 5, String(h.log.invalidations.length))
  assert.ok(h.log.invalidations.every(event => event === 'ui.render'))
})

test('session end clears the band and redraws it', async () => {
  const h = makeHost(); register(h.on, {}); await h.fire('session.start', {})
  await h.fire('command.run', { command: 'handoff', args: '' })
  const before = h.log.invalidations.length
  await h.fire('session.end', {})
  assert.equal(h.log.invalidations.length, before + 1)
  assert.equal(await h.fire('ui.render', { component: 'AbovePrompt', props: {}, surface: 'desktop' }), null)
})

test('a later main turn marks the shown result historical and redraws it', async () => {
  const h = makeHost(); register(h.on, {}); await h.fire('session.start', {})
  await h.fire('command.run', { command: 'handoff', args: '' })
  const before = h.log.invalidations.length
  await h.fire('turn.start', { text: 'next', turnId: 't2' })
  assert.equal(h.log.invalidations.length, before + 1)
  const tree = await h.fire('ui.render', { component: 'Pane', requestId: 'manual-handoff-preview', props: {}, surface: 'desktop' })
  assert.match(treeText(tree), /과거 기준/)
})

test('programmatic plugin invocation does not silently trigger a handoff', async () => {
  const h = makeHost(); register(h.on, {}); await h.fire('session.start', {})
  await h.fire('command.run', { command: 'handoff', args: '', origin: { kind: 'plugin', name: 'other' } })
  assert.equal(h.log.forks.length, 0); assert.equal(h.log.writes.length, 0)
})

globalThis.h = (type, props, ...children) => ({ type, props, children })
const treeText = x => typeof x === 'string' ? x : Array.isArray(x) ? x.map(treeText).join('\n') : x && typeof x === 'object' ? treeText(x.children) : ''

test('command integration renders plain-text preview by requestId on desktop, terminal and vscode without reinjecting the summary', async () => {
  const h = makeHost(); register(h.on, {}); await h.fire('session.start', {})
  const result = await h.fire('command.run', { command: 'handoff', args: '', origin: { kind: 'user' } })
  assert.deepEqual(result, {})
  assert.equal(h.log.forks.length, 1)
  for (const surface of ['desktop', 'terminal', 'vscode']) {
    const tree = await h.fire('ui.render', { component: 'Pane', requestId: 'manual-handoff-preview', props: { title: '인계문', isFocused: true }, surface })
    assert.match(treeText(tree), /새 대화용 시작 문구/)
    assert.match(treeText(tree), /실행 모델과 다를/)
  }
  await h.fire('command.run', { command: 'handoff', args: 'show' })
  assert.equal(h.log.forks.length, 1)
})

test('under-survey UI is left alone', async () => {
  const h = makeHost(); register(h.on, {}); await h.fire('session.start', {})
  assert.equal(await h.fire('ui.render', { component: 'AbovePrompt', props: { hasSurvey: true }, surface: 'desktop' }), null)
})

test('help and show without a saved result cost no model call and create no files', async () => {
  const h = makeHost(); register(h.on, {}); await h.fire('session.start', {})
  await h.fire('command.run', { command: 'handoff', args: 'help' })
  await h.fire('command.run', { command: 'handoff', args: 'show' })
  assert.equal(h.log.forks.length, 0); assert.equal(h.files.size, 0)
})

test('real local filesystem: new Unicode/space directories, UTF-8 exact readback and reload', async () => {
  const directory = await mkdtemp(join(tmpdir(), 'manual-handoff-'))
  try {
    const h = makeHost({ cwd: directory, env: { HOME: directory } }), c = ctl({ archiveDir: join(directory, '한글 공백', '새 폴더') })
    h.$.fs.exists = async path => { try { await access(path); return true } catch { return false } }
    h.$.fs.read = async path => readFile(path, 'utf8')
    h.$.fs.write = async (path, text) => { await mkdir(dirname(path), { recursive: true }); await writeFile(path, text, 'utf8') }
    await generate(h.$, c)
    assert.equal(c.get().phase, 'ready', c.get().note)
    const r = c.get().record
    assert.equal(await readFile(r.handoffPath, 'utf8'), r.body)
    const root = await archiveRoot(h.$, join(directory, '한글 공백', '새 폴더'), directory)
    assert.equal((await restore(h.$, root, 'session-one', directory)).body, r.body)
  } finally { await rm(directory, { recursive: true, force: true }) }
})

test('focus is recorded verbatim even when the summarizer overlooks it', async () => {
  const h = makeHost(), c = ctl(), focus = '이전 약속 유지\nWindows 테스트부터'
  await generate(h.$, c, focus)
  assert.ok(c.get().record.body.includes(JSON.stringify(focus)))
})

test('user-role text appended after the final assistant answer is supplied to the fork', async () => {
  const h = makeHost({ messages: [USER('old'), ASSISTANT('prior answer'), USER('새로운 중요한 제한')] }), c = ctl()
  await generate(h.$, c)
  assert.match(h.log.forks[0].prompt, /새로운 중요한 제한/)
})

test('a later failed export does not erase the previous successful pointer or files', async () => {
  const h = makeHost(), c = ctl(); await generate(h.$, c)
  const first = structuredClone(h.store.get('last:session-one')), priorBody = c.get().record.handoffPath
  h.$.model.fork = async () => ({ isAnswered: false, reason: 'nothing-to-fork' })
  await generate(h.$, c)
  assert.deepEqual(h.store.get('last:session-one'), first)
  assert.ok(h.files.has(priorBody))
  assert.equal(c.get().record, null)
})

test('a changed main turn is not relabelled as a successful handoff', async () => {
  const h = makeHost(), c = ctl()
  h.$.model.fork = async () => { c.turnStarted(); return REPLY }
  await generate(h.$, c)
  assert.notEqual(c.get().phase, 'ready')
  assert.equal(h.store.size, 0)
})

test('later work marks the ready snapshot historical instead of silently refreshing it', async () => {
  const h = makeHost(), c = ctl(); await generate(h.$, c)
  c.turnStarted(); c.turnFinished()
  assert.equal(c.get().record.restored, true)
  assert.equal(h.log.forks.length, 1)
  assert.match(startText(c.get().record), /과거 결과/)
})

test('new-instance settings cannot follow a pointer outside the configured archive root', async () => {
  const h = makeHost(); await currentRecord(h)
  const c = ctl({ archiveDir: 'D:/different-archive' }); await load(h.$, c)
  assert.equal(c.get().record, null)
  assert.match(c.get().note, /범위/)
})

test('an impossible segmentation width is rejected instead of looping on an emoji', () => {
  assert.throws(() => textSegments('🙂', 1), /너비/)
})

test('an in-memory result cannot be copied after the host silently moves to another project', async () => {
  const h = makeHost(), c = ctl(); await generate(h.$, c)
  h.setSession('session-one', 'D:\\different-project')
  assert.equal(await copy(h.$, c), false)
  assert.equal(c.get().record, null)
  assert.equal(h.log.copies.length, 0)
})

test('a restore completing after session.end cannot publish its previous session result', async () => {
  const h = makeHost(); const r = await currentRecord(h)
  const c = ctl(), blocked = deferred(), entered = deferred(), read = h.$.fs.read
  h.$.fs.read = async path => { if (path === r.handoffPath) { entered.resolve(); await blocked.promise } return read(path) }
  const loading = load(h.$, c); await entered.promise
  c.endSession(); h.setSession('other-session'); blocked.resolve()
  await loading
  assert.equal(c.get().record, null)
  assert.equal(c.get().phase, 'idle')
})

test('a restore completing after a new main turn does not overwrite the newer state', async () => {
  const h = makeHost(); const r = await currentRecord(h)
  const c = ctl(), blocked = deferred(), entered = deferred(), read = h.$.fs.read
  h.$.fs.read = async path => { if (path === r.handoffPath) { entered.resolve(); await blocked.promise } return read(path) }
  const loading = load(h.$, c); await entered.promise
  c.turnStarted(); blocked.resolve(); await loading
  assert.equal(c.get().record, null)
  c.turnFinished(); await load(h.$, c)
  assert.equal(c.get().record.restored, true)
})

test('copy cannot export a still-working bundle or trigger a duplicate model request', async () => {
  const h = makeHost(), c = ctl(), block = deferred(), entered = deferred()
  h.$.model.fork = async r => { h.log.forks.push(r); entered.resolve(); return block.promise }
  const pending = generate(h.$, c); await entered.promise
  assert.equal(await copy(h.$, c, 'body'), false)
  block.resolve(REPLY); await pending
  assert.equal(h.log.copies.length, 0)
  assert.equal(h.log.forks.length, 1)
})

// Pane identity is RenderInput.requestId, NOT e.props.id. The old mock shape
// incorrectly made an empty real-host preview pass the integration test.
test('a foreign pane is not intercepted even if its props contain our id', async () => {
  const h = makeHost(); register(h.on, {}); await h.fire('session.start', {})
  await h.fire('command.run', { command: 'handoff', args: '' })
  const tree = await h.fire('ui.render', {
    component: 'Pane', requestId: 'another-plugin-pane',
    props: { id: 'manual-handoff-preview', title: 'foreign' }, surface: 'desktop',
  })
  assert.equal(tree, null)
})

test('preview help uses the documented pane envelope before any handoff exists', async () => {
  const h = makeHost(); register(h.on, {}); await h.fire('session.start', {})
  await h.fire('command.run', { command: 'handoff', args: 'show' })
  const tree = await h.fire('ui.render', {
    component: 'Pane', requestId: 'manual-handoff-preview', props: { title: '인계 자료', isFocused: true }, surface: 'desktop',
  })
  assert.match(treeText(tree), /\/handoff help|\/handoff —/)
  assert.equal(h.log.forks.length, 0)
  assert.equal(h.files.size, 0)
})

test('preview navigation and copy use the current rendered result without another fork', async () => {
  const h = makeHost(); register(h.on, {}); await h.fire('session.start', {})
  h.$.model.fork = async request => {
    h.log.forks.push(request)
    return { ...REPLY, text: ANSWER.replace('1번의 확인된 상태와 제한.', '긴 본문 '.repeat(7000)) }
  }
  await h.fire('command.run', { command: 'handoff', args: '' })
  const event = { component: 'Pane', requestId: 'manual-handoff-preview', props: { title: 'preview' }, surface: 'desktop' }
  assert.match(treeText(await h.fire('ui.render', event)), /미리보기 1\//)
  await h.fire('ui.press', { plugin: 'manual-handoff', element: 'handoff-next', surface: 'desktop' })
  assert.match(treeText(await h.fire('ui.render', event)), /미리보기 2\//)
  await h.fire('ui.press', { plugin: 'manual-handoff', element: 'handoff-copy-body', surface: 'desktop' })
  assert.ok(h.log.copies.at(-1).text.includes('긴 본문 '.repeat(100)))
  assert.equal(h.log.forks.length, 1)
})
